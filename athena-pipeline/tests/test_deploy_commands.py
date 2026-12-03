"""athena check-deploy and athena deploy, against a fake Control Tower and a fake gcloud."""

import json
import stat
from pathlib import Path

import httpx
import pytest
import yaml
from conftest import DIGEST, FakeControlTower

from athena_pipeline import cloud_run, deploy_steps, gcloud
from athena_pipeline.cli import main
from athena_pipeline.gcloud import GcloudResult
from athena_pipeline.live_iam import read_live_iam
from athena_pipeline.manifest import ServiceManifest

APP = "aix-agent-greeter"
SA = "agt-greeter-dev@proj.iam.gserviceaccount.com"
MEMBER = f"serviceAccount:{SA}"
KEY_SECRET = "litellm-key-greeter-dev"
RELEASE = "1a2b3c4d-0000-4000-8000-000000000000"
REVISION, TAG = f"{APP}-r1a2b3c4d", "c1a2b3c4d"
PARKING = "reg/parking@sha256:" + "c" * 64

API = "/api/machine/v1"
GATE, DEPLOYMENTS = f"{API}/gate-requests", f"{API}/deployments"
RELEASE_PATH = f"{API}/releases/{RELEASE}"
KICK, TRAFFIC = f"{RELEASE_PATH}/eval:kick", f"{RELEASE_PATH}/traffic"

MANIFEST = {
    "apiVersion": "serving.knative.dev/v1",
    "kind": "Service",
    "metadata": {"name": APP},
    "spec": {
        "template": {
            "spec": {
                "serviceAccountName": SA,
                "containers": [
                    {
                        "image": f"reg/{APP}@{DIGEST}",
                        "env": [
                            {
                                "name": "LITELLM_API_KEY",
                                "valueFrom": {
                                    "secretKeyRef": {"name": KEY_SECRET, "key": "latest"}
                                },
                            },
                            {"name": "OTEL_RESOURCE_ATTRIBUTES", "value": "old"},
                        ],
                    }
                ],
            }
        }
    },
}

GATE_ALLOWED = {
    "decision": "allowed",
    "request_id": RELEASE,
    "checks": [
        {"name": "image_reported", "passed": True},
        {"name": "iam_roles_match", "passed": True},
    ],
    "deploy_token": "deploy-token-1",
    "token_expires_at": "2026-12-03T12:00:00Z",
    "otel_resource_attributes": {"ct.release": RELEASE, "ct.agent": "greeter"},
}
GATE_BLOCKED = {
    "decision": "blocked",
    "request_id": RELEASE,
    "reason": "the live IAM roles differ from the approved roles",
    "checks": [
        {"name": "image_reported", "passed": True},
        {"name": "iam_roles_match", "passed": False, "message": "extra role roles/editor"},
    ],
}
DEPLOY_ANSWER = {"release_id": RELEASE, "release_state": "evaluating", "ticket_stage": "10"}


def ok(body: dict) -> httpx.Response:
    return httpx.Response(201, json=body)


def release(state: str, next_step: str, **extra) -> httpx.Response:
    return httpx.Response(
        200, json={"release_id": RELEASE, "state": state, "next": next_step, **extra}
    )


# ----- fake gcloud -----------------------------------------------------------


class FakeGcloud:
    """A small Cloud Run + IAM. `services` holds what `run services describe` shows."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.services: dict[str, dict] = {}
        self.rendered: list[dict] = []  # each manifest given to `run services replace`
        self.reads: dict[str, GcloudResult] = {}  # "<command words>" -> result
        self.failing: set[str] = set()  # "<command words>" that fail

    def __call__(self, *args: str) -> GcloudResult:
        self.calls.append(args)
        words = " ".join(a for a in args if not a.startswith("--"))
        if any(words.startswith(f) for f in self.failing):
            return GcloudResult(False, "", f"ERROR: {words} failed")
        if words.startswith("run services describe"):
            live = self.services.get(args[3])
            return GcloudResult(
                bool(live),
                json.dumps(live) if live else "",
                "" if live else f"ERROR: Cannot find service [{args[3]}]",
            )
        if words.startswith("run services replace"):
            return self._replace(Path(args[3]))
        if words.startswith("run services update-traffic"):
            return self._update_traffic(args[3], args)
        if words in self.reads:
            return self.reads[words]
        if words.startswith("projects describe"):
            return GcloudResult(True, "123456", "")
        if "get-iam-policy" in words or words.startswith("asset"):
            return GcloudResult(True, "[]" if words.startswith("asset") else "{}", "")
        raise AssertionError(f"unexpected gcloud call: {args}")

    def changes(self) -> list[tuple[str, ...]]:
        return [c for c in self.calls if c[2] in ("replace", "update-traffic")]

    def _replace(self, path: Path) -> GcloudResult:
        data = yaml.safe_load(path.read_text())
        self.rendered.append(data)
        name = data["metadata"]["name"]
        traffic = [self._entry(name, t) for t in data["spec"]["traffic"]]
        self.services[name] = {"status": {"url": f"https://{name}-x.a.run.app", "traffic": traffic}}
        return GcloudResult(True, "", "")

    def _update_traffic(self, name: str, args: tuple[str, ...]) -> GcloudResult:
        traffic = self.services[name]["status"]["traffic"]
        for arg in args:
            if arg.startswith("--to-revisions="):
                revision = arg.split("=")[1]
                for entry in traffic:
                    entry["percent"] = 100 if entry["revisionName"] == revision else 0
            if arg.startswith("--remove-tags="):
                gone = arg.split("=")[1].split(",")
                for entry in traffic:
                    if entry.get("tag") in gone:
                        entry.pop("tag"), entry.pop("url", None)
        kept = [t for t in traffic if t["percent"] > 0 or t.get("tag")]
        self.services[name]["status"]["traffic"] = kept
        return GcloudResult(True, "", "")

    @staticmethod
    def _entry(name: str, item: dict) -> dict:
        entry = {"revisionName": item["revisionName"], "percent": item["percent"]}
        if item.get("tag"):
            entry |= {"tag": item["tag"], "url": f"https://{item['tag']}---{name}-x.a.run.app"}
        return entry


def policy(*roles: str, member: str = MEMBER, condition: str | None = None) -> dict:
    binding_extra = {"condition": {"expression": condition}} if condition else {}
    return {"bindings": [{"role": r, "members": [member], **binding_extra} for r in roles]}


def result(body) -> GcloudResult:
    return GcloudResult(True, json.dumps(body), "")


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> FakeGcloud:
    fake = FakeGcloud()
    monkeypatch.setattr(gcloud, "run_gcloud", fake)
    monkeypatch.setattr(deploy_steps, "WAIT_INTERVAL_SECONDS", 0)
    fake.reads["projects get-iam-policy proj"] = result(policy("roles/logging.logWriter"))
    return fake


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checked-out config repository with one app."""
    monkeypatch.delenv("PROJECT_ID", raising=False)
    monkeypatch.delenv("REGION", raising=False)
    folder = tmp_path / "config"
    (folder / APP).mkdir(parents=True)
    (folder / "env.conf").write_text('PROJECT_ID="${PROJECT_ID:-proj}"\nREGION="asia-southeast2"\n')
    (folder / APP / "service.yaml").write_text(yaml.safe_dump(MANIFEST, sort_keys=False))
    return folder


def check_deploy(config: Path, env: str = "dev", *extra: str) -> list[str]:
    return ["check-deploy", "--env", env, "--app", APP, "--config-dir", str(config), *extra]


def deploy(config: Path, env: str = "dev", *extra: str) -> list[str]:
    return ["deploy", "--env", env, "--app", APP, "--config-dir", str(config), *extra]


def state_dir(tmp_path: Path, env: str = "dev") -> Path:
    return tmp_path / ".ct" / env / APP


# ----- live IAM --------------------------------------------------------------


def test_live_iam_reads_project_assets_and_resources(cloud, config):
    secret = f"//secretmanager.googleapis.com/projects/proj/secrets/{KEY_SECRET}"
    dataset = "//bigquery.googleapis.com/projects/proj/datasets/d1"
    cloud.reads["projects get-iam-policy proj"] = result(
        {
            "bindings": [
                {"role": "roles/logging.logWriter", "members": [MEMBER]},
                {
                    "role": "roles/aiplatform.user",
                    "members": [MEMBER],
                    "condition": {"expression": "c1"},
                },
                {"role": "roles/owner", "members": ["user:someone@example.com"]},
            ]
        }
    )
    cloud.reads["asset search-all-iam-policies"] = result(
        [
            {
                "resource": f"//secretmanager.googleapis.com/projects/123456/secrets/{KEY_SECRET}",
                "policy": policy("roles/secretmanager.viewer"),
            },  # minutes old: the direct read wins
            {
                "resource": "//cloudresourcemanager.googleapis.com/projects/proj",
                "policy": policy("roles/logging.logWriter"),
            },  # the project: already read in step 1
            {
                "resource": dataset,
                "policy": policy("roles/bigquery.dataViewer"),
            },  # no direct reader
        ]
    )
    cloud.reads[f"secrets get-iam-policy {KEY_SECRET}"] = result(
        policy("roles/secretmanager.secretAccessor")
    )
    cloud.reads[f"run services get-iam-policy {APP}"] = GcloudResult(
        False, "", "ERROR: NOT_FOUND: service does not exist"
    )

    snapshot = read_live_iam(
        "proj", "asia-southeast2", ServiceManifest.load(config / APP / "service.yaml")
    )

    assert snapshot.project_number == "123456"
    assert snapshot.project_roles == ["roles/logging.logWriter"]
    assert snapshot.incomplete == []
    assert snapshot.bindings == [
        {"resource": dataset, "role": "roles/bigquery.dataViewer", "condition": None},
        {
            "resource": "//cloudresourcemanager.googleapis.com/projects/proj",
            "role": "roles/aiplatform.user",
            "condition": "c1",
        },
        {"resource": secret, "role": "roles/secretmanager.secretAccessor", "condition": None},
    ]


def test_live_iam_lists_what_it_could_not_read(cloud, config):
    cloud.failing |= {"projects get-iam-policy", f"secrets get-iam-policy {KEY_SECRET}"}
    snapshot = read_live_iam(
        "proj", "asia-southeast2", ServiceManifest.load(config / APP / "service.yaml")
    )
    assert snapshot.incomplete == [
        "//cloudresourcemanager.googleapis.com/projects/proj",
        f"//secretmanager.googleapis.com/projects/proj/secrets/{KEY_SECRET}",
    ]


# ----- check-deploy ----------------------------------------------------------


def test_allowed_gate_saves_token_and_otel(pipeline_env, cloud, config, tmp_path, capsys):
    pipeline_env(PIPELINE_RUN_ID="jenkins-7", PIPELINE_NAME="cloudrun-deploy-dev")
    ct = FakeControlTower({GATE: ok(GATE_ALLOWED)})
    assert main(check_deploy(config, "dev", "--config-commit", "f" * 40), ct.client) == 0

    request = ct.requests[-1]
    assert request.headers["Idempotency-Key"] == f"jenkins-7-staging-{'b' * 12}"
    body = ct.body()
    assert body["source_repo"] == f"AIP/{APP}"
    assert body["environment"] == "staging"
    assert body["image_digest"] == DIGEST
    assert body["service_account_email"] == SA
    assert body["litellm_key_secret_name"] == KEY_SECRET
    assert body["iam_roles"] == ["roles/logging.logWriter"]
    assert set(body["iam"]) == {"project_id", "project_number", "bindings", "incomplete", "read_at"}
    assert body["first_deploy"] is False
    assert body["pipeline_name"] == "cloudrun-deploy-dev"
    assert body["config_repo_folder"] == f"AIPC/cloudrun-athena-dev/{APP}"
    assert body["config_commit_id"] == "f" * 40

    state = state_dir(tmp_path)
    token = state / "deploy-token"
    assert token.read_text() == "deploy-token-1"
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert (state / "otel-attributes").read_text() == f"ct.release={RELEASE},ct.agent=greeter"
    assert json.loads((state / "gate.json").read_text()) == {
        "request_id": RELEASE,
        "decision": "allowed",
    }
    assert "ALLOWED. Release" in capsys.readouterr().out
    assert cloud.changes() == []  # the gate step changes nothing in the cloud


def test_blocked_gate_exits_2_and_keeps_no_token(pipeline_env, cloud, config, tmp_path, capsys):
    ct = FakeControlTower({GATE: ok(GATE_BLOCKED)})
    assert main(check_deploy(config), ct.client) == 2
    out, err = capsys.readouterr()
    assert "[FAIL] iam_roles_match: extra role roles/editor" in out
    assert "deploy BLOCKED by Control Tower" in err
    assert not (state_dir(tmp_path) / "deploy-token").exists()
    assert json.loads((state_dir(tmp_path) / "gate.json").read_text())["decision"] == "blocked"


def test_blocked_gate_only_warns_in_advisory_mode(pipeline_env, cloud, config, capsys):
    pipeline_env(CT_GATE_MODE="advisory")
    ct = FakeControlTower({GATE: ok(GATE_BLOCKED)})
    assert main(check_deploy(config), ct.client) == 0
    assert "WARNING (advisory mode, not blocking)" in capsys.readouterr().err


def test_first_production_deploy_is_flagged(pipeline_env, cloud, config):
    ct = FakeControlTower({GATE: ok(GATE_ALLOWED)})
    assert main(check_deploy(config, "prod"), ct.client) == 0
    assert ct.body()["environment"] == "production"
    assert ct.body()["first_deploy"] is True


def test_unpinned_image_is_bad_input(pipeline_env, cloud, config, capsys):
    manifest = yaml.safe_load((config / APP / "service.yaml").read_text())
    manifest["spec"]["template"]["spec"]["containers"][0]["image"] = f"reg/{APP}:unbuilt"
    (config / APP / "service.yaml").write_text(yaml.safe_dump(manifest))
    ct = FakeControlTower({})
    assert main(check_deploy(config), ct.client) == 1
    assert "not pinned to a digest" in capsys.readouterr().err
    assert ct.requests == []


def test_gate_refused_exits_3(pipeline_env, cloud, config, capsys):
    ct = FakeControlTower({GATE: httpx.Response(403, json={"code": "not_allowed"})})
    assert main(check_deploy(config), ct.client) == 3
    assert "gate request refused (HTTP 403)" in capsys.readouterr().err


# ----- deploy: staging -------------------------------------------------------


def test_staging_deploy_reports_and_waits(pipeline_env, cloud, config, tmp_path, capsys):
    ct = FakeControlTower(
        {
            GATE: ok(GATE_ALLOWED),
            DEPLOYMENTS: ok(DEPLOY_ANSWER),
            RELEASE_PATH: [release("evaluating", "wait"), release("live", "done")],
        }
    )
    assert main(check_deploy(config), ct.client) == 0
    assert main(deploy(config), ct.client) == 0

    rendered = cloud.rendered[-1]
    template = rendered["spec"]["template"]
    assert template["metadata"]["name"] == REVISION
    env = {e["name"]: e for e in template["spec"]["containers"][0]["env"]}
    assert env["OTEL_RESOURCE_ATTRIBUTES"]["value"] == f"ct.release={RELEASE},ct.agent=greeter"
    assert rendered["spec"]["traffic"] == [{"revisionName": REVISION, "percent": 100, "tag": TAG}]

    report = json.loads(ct.calls_to(DEPLOYMENTS)[0].content)
    assert report["deploy_token"] == "deploy-token-1"
    assert report["result"] == "succeeded"
    assert report["deploy_url"] == f"https://{APP}-x.a.run.app"
    assert report["runtime"]["revision"] == REVISION
    assert report["runtime"]["candidate_url"] == f"https://{TAG}---{APP}-x.a.run.app"
    assert report["runtime"]["traffic_percent"] == 100
    assert "service_url" not in report["runtime"]

    assert not (state_dir(tmp_path) / "deploy-token").exists()  # single use
    assert len(ct.calls_to(RELEASE_PATH)) == 2
    assert ct.calls_to(TRAFFIC) == []  # staging has no switch
    assert f"Release of {APP} to dev done" in capsys.readouterr().out


def test_deploy_without_an_allowed_gate_deploys_nothing(pipeline_env, cloud, config, capsys):
    ct = FakeControlTower({})
    assert main(deploy(config), ct.client) == 2
    assert "nothing deployed" in capsys.readouterr().err
    assert cloud.changes() == []


def test_failed_deploy_is_reported_as_failed(pipeline_env, cloud, config, capsys):
    cloud.failing.add("run services replace")
    ct = FakeControlTower({GATE: ok(GATE_ALLOWED), DEPLOYMENTS: ok(DEPLOY_ANSWER)})
    assert main(check_deploy(config), ct.client) == 0
    assert main(deploy(config), ct.client) == 1
    report = json.loads(ct.calls_to(DEPLOYMENTS)[0].content)
    assert (report["result"], report["runtime"]) == ("failed", {})
    assert "run services replace" in capsys.readouterr().err


def test_stopped_release_exits_2_with_sanity_details(pipeline_env, cloud, config, capsys):
    sanity = [{"check": "health", "result": "failed", "detail": "HTTP 503"}]
    ct = FakeControlTower(
        {
            GATE: ok(GATE_ALLOWED),
            DEPLOYMENTS: ok(DEPLOY_ANSWER),
            RELEASE_PATH: release("rejected", "stop", reason="sanity failed", sanity=sanity),
        }
    )
    assert main(check_deploy(config), ct.client) == 0
    assert main(deploy(config), ct.client) == 2
    out, err = capsys.readouterr()
    assert "sanity health: failed HTTP 503" in out
    assert "release stopped by Control Tower (rejected): sanity failed" in err


def test_eval_that_did_not_start_is_kicked(pipeline_env, cloud, config):
    ct = FakeControlTower(
        {
            GATE: ok(GATE_ALLOWED),
            DEPLOYMENTS: ok(DEPLOY_ANSWER),
            RELEASE_PATH: [release("deployed", "kick_eval"), release("live", "done")],
            KICK: ok({"state": "evaluating", "next": "wait"}),
        }
    )
    assert main(check_deploy(config), ct.client) == 0
    assert main(deploy(config), ct.client) == 0
    assert len(ct.calls_to(KICK)) == 1


# ----- deploy: production ----------------------------------------------------


def prod_answers(switch_revision: str = REVISION) -> dict:
    switch = {"token": "switch-token-1", "revision": switch_revision}
    return {
        GATE: ok(GATE_ALLOWED),
        DEPLOYMENTS: ok(DEPLOY_ANSWER),
        RELEASE_PATH: [
            release("evaluating", "wait"),
            release("sanity_passed", "switch", switch=switch),
        ],
        TRAFFIC: ok({"release_state": "live", "ticket_status": "done"}),
    }


def test_first_production_deploy_parks_then_switches(pipeline_env, cloud, config):
    ct = FakeControlTower(prod_answers())
    assert main(check_deploy(config, "prod"), ct.client) == 0
    assert main(deploy(config, "prod", "--parking-image", PARKING), ct.client) == 0

    parking, candidate = cloud.rendered
    assert parking["spec"]["template"]["spec"]["containers"][0]["image"] == PARKING
    assert parking["spec"]["traffic"] == [{"revisionName": f"{APP}-parking", "percent": 100}]
    assert candidate["spec"]["traffic"] == [
        {"revisionName": f"{APP}-parking", "percent": 100},
        {"revisionName": REVISION, "percent": 0, "tag": TAG},
    ]
    runtime = json.loads(ct.calls_to(DEPLOYMENTS)[0].content)["runtime"]
    assert (runtime["first_deploy"], runtime["traffic_percent"]) == (True, 0)
    assert runtime["previous_revision"] == f"{APP}-parking"

    traffic = json.loads(ct.calls_to(TRAFFIC)[0].content)
    assert traffic == {
        "switch_token": "switch-token-1",
        "result": "succeeded",
        "observed": {"revision": REVISION, "percent": 100},
    }
    serving = cloud.services[APP]["status"]["traffic"]
    assert [(t["revisionName"], t["percent"]) for t in serving if t["percent"]] == [(REVISION, 100)]


def test_production_update_keeps_the_serving_revision(pipeline_env, cloud, config):
    cloud.services[APP] = {
        "status": {
            "url": f"https://{APP}-x.a.run.app",
            "traffic": [
                {
                    "revisionName": f"{APP}-rdeadbeef",
                    "percent": 100,
                    "tag": "cdeadbeef",
                    "url": "https://cdeadbeef---x",
                },
            ],
        }
    }
    ct = FakeControlTower(prod_answers())
    assert main(check_deploy(config, "prod"), ct.client) == 0
    assert ct.body()["first_deploy"] is False
    assert main(deploy(config, "prod"), ct.client) == 0

    # The full traffic list is written: today's revision keeps 100%, its old tag goes.
    assert cloud.rendered[-1]["spec"]["traffic"] == [
        {"revisionName": f"{APP}-rdeadbeef", "percent": 100},
        {"revisionName": REVISION, "percent": 0, "tag": TAG},
    ]
    runtime = json.loads(ct.calls_to(DEPLOYMENTS)[0].content)["runtime"]
    assert runtime["previous_revision"] == f"{APP}-rdeadbeef"


def test_switch_removes_other_candidate_tags(cloud):
    cloud.services[APP] = {
        "status": {
            "url": "u",
            "traffic": [
                {"revisionName": f"{APP}-rdeadbeef", "percent": 100},
                {"revisionName": f"{APP}-r0badc0de", "percent": 0, "tag": "c0badc0de", "url": "x"},
                {"revisionName": REVISION, "percent": 0, "tag": TAG, "url": "y"},
                {"revisionName": f"{APP}-rdeadbeef", "percent": 0, "tag": "stable", "url": "z"},
            ],
        }
    }
    observed = cloud_run.switch_traffic(APP, project="proj", region="r", revision=REVISION)
    assert observed == {"revision": REVISION, "percent": 100}
    assert any(arg == "--remove-tags=c0badc0de" for call in cloud.calls for arg in call)
    tags = {t.get("tag") for t in cloud.services[APP]["status"]["traffic"]}
    assert tags == {TAG, "stable"}  # tags that are not candidate tags stay


def test_first_production_deploy_needs_the_parking_image(pipeline_env, cloud, config, capsys):
    ct = FakeControlTower(prod_answers())
    assert main(check_deploy(config, "prod"), ct.client) == 0
    assert main(deploy(config, "prod"), ct.client) == 1
    assert "needs the parking image" in capsys.readouterr().err
    assert json.loads(ct.calls_to(DEPLOYMENTS)[0].content)["result"] == "failed"
    assert cloud.changes() == []


def test_failed_switch_is_reported_and_exits_2(pipeline_env, cloud, config, capsys):
    ct = FakeControlTower(prod_answers())
    assert main(check_deploy(config, "prod"), ct.client) == 0
    cloud.failing.add("run services update-traffic")
    assert main(deploy(config, "prod", "--parking-image", PARKING), ct.client) == 2
    traffic = json.loads(ct.calls_to(TRAFFIC)[0].content)
    assert (traffic["result"], traffic["observed"]) == (
        "failed",
        {"revision": REVISION, "percent": 0},
    )
    assert "the old revision keeps serving" in capsys.readouterr().err


# ----- dry run ---------------------------------------------------------------


def test_dry_run_prints_requests_and_changes_nothing(pipeline_env, cloud, config, capsys):
    pipeline_env(DRY_RUN="1")
    ct = FakeControlTower({})
    assert main(check_deploy(config), ct.client) == 0
    assert main(deploy(config), ct.client) == 0
    out = capsys.readouterr().out
    assert f"+ POST https://ct.example{GATE} Idempotency-Key: local-staging-" in out
    assert "+ gcloud run services replace" in out
    assert f"name: {APP}-r00000000" in out
    assert ct.requests == []
    assert cloud.changes() == []
