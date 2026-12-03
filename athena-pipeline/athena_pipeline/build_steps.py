"""The BUILD pipeline steps that talk to Control Tower.

check_commit   before the build: may this commit be built (staging) or
               promoted (production)? A "no" stops the pipeline.
report_build   after the build: tell Control Tower which image came from which
               commit, and where the eval cases are.
"""

import hashlib
from pathlib import Path

from athena_pipeline import inputs
from athena_pipeline.control_tower import CommitDecision, ControlTowerClient
from athena_pipeline.gcloud import gcloud
from athena_pipeline.run_state import RunState
from athena_pipeline.settings import Settings


class Blocked(Exception):
    """Control Tower said no. The pipeline must stop (enforce mode)."""


def check_commit(
    ct: ControlTowerClient,
    settings: Settings,
    *,
    env: str,
    app: str,
    commit: str,
    git_ref: str | None,
) -> CommitDecision | None:
    commit = inputs.full_commit_id(commit)
    ct_env = inputs.environment(env)
    repo = settings.repo_id(app)
    print(f"===> Control Tower: may {repo} {commit[:12]} go to {ct_env}?")
    decision = ct.check_commit(
        source_repo=repo, environment=ct_env, commit_id=commit, git_ref=git_ref
    )
    if decision is None:  # dry run
        return None
    for check in decision.checks:
        print(
            f"     [{'pass' if check.passed else 'FAIL'}] {check.name}"
            + ("" if check.passed else f": {check.message}")
        )
    RunState(settings.state_dir).save_commit_check(decision.raw)
    if not decision.allowed:
        raise Blocked(f"commit BLOCKED by Control Tower: {decision.reason}")
    staging_image = f"; staging image {decision.image_digest}" if decision.image_digest else ""
    print(f"     ALLOWED ({decision.mode or '-'}){staging_image}")
    return decision


def report_build(
    ct: ControlTowerClient,
    settings: Settings,
    *,
    env: str,
    app: str,
    commit: str,
    tag: str | None,
    image: str,
    cases_file: Path,
    cases_bucket: str,
) -> None:
    commit = inputs.full_commit_id(commit)
    inputs.environment(env)
    repo = settings.repo_id(app)
    if not cases_file.is_file():
        raise inputs.BadInput(f"no {cases_file}: the eval needs the developer's test cases")

    digest = inputs.image_digest(_digest_of(image, settings.dry_run))
    if not settings.dry_run:
        RunState(settings.state_dir).save_digest(digest)

    cases_uri = f"gs://{cases_bucket}/{repo}/{commit}/cases.yaml"
    cases_sha256 = hashlib.sha256(cases_file.read_bytes()).hexdigest()
    _upload(cases_file, cases_uri, settings.dry_run)

    print(f"===> Control Tower: report build {repo} {commit[:12]} -> {digest[:19]}...")
    answer = ct.report_build(
        image_digest=digest,
        repo=repo,
        commit_id=commit,
        image_tag=tag,
        commit_check_id=RunState(settings.state_dir).allowed_commit_check_id(),
        eval_cases_uri=cases_uri,
        eval_cases_sha256=cases_sha256,
    )
    if answer is not None:
        print("     build recorded")


def _digest_of(image: str, dry_run: bool) -> str:
    """The digest (sha256:...) of an image such as <registry>/<app>:<tag>."""
    if dry_run:
        print(f"   + gcloud artifacts docker images describe {image}")
        return "sha256:" + "0" * 64
    return gcloud(
        "artifacts", "docker", "images", "describe", image, "--format=value(image_summary.digest)"
    )


def _upload(file: Path, uri: str, dry_run: bool) -> None:
    if dry_run:
        print(f"   + gcloud storage cp {file} {uri}")
        return
    gcloud("storage", "cp", "--quiet", str(file), uri)
