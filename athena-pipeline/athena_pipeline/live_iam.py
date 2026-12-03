"""The LIVE IAM of one agent's service account, read from Google Cloud before the deploy gate.

The roles come from Google Cloud, never from a person. Three sources:
  1. the project policy: unconditional roles -> project_roles, conditional ones -> bindings
  2. Cloud Asset search: every resource whose policy names the account
  3. a direct read of each resource found, plus the manifest's key secret, Cloud Run service and
     the account itself. A direct read replaces the (possibly minutes old) Asset rows of that
     resource.
Whatever cannot be read goes into `incomplete`; Control Tower blocks the deploy when it is not
empty. Resource names use the project ID, not the project number.
"""

import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from athena_pipeline import gcloud
from athena_pipeline.manifest import ServiceManifest

PROJECT_RESOURCE = "//cloudresourcemanager.googleapis.com/projects/{project}"
_MISSING = re.compile(r"NOT_FOUND|not found|does not exist|could not be found", re.IGNORECASE)


@dataclass
class IamSnapshot:
    project_id: str
    project_number: str
    project_roles: list[str] = field(default_factory=list)
    bindings: list[dict[str, Any]] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)
    read_at: str = ""

    def gate_iam(self) -> dict[str, Any]:
        """The `iam` part of the gate request."""
        data = asdict(self)
        data.pop("project_roles")
        return data


def read_live_iam(project: str, region: str, manifest: ServiceManifest) -> IamSnapshot:
    member = f"serviceAccount:{manifest.service_account}"
    number = gcloud.gcloud_or_empty(
        "projects", "describe", project, "--format=value(projectNumber)"
    )
    snapshot = IamSnapshot(
        project, number, read_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    )

    # 1. Project policy
    project_resource = PROJECT_RESOURCE.format(project=project)
    conditional: list[dict[str, Any]] = []
    policy = gcloud.run_gcloud("projects", "get-iam-policy", project, "--format=json")
    if policy.ok:
        rows = _member_bindings(policy.json(), member, project_resource)
        snapshot.project_roles = sorted({r["role"] for r in rows if r["condition"] is None})
        conditional = [r for r in rows if r["condition"] is not None]
    else:
        snapshot.incomplete.append(project_resource)

    # 2. Cloud Asset search (the member is quoted: it contains a ':')
    asset: list[dict[str, Any]] = []
    found = gcloud.run_gcloud(
        "asset",
        "search-all-iam-policies",
        f"--scope=projects/{project}",
        f'--query=policy:"{member}"',
        "--format=json",
    )
    if found.ok:
        for item in found.json() or []:
            resource = _with_project_id(item.get("resource", ""), number, project)
            if resource.startswith("//cloudresourcemanager.googleapis.com/projects/"):
                continue
            asset += _member_bindings(item.get("policy", {}), member, resource)
    else:
        snapshot.incomplete.append(f"asset-search:projects/{project}")

    # 3. Direct reads
    known = {
        f"//iam.googleapis.com/projects/{project}/serviceAccounts/{manifest.service_account}",
        f"//run.googleapis.com/projects/{project}/locations/{region}/services/{manifest.name}",
    }
    if manifest.key_secret:
        known.add(
            f"//secretmanager.googleapis.com/projects/{project}/secrets/{manifest.key_secret}"
        )
    direct: list[dict[str, Any]] = []
    for resource in sorted(known | {row["resource"] for row in asset}):
        status, resource_policy = _direct_policy(resource, project)
        if status == "read":
            direct += _member_bindings(resource_policy, member, resource)
            asset = [row for row in asset if row["resource"] != resource]
        elif status == "missing":  # not created yet (for example the first deploy)
            asset = [row for row in asset if row["resource"] != resource]
        elif status == "error":
            snapshot.incomplete.append(resource)
        # "no-reader": keep the Asset search rows

    # Same order as before (jq unique_by + sort_by): resource, role, then no condition first.
    unique = {(r["resource"], r["role"], r["condition"]): r for r in conditional + direct + asset}
    order = sorted(unique, key=lambda k: (k[0], k[1], k[2] is not None, k[2] or ""))
    snapshot.bindings = [unique[key] for key in order]
    return snapshot


def _member_bindings(policy: dict[str, Any] | None, member: str, resource: str) -> list[dict]:
    return [
        {
            "resource": resource,
            "role": b["role"],
            "condition": (b.get("condition") or {}).get("expression"),
        }
        for b in (policy or {}).get("bindings", [])
        if member in b.get("members", [])
    ]


def _with_project_id(resource: str, number: str, project: str) -> str:
    return resource.replace(f"projects/{number}/", f"projects/{project}/") if number else resource


def _direct_policy(resource: str, project: str) -> tuple[str, dict | None]:
    """('read', policy) | ('missing', None) | ('no-reader', None) | ('error', None)."""
    name = resource.rsplit("/", 1)[-1]
    if "//secretmanager.googleapis.com/" in resource:
        args = ["secrets", "get-iam-policy", name, f"--project={project}"]
    elif "//run.googleapis.com/" in resource and "/services/" in resource:
        location = resource.split("/locations/")[1].split("/")[0]
        args = [
            "run",
            "services",
            "get-iam-policy",
            name,
            f"--region={location}",
            f"--project={project}",
        ]
    elif "//iam.googleapis.com/" in resource and "/serviceAccounts/" in resource:
        args = ["iam", "service-accounts", "get-iam-policy", name, f"--project={project}"]
    elif "//storage.googleapis.com/projects/_/buckets/" in resource:
        args = ["storage", "buckets", "get-iam-policy", f"gs://{name}"]
    elif "//pubsub.googleapis.com/" in resource and "/topics/" in resource:
        args = ["pubsub", "topics", "get-iam-policy", name, f"--project={project}"]
    elif "//pubsub.googleapis.com/" in resource and "/subscriptions/" in resource:
        args = ["pubsub", "subscriptions", "get-iam-policy", name, f"--project={project}"]
    else:
        return "no-reader", None
    result = gcloud.run_gcloud(*args, "--format=json")
    if result.ok:
        return "read", result.json()
    return ("missing" if _MISSING.search(result.error) else "error"), None
