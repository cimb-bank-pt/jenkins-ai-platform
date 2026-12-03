"""athena check-commit and athena report-build, against a fake Control Tower."""

import json

import httpx
from conftest import COMMIT, DIGEST, FakeControlTower

from athena_pipeline import build_steps, google_identity
from athena_pipeline.cli import main

ALLOWED = {
    "decision": "allowed",
    "mode": "build",
    "check_id": "chk-1",
    "checks": [
        {"name": "repository_registered", "passed": True},
        {"name": "commit_matches", "passed": True},
    ],
}
BLOCKED = {
    "decision": "blocked",
    "check_id": "chk-2",
    "reason": "record this commit at stage 9 first",
    "checks": [
        {"name": "repository_registered", "passed": True},
        {
            "name": "commit_matches",
            "passed": False,
            "message": "record this commit at stage 9 first",
        },
    ],
}


def check_commit(*extra: str) -> list[str]:
    return [
        "check-commit",
        "--env",
        "dev",
        "--app",
        "aix-agent-greeter",
        "--commit",
        COMMIT,
        *extra,
    ]


def report_build(cases: str) -> list[str]:
    return [
        "report-build",
        "--env",
        "dev",
        "--app",
        "aix-agent-greeter",
        "--commit",
        COMMIT,
        "--tag",
        "staging-v1.0.0",
        "--image",
        "reg/aix-agent-greeter:staging-v1.0.0",
        "--cases",
        cases,
        "--cases-bucket",
        "cases-bucket",
    ]


# ----- check-commit ----------------------------------------------------------


def test_allowed_commit_is_saved_and_exits_0(pipeline_env, tmp_path, capsys):
    ct = FakeControlTower({"/api/machine/v1/commit-checks": httpx.Response(201, json=ALLOWED)})
    assert main(check_commit("--ref", "refs/tags/staging-v1.0.0"), ct.client) == 0
    assert json.loads((tmp_path / ".ct" / "commit-check.json").read_text())["check_id"] == "chk-1"
    assert "ALLOWED (build)" in capsys.readouterr().out


def test_request_names_repo_environment_and_ref(pipeline_env):
    pipeline_env(PIPELINE_RUN_ID="cloudbuild/123")
    ct = FakeControlTower({"/api/machine/v1/commit-checks": httpx.Response(201, json=ALLOWED)})
    main(check_commit("--ref", "refs/tags/staging-v1.0.0"), ct.client)
    assert ct.body() == {
        "source_repo": "AIP/aix-agent-greeter",
        "environment": "staging",
        "commit_id": COMMIT,
        "git_ref": "refs/tags/staging-v1.0.0",
        "pipeline_run_id": "cloudbuild/123",
    }
    assert ct.requests[0].headers["X-CT-Dev-Machine"] == "ct-build@test"


def test_prod_maps_to_production_and_a_missing_ref_is_null(pipeline_env):
    ct = FakeControlTower({"/api/machine/v1/commit-checks": httpx.Response(201, json=ALLOWED)})
    main(
        ["check-commit", "--env", "prod", "--app", "aix-agent-greeter", "--commit", COMMIT],
        ct.client,
    )
    assert ct.body()["environment"] == "production"
    assert ct.body()["git_ref"] is None


def test_blocked_commit_prints_the_failed_checks_and_exits_2(pipeline_env, capsys):
    ct = FakeControlTower({"/api/machine/v1/commit-checks": httpx.Response(201, json=BLOCKED)})
    assert main(check_commit(), ct.client) == 2
    out, err = capsys.readouterr()
    assert "[FAIL] commit_matches: record this commit at stage 9 first" in out
    assert "commit BLOCKED by Control Tower" in err


def test_advisory_mode_only_warns(pipeline_env, capsys):
    pipeline_env(CT_GATE_MODE="advisory")
    ct = FakeControlTower({"/api/machine/v1/commit-checks": httpx.Response(201, json=BLOCKED)})
    assert main(check_commit(), ct.client) == 0
    assert "WARNING (advisory mode, not blocking)" in capsys.readouterr().err


def test_short_commit_is_refused_before_any_call(pipeline_env):
    ct = FakeControlTower({})
    args = ["check-commit", "--env", "dev", "--app", "aix-agent-greeter", "--commit", "abc123"]
    assert main(args, ct.client) == 1
    assert ct.requests == []


def test_dry_run_prints_the_request_and_calls_nothing(pipeline_env, capsys):
    pipeline_env(DRY_RUN="1")
    ct = FakeControlTower({})
    assert main(check_commit(), ct.client) == 0
    assert ct.requests == []
    assert "+ POST https://ct.example/api/machine/v1/commit-checks" in capsys.readouterr().out


# ----- report-build ----------------------------------------------------------


def fake_gcloud(calls):
    def run(*args):
        calls.append(args)
        return DIGEST if args[:3] == ("artifacts", "docker", "images") else ""

    return run


def test_build_report_names_the_allowed_check_and_the_cases(pipeline_env, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(build_steps, "gcloud", fake_gcloud(calls))
    cases = tmp_path / "cases.yaml"
    cases.write_text("version: 1\n")
    (tmp_path / ".ct").mkdir()
    (tmp_path / ".ct" / "commit-check.json").write_text(json.dumps(ALLOWED))
    ct = FakeControlTower({"/api/machine/v1/builds": httpx.Response(201, json={})})

    assert main(report_build(str(cases)), ct.client) == 0
    body = ct.body()
    assert body["commit_check_id"] == "chk-1"
    assert body["image_digest"] == DIGEST
    assert body["eval_cases_uri"] == f"gs://cases-bucket/AIP/aix-agent-greeter/{COMMIT}/cases.yaml"
    assert len(body["eval_cases_sha256"]) == 64
    assert (tmp_path / ".ct" / "digest").read_text().strip() == DIGEST
    assert ("storage", "cp", "--quiet", str(cases), body["eval_cases_uri"]) in calls


def test_a_blocked_last_check_sends_no_check_id(pipeline_env, tmp_path, monkeypatch):
    monkeypatch.setattr(build_steps, "gcloud", fake_gcloud([]))
    cases = tmp_path / "cases.yaml"
    cases.write_text("version: 1\n")
    (tmp_path / ".ct").mkdir()
    (tmp_path / ".ct" / "commit-check.json").write_text(json.dumps(BLOCKED))
    ct = FakeControlTower({"/api/machine/v1/builds": httpx.Response(201, json={})})
    main(report_build(str(cases)), ct.client)
    assert ct.body()["commit_check_id"] is None


def test_refused_build_report_exits_3_with_the_reason(pipeline_env, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(build_steps, "gcloud", fake_gcloud([]))
    cases = tmp_path / "cases.yaml"
    cases.write_text("version: 1\n")
    refused = httpx.Response(409, json={"code": "commit_check_required"})
    ct = FakeControlTower({"/api/machine/v1/builds": refused})
    assert main(report_build(str(cases)), ct.client) == 3
    assert "build report refused (HTTP 409)" in capsys.readouterr().err


def test_missing_cases_file_stops_before_any_call(pipeline_env, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(build_steps, "gcloud", fake_gcloud(calls))
    ct = FakeControlTower({})
    assert main(report_build(str(tmp_path / "missing.yaml")), ct.client) == 1
    assert ct.requests == [] and calls == []


def test_an_unreadable_digest_is_refused(pipeline_env, tmp_path, monkeypatch):
    monkeypatch.setattr(build_steps, "gcloud", lambda *args: "not-a-digest")
    cases = tmp_path / "cases.yaml"
    cases.write_text("version: 1\n")
    ct = FakeControlTower({})
    assert main(report_build(str(cases)), ct.client) == 1
    assert ct.requests == []


# ----- identity ----------------------------------------------------------------


def test_impersonation_gets_the_token_from_gcloud(pipeline_env, monkeypatch):
    pipeline_env(CT_DEV_MACHINE=None, CT_IMPERSONATE_SA="ct-build@p.iam.gserviceaccount.com")
    seen = []
    monkeypatch.setattr(
        google_identity, "gcloud_or_empty", lambda *args: seen.append(args) or "eyJ.token.sig"
    )
    ct = FakeControlTower({"/api/machine/v1/commit-checks": httpx.Response(201, json=ALLOWED)})
    assert main(check_commit(), ct.client) == 0
    assert ct.requests[0].headers["Authorization"] == "Bearer eyJ.token.sig"
    assert "--impersonate-service-account=ct-build@p.iam.gserviceaccount.com" in seen[0]


def test_no_token_exits_3(pipeline_env, monkeypatch, capsys):
    pipeline_env(CT_DEV_MACHINE=None)
    monkeypatch.setattr(google_identity, "id_token_for", lambda *args: "")
    monkeypatch.setattr("athena_pipeline.control_tower.id_token_for", lambda *args: "")
    ct = FakeControlTower({})
    assert main(check_commit(), ct.client) == 3
    assert "could not get a Google ID token" in capsys.readouterr().err
