"""athena set-identity and athena report-environment, against a fake GitHub and Control Tower."""

import base64
import json
from pathlib import Path

import httpx
import pytest
from conftest import FakeControlTower

from athena_pipeline.cli import main
from athena_pipeline.iac_steps import with_identity

MANIFEST = (Path(__file__).parent / "data" / "greeter2-service.yaml").read_text()
APP = "aix-agent-greeter2"
OLD_SA = "agt-greeter2-dev@devx-cimb-ct-poc.iam.gserviceaccount.com"
NEW_SA = "agt-greeter3-dev@devx-cimb-ct-poc.iam.gserviceaccount.com"
CONTENTS = f"/repos/o/cloudrun-athena-dev/contents/{APP}/service.yaml"
RECORDS = "/api/machine/v1/environment-records"
RECORD = {
    "runtime": "cloud_run",
    "gcp_project": "devx-cimb-ct-poc",
    "service_account_email": NEW_SA,
    "iam_roles": ["roles/cloudtrace.agent"],
    "iam_bindings": [],
    "litellm_key_secret_name": "litellm-key-greeter3-dev",
    "litellm_key_alias": "greeter3-dev",
    "budget": 50,
    "config_repo_folder": f"AIPC/cloudrun-athena-dev/{APP}",
}


@pytest.fixture
def record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    path = tmp_path / "ct-record.json"
    path.write_text(json.dumps(RECORD))
    return path


def github_file(text: str) -> httpx.Response:
    return httpx.Response(
        200, json={"content": base64.b64encode(text.encode()).decode(), "sha": "blob-1"}
    )


def set_identity(record: Path) -> list[str]:
    return [
        "set-identity",
        "--env",
        "dev",
        "--app",
        APP,
        "--record",
        str(record),
        "--config-repo",
        "https://github.com/o/cloudrun-athena-dev.git",
    ]


def report_environment(record: Path, *extra: str) -> list[str]:
    return ["report-environment", "--env", "dev", "--app", APP, "--record", str(record), *extra]


# ----- manifest edit ---------------------------------------------------------


def test_same_identity_keeps_the_file_byte_for_byte():
    assert with_identity(MANIFEST, OLD_SA, "litellm-key-greeter2-dev") == MANIFEST


def test_new_identity_changes_only_two_lines():
    changed = with_identity(MANIFEST, NEW_SA, "litellm-key-greeter3-dev")
    before, after = MANIFEST.splitlines(), changed.splitlines()
    assert len(before) == len(after)
    diff = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
    assert diff == [
        (f"      serviceAccountName: {OLD_SA}", f"      serviceAccountName: {NEW_SA}"),
        (
            "                  name: litellm-key-greeter2-dev",
            "                  name: litellm-key-greeter3-dev",
        ),
    ]


# ----- set-identity ----------------------------------------------------------


def test_identity_is_committed_with_skip_ci(pipeline_env, record, capsys):
    fake = FakeControlTower({CONTENTS: github_file(MANIFEST)})
    fake.answers[CONTENTS] = [
        github_file(MANIFEST),
        httpx.Response(200, json={"commit": {"sha": "c" * 40}}),
    ]
    assert main(set_identity(record), fake.client) == 0

    get, put = fake.requests
    assert (get.method, get.url.params["ref"]) == ("GET", "main")
    assert get.headers["Authorization"] == "Bearer test-token"
    body = json.loads(put.content)
    assert put.method == "PUT"
    assert (body["branch"], body["sha"]) == ("main", "blob-1")
    assert body["message"] == (
        f"iac(dev): {APP} runs as agt-greeter3-dev, key secret litellm-key-greeter3-dev [skip ci]"
    )
    text = base64.b64decode(body["content"]).decode()
    assert f"serviceAccountName: {NEW_SA}" in text
    assert "# Identity: agt-greeter2-dev, the agent's own account" in text  # comments stay
    out = capsys.readouterr().out
    assert f"+      serviceAccountName: {NEW_SA}" in out
    assert "test-token" not in out


def test_unchanged_identity_makes_no_commit(pipeline_env, record, capsys):
    same = {
        **RECORD,
        "service_account_email": OLD_SA,
        "litellm_key_secret_name": "litellm-key-greeter2-dev",
    }
    record.write_text(json.dumps(same))
    fake = FakeControlTower({CONTENTS: github_file(MANIFEST)})
    assert main(set_identity(record), fake.client) == 0
    assert [r.method for r in fake.requests] == ["GET"]
    assert "already runs as" in capsys.readouterr().out


def test_dry_run_shows_the_change_and_commits_nothing(pipeline_env, record, capsys):
    pipeline_env(DRY_RUN="1")
    fake = FakeControlTower({CONTENTS: github_file(MANIFEST)})
    assert main(set_identity(record), fake.client) == 0
    assert [r.method for r in fake.requests] == ["GET"]
    assert "+ commit to o/cloudrun-athena-dev main" in capsys.readouterr().out


def test_manifest_without_key_env_is_bad_input(pipeline_env, record, capsys):
    no_key = MANIFEST.replace("name: LITELLM_API_KEY", "name: OTHER_KEY")
    fake = FakeControlTower({CONTENTS: github_file(no_key)})
    assert main(set_identity(record), fake.client) == 1
    assert "no LITELLM_API_KEY" in capsys.readouterr().err


def test_github_refusal_exits_1(pipeline_env, record, capsys):
    fake = FakeControlTower({CONTENTS: httpx.Response(404, json={"message": "Not Found"})})
    assert main(set_identity(record), fake.client) == 1
    assert "refused (HTTP 404)" in capsys.readouterr().err


def test_record_without_account_is_bad_input(pipeline_env, record, capsys):
    record.write_text(json.dumps({**RECORD, "service_account_email": ""}))
    assert main(set_identity(record), FakeControlTower({}).client) == 1
    assert "no service_account_email" in capsys.readouterr().err


# ----- report-environment ----------------------------------------------------


def test_record_goes_to_control_tower(pipeline_env, record, capsys):
    pipeline_env(PIPELINE_RUN_ID="http://jenkins/job/iac/7/")
    answer = {"proposal_id": "p-1", "ticket_ref": "CT-8", "status": "pending"}
    ct = FakeControlTower({RECORDS: httpx.Response(201, json=answer)})
    assert main(report_environment(record, "--iac-commit", "d" * 40), ct.client) == 0
    assert ct.body() == {
        "source_repo": f"AIP/{APP}",
        "environment": "staging",
        "record": RECORD,
        "terraform": {"run_id": "http://jenkins/job/iac/7/", "config_commit": "d" * 40},
    }
    assert "proposal p-1 on CT-8: pending" in capsys.readouterr().out


def test_no_open_ticket_exits_3(pipeline_env, record, capsys):
    ct = FakeControlTower({RECORDS: httpx.Response(404, json={"code": "not_found"})})
    assert main(report_environment(record), ct.client) == 3
    assert "environment record refused (HTTP 404)" in capsys.readouterr().err


def test_missing_record_file_is_bad_input(pipeline_env, tmp_path, capsys):
    assert main(report_environment(tmp_path / "none.json"), FakeControlTower({}).client) == 1
    assert "no Terraform record" in capsys.readouterr().err
