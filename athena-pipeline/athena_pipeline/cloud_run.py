"""Deploy one agent service to Cloud Run after the Control Tower gate allowed it.

deploy_revision renders a temporary copy of the manifest (the merged file never changes):
  - revision <service>-r<8 hex of the release id>, tag c<same 8 hex>
  - OTEL_RESOURCE_ATTRIBUTES from the gate answer (release, agent, tier, business unit)
  - testing: the new revision gets 100% of the traffic
  - production: today's traffic stays, the new revision gets 0% and a tag (the candidate URL
    for the eval). A brand-new production service first gets the parking image, so the agent
    never takes traffic before Control Tower allows the switch.
switch_traffic moves 100% to the candidate and removes the older candidate tags.
"""

import copy
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from athena_pipeline import gcloud
from athena_pipeline.manifest import ServiceManifest


@dataclass(frozen=True)
class Runtime:
    """What the deploy made. Control Tower stores it with the release."""

    service: str
    project: str
    region: str
    revision: str
    tag: str
    candidate_url: str
    traffic_percent: int
    previous_revision: str | None
    first_deploy: bool
    service_url: str

    def report(self) -> dict[str, Any]:
        """The `runtime` part of the deploy report (service_url goes in deploy_url)."""
        data = asdict(self)
        data.pop("service_url")
        return data


def describe_service(name: str, project: str, region: str) -> dict[str, Any] | None:
    """The live service, or None when it does not exist."""
    result = gcloud.run_gcloud(
        "run",
        "services",
        "describe",
        name,
        f"--region={region}",
        f"--project={project}",
        "--format=json",
    )
    return result.json() if result.ok and result.output else None


def deploy_revision(
    manifest: ServiceManifest,
    *,
    project: str,
    region: str,
    release_id: str,
    otel_attributes: str,
    production: bool,
    parking_image: str = "",
    dry_run: bool = False,
) -> Runtime:
    image = manifest.image
    if not manifest.image_digest:
        raise gcloud.GcloudError(f"{manifest.path}: the image is not pinned to a digest ({image})")
    hex8 = release_id.replace("-", "")[:8]
    service, revision, tag = manifest.name, f"{manifest.name}-r{hex8}", f"c{hex8}"
    live = describe_service(service, project, region)
    previous = _main_revision(live)
    first_deploy = False

    if production:
        if live is None:
            if not parking_image:
                raise gcloud.GcloudError(
                    "the first production deploy needs the parking image (by digest)"
                )
            first_deploy, previous = True, f"{service}-parking"
            print(f"===> First production deploy: parking revision {previous} takes the traffic")
            parking = [{"revisionName": previous, "percent": 100}]
            _replace(
                _render(manifest, parking_image, previous, parking, otel_attributes),
                project,
                region,
                dry_run,
            )
            current = parking
        else:
            current = [
                {"revisionName": t["revisionName"], "percent": t["percent"]}
                for t in live.get("status", {}).get("traffic", [])
                if t.get("percent", 0) > 0
            ]
        traffic, percent = [*current, {"revisionName": revision, "percent": 0, "tag": tag}], 0
    else:
        traffic, percent = [{"revisionName": revision, "percent": 100, "tag": tag}], 100

    print(f"===> Deploy {service} revision {revision} at {percent}% (tag {tag})")
    _replace(_render(manifest, image, revision, traffic, otel_attributes), project, region, dry_run)

    if dry_run:
        url = f"https://{service}-DRY-RUN.a.run.app"
        candidate = f"https://{tag}---{service}-DRY-RUN.a.run.app"
    else:
        live = describe_service(service, project, region) or {}
        url = live.get("status", {}).get("url", "")
        candidate = next(
            (
                t.get("url", "")
                for t in live.get("status", {}).get("traffic", [])
                if t.get("tag") == tag
            ),
            "",
        )
        if not candidate:
            raise gcloud.GcloudError(f"Cloud Run shows no URL for tag {tag}")
    return Runtime(
        service, project, region, revision, tag, candidate, percent, previous, first_deploy, url
    )


def switch_traffic(
    service: str, *, project: str, region: str, revision: str, dry_run: bool = False
) -> dict[str, Any]:
    """Move 100% to `revision` and drop older candidate tags.

    Returns {revision, percent} as Cloud Run shows it after the change.
    """
    where = (f"--region={region}", f"--project={project}")
    print(f"===> Switch {service}: 100% to {revision}")
    _change(
        dry_run,
        "run",
        "services",
        "update-traffic",
        service,
        *where,
        f"--to-revisions={revision}=100",
    )
    if dry_run:
        return {"revision": revision, "percent": 100}
    traffic = (
        (describe_service(service, project, region) or {}).get("status", {}).get("traffic", [])
    )
    old_tags = [
        t["tag"]
        for t in traffic
        if t.get("tag")
        and t.get("revisionName") != revision
        and re.fullmatch(r"c[0-9a-f]{8}", t["tag"])
    ]
    if old_tags:
        _change(
            dry_run,
            "run",
            "services",
            "update-traffic",
            service,
            *where,
            f"--remove-tags={','.join(old_tags)}",
        )
    traffic = (
        (describe_service(service, project, region) or {}).get("status", {}).get("traffic", [])
    )
    percent = sum(t.get("percent", 0) for t in traffic if t.get("revisionName") == revision)
    return {"revision": revision, "percent": percent}


def _main_revision(live: dict[str, Any] | None) -> str | None:
    """The revision with the most traffic today, or None for a new service."""
    serving = [
        t for t in (live or {}).get("status", {}).get("traffic", []) if t.get("percent", 0) > 0
    ]
    return max(serving, key=lambda t: t["percent"]).get("revisionName") if serving else None


def _render(
    manifest: ServiceManifest, image: str, revision: str, traffic: list[dict], otel_attributes: str
) -> dict[str, Any]:
    data = copy.deepcopy(manifest.data)
    template = data["spec"]["template"]
    template.setdefault("metadata", {})["name"] = revision
    container = template["spec"]["containers"][0]
    container["image"] = image
    env = [e for e in container.get("env") or [] if e.get("name") != "OTEL_RESOURCE_ATTRIBUTES"]
    container["env"] = [*env, {"name": "OTEL_RESOURCE_ATTRIBUTES", "value": otel_attributes}]
    data["spec"]["traffic"] = traffic
    return data


def _replace(rendered: dict[str, Any], project: str, region: str, dry_run: bool) -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "service.yaml"
        path.write_text(yaml.safe_dump(rendered, sort_keys=False))
        if dry_run:
            print("\n".join(f"     | {line}" for line in path.read_text().splitlines()))
        _change(
            dry_run,
            "run",
            "services",
            "replace",
            str(path),
            f"--region={region}",
            f"--project={project}",
        )


def _change(dry_run: bool, *args: str) -> None:
    """Run a gcloud command that changes something (printed instead in a dry run)."""
    if dry_run:
        print(f"   + gcloud {' '.join(args)}")
        return
    gcloud.gcloud(*args)
