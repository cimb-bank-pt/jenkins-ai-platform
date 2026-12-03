"""The DEPLOY pipeline steps that talk to Control Tower.

    check_deploy   read the live IAM of the agent's account, then ask the gate. A "no" stops
                   the pipeline before anything is deployed.
    deploy         deploy the revision (testing 100%, production 0% candidate), report it,
                   wait for Control Tower (eval, sanity), and in production switch the traffic
                   only when Control Tower allows it.
Between the two, the pipeline may run other reconcile steps (agent engine, RAG corpora).
Each app keeps its own run files in <CT_STATE_DIR>/<env>/<app>, so one pipeline run can deploy
several apps.
"""

import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from athena_pipeline import cloud_run, inputs
from athena_pipeline import run_state as files
from athena_pipeline.control_tower import Blocked, ControlTowerClient, ControlTowerError
from athena_pipeline.env_conf import read_env_conf
from athena_pipeline.gcloud import GcloudError
from athena_pipeline.live_iam import IamSnapshot, read_live_iam
from athena_pipeline.manifest import ServiceManifest
from athena_pipeline.run_state import RunState
from athena_pipeline.settings import Settings

WAIT_INTERVAL_SECONDS = 10
WAIT_TIMEOUT_SECONDS = 2700
MAX_EVAL_KICKS = 3
DRY_RUN_RELEASE = "00000000-0000-0000-0000-000000000000"


@dataclass(frozen=True)
class Target:
    """One app in one environment, as the config repository describes it."""

    env: str
    ct_env: str
    app: str
    repo: str
    manifest: ServiceManifest
    project: str
    region: str


def check_deploy(
    ct: ControlTowerClient,
    settings: Settings,
    *,
    env: str,
    app: str,
    config_dir: Path,
    config_commit: str | None = None,
) -> None:
    target = _target(settings, env, app, config_dir)
    state = _state(settings, env, app)
    for name in (
        files.IAM,
        files.GATE,
        files.DEPLOY_TOKEN,
        files.OTEL,
        files.RUNTIME,
        files.RELEASE,
    ):
        state.remove(name)
    manifest = target.manifest

    first_deploy = (
        env == "prod"
        and not settings.dry_run
        and cloud_run.describe_service(manifest.name, target.project, target.region) is None
    )

    print("===> Live IAM of the agent's account")
    iam = (
        IamSnapshot(target.project, "")
        if settings.dry_run
        else read_live_iam(target.project, target.region, manifest)
    )
    roles = ", ".join(iam.project_roles)
    not_read = f"; NOT READ: {', '.join(iam.incomplete)}" if iam.incomplete else ""
    print(f"     project roles: {roles}; other bindings: {len(iam.bindings)}{not_read}")
    state.write_json(files.IAM, asdict(iam))

    digest = manifest.image_digest or ""
    body: dict[str, Any] = {
        "source_repo": target.repo,
        "environment": target.ct_env,
        "image_digest": digest,
        "service_account_email": manifest.service_account,
        "iam_roles": iam.project_roles,
        "litellm_key_secret_name": manifest.key_secret,
        "iam": iam.gate_iam(),
        "first_deploy": first_deploy,
        "pipeline_name": settings.pipeline_name,
        "config_repo_folder": f"AIPC/cloudrun-athena-{env}/{app}",
        "config_commit_id": config_commit,
    }
    idempotency_key = f"{settings.pipeline_run_id or 'local'}-{target.ct_env}-{digest[7:19]}"
    print(f"===> Control Tower gate: {target.repo} -> {target.ct_env} ({settings.gate_mode})")
    print(f"     image {digest[:19]}...; runs as {manifest.service_account}")
    print(f"     key secret {manifest.key_secret}")
    decision = ct.ask_gate(body, idempotency_key)
    if decision is None:  # dry run
        return
    for check in decision.checks:
        print(
            f"     [{'pass' if check.passed else 'FAIL'}] {check.name}"
            + ("" if check.passed else f": {check.message}")
        )
    state.write_json(
        files.GATE,
        {
            "request_id": decision.request_id,
            "decision": "allowed" if decision.allowed else "blocked",
        },
    )
    if not decision.allowed:
        raise Blocked(f"deploy BLOCKED by Control Tower: {decision.reason}")
    state.save_deploy_token(decision.deploy_token or "")
    state.write_text(files.OTEL, decision.otel_attributes)
    until = decision.token_expires_at
    print(f"     ALLOWED. Release {decision.request_id} (token valid until {until})")


def deploy(
    ct: ControlTowerClient,
    settings: Settings,
    *,
    env: str,
    app: str,
    config_dir: Path,
    parking_image: str = "",
) -> None:
    target = _target(settings, env, app, config_dir)
    state = _state(settings, env, app)
    gate = state.read_json(files.GATE) or {}
    if gate.get("decision") != "allowed" and not settings.dry_run:
        raise Blocked("no allowed gate answer for this run; nothing deployed")
    release_id = gate.get("request_id") or DRY_RUN_RELEASE
    production = env == "prod"

    try:
        runtime = cloud_run.deploy_revision(
            target.manifest,
            project=target.project,
            region=target.region,
            release_id=release_id,
            otel_attributes=state.read_text(files.OTEL),
            production=production,
            parking_image=parking_image,
            dry_run=settings.dry_run,
        )
    except GcloudError:
        try:  # tell Control Tower, but keep the deploy error as the reason the step failed
            _report(ct, state, "failed", None, {}, settings.dry_run)
        except ControlTowerError as error:
            print(f"     (the failed deploy could not be reported: {error})")
        raise
    state.write_json(files.RUNTIME, asdict(runtime))
    _report(ct, state, "succeeded", runtime.service_url, runtime.report(), settings.dry_run)
    if settings.dry_run:
        return

    status = _wait_for_release(ct, release_id)
    state.write_json(
        files.RELEASE,
        {"release_id": release_id, "state": status.get("state"), "next": status.get("next")},
    )
    if production:
        _switch(ct, target, release_id)
    print(f"===> Release of {app} to {env} done")


def _state(settings: Settings, env: str, app: str) -> RunState:
    return RunState(settings.state_dir / env / app)


def _target(settings: Settings, env: str, app: str, config_dir: Path) -> Target:
    ct_env = inputs.environment(env)
    path = config_dir / app / "service.yaml"
    if not path.is_file():
        raise inputs.BadInput(f"no {path}")
    manifest = ServiceManifest.load(path)
    if not manifest.image_digest:
        raise inputs.BadInput(f"{path}: the image is not pinned to a digest ({manifest.image})")
    if not manifest.service_account:
        raise inputs.BadInput(f"{path}: no serviceAccountName")
    if not manifest.key_secret:
        raise inputs.BadInput(f"{path}: no LITELLM_API_KEY secret")
    conf = read_env_conf(config_dir / "env.conf")
    return Target(
        env, ct_env, app, settings.repo_id(app), manifest, conf["PROJECT_ID"], conf["REGION"]
    )


def _report(
    ct: ControlTowerClient,
    state: RunState,
    result: str,
    url: str | None,
    runtime: dict[str, Any],
    dry_run: bool,
) -> None:
    print(f"===> Control Tower: deploy {result}")
    token = state.take_deploy_token()
    if not token:
        if dry_run:
            print("   + (no deploy token: dry run)")
            return
        raise ControlTowerError("no deploy token for this run; nothing to report")
    answer = ct.report_deploy(deploy_token=token, result=result, deploy_url=url, runtime=runtime)
    if answer:
        state.write_json(
            files.RELEASE,
            {"release_id": answer.get("release_id"), "state": answer.get("release_state")},
        )
        release, ticket = answer.get("release_id", "-"), answer.get("ticket_stage", "-")
        print(
            f"     release {release}: {answer.get('release_state', '-')}; "
            f"ticket stage {ticket}, status {answer.get('ticket_status', '-')}"
        )


def _wait_for_release(ct: ControlTowerClient, release_id: str) -> dict[str, Any]:
    """Poll the release until Control Tower says switch or done. 'stop' raises Blocked."""
    print(f"===> Control Tower: wait for release {release_id}")
    started, last, kicks = time.monotonic(), None, 0
    while True:
        status = ct.release(release_id) or {}
        state_name, next_step = status.get("state"), status.get("next")
        if state_name != last:
            evaluation = status.get("eval") or {}
            rate = (
                f"; pass rate {evaluation['pass_rate']} / threshold {evaluation.get('threshold')}"
                if evaluation.get("pass_rate") is not None
                else ""
            )
            print(f"     {datetime.now(UTC):%H:%M:%S} {state_name} (next: {next_step}){rate}")
            last = state_name
        if next_step in ("done", "switch"):
            return status
        if next_step == "stop":
            for check in status.get("sanity") or []:
                if check.get("result") != "passed":
                    detail = check.get("detail") or ""
                    print(f"     sanity {check.get('check')}: {check.get('result')} {detail}")
            raise Blocked(
                f"release stopped by Control Tower ({state_name}): {status.get('reason') or '-'}"
            )
        if next_step == "kick_eval" and kicks < MAX_EVAL_KICKS:
            kicks += 1
            again = f"({kicks}/{MAX_EVAL_KICKS})"
            print(f"     the eval job did not start; ask Control Tower again {again}")
            ct.kick_eval(release_id)
        if time.monotonic() - started >= WAIT_TIMEOUT_SECONDS:
            raise ControlTowerError(
                f"release {release_id} still {state_name} after {WAIT_TIMEOUT_SECONDS}s"
            )
        time.sleep(WAIT_INTERVAL_SECONDS)


def _switch(ct: ControlTowerClient, target: Target, release_id: str) -> None:
    print(f"===> Control Tower: switch traffic for release {release_id}")
    status = ct.release(release_id) or {}
    if status.get("next") != "switch":
        raise Blocked(f"Control Tower does not allow the switch: state {status.get('state')}")
    token, revision = status["switch"]["token"], status["switch"]["revision"]
    try:
        observed = cloud_run.switch_traffic(
            target.manifest.name, project=target.project, region=target.region, revision=revision
        )
    except GcloudError as error:
        print(f"     switch failed: {error}")
        observed = {}
    result = "succeeded" if observed.get("percent") == 100 else "failed"
    if result == "failed":  # Control Tower records that the candidate has no traffic
        observed = {"revision": revision, "percent": 0}
    answer = ct.report_traffic(release_id, switch_token=token, result=result, observed=observed)
    answer = answer or {}
    release_state, ticket = answer.get("release_state", "-"), answer.get("ticket_status", "-")
    print(f"     release {release_state}; ticket {ticket}")
    if result != "succeeded":
        raise Blocked("traffic switch failed; the old revision keeps serving")
