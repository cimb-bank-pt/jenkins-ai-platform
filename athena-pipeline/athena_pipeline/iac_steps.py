"""The IaC pipeline steps after `terraform apply` of one agent root (Control Tower stage 8 / 12).

    set_identity        write the agent's account and LiteLLM key secret from the Terraform
                        record into <config repo>/<app>/service.yaml and commit it to main with
                        [skip ci] (so the commit deploys nothing). Comments and layout stay.
    report_environment  send the Terraform record to Control Tower as a proposal. The Platform
                        Engineer confirms it on the ticket ("Use Terraform values").

The record is `terraform output -json ct_record` of the root (modules/agent-identity).
"""

import difflib
import io
import json
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from athena_pipeline import inputs
from athena_pipeline.control_tower import ControlTowerClient
from athena_pipeline.github import GitHubClient, repo_from_url
from athena_pipeline.settings import Settings

CONFIG_BRANCH = "main"


def read_record(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise inputs.BadInput(f"no Terraform record in {path}")
    record = json.loads(path.read_text())
    for key in ("service_account_email", "litellm_key_secret_name"):
        if not record.get(key):
            raise inputs.BadInput(f"{path}: the record has no {key}")
    return record


def set_identity(
    github: GitHubClient,
    settings: Settings,
    *,
    env: str,
    app: str,
    record_file: Path,
    config_repo_url: str,
) -> None:
    inputs.environment(env)
    record = read_record(record_file)
    account, secret = record["service_account_email"], record["litellm_key_secret_name"]
    repo, path = repo_from_url(config_repo_url), f"{app}/service.yaml"

    print(f"===> Manifest {repo}/{path}: account + key secret")
    current = github.read_file(repo, path, CONFIG_BRANCH)
    changed = with_identity(current.text, account, secret)
    if changed == current.text:
        print(f"     already runs as {account} with key secret {secret}")
        return
    print(
        "".join(
            difflib.unified_diff(
                current.text.splitlines(True),
                changed.splitlines(True),
                f"a/{path}",
                f"b/{path}",
                n=1,
            )
        ).rstrip()
    )
    message = f"iac({env}): {app} runs as {account.split('@')[0]}, key secret {secret} [skip ci]"
    if settings.dry_run:
        print(f"   + commit to {repo} {CONFIG_BRANCH}: {message}")
        return
    commit = github.commit_file(repo, path, CONFIG_BRANCH, changed, current.sha, message)
    print(f"     committed {commit[:12]} to {repo} {CONFIG_BRANCH}")


def with_identity(manifest: str, account: str, secret: str) -> str:
    """The manifest text with serviceAccountName and the LITELLM_API_KEY secret set."""
    yaml = YAML()  # round trip: comments, order and quotes stay
    yaml.preserve_quotes = True
    yaml.width = 4096
    yaml.indent(mapping=2, sequence=4, offset=2)
    data = yaml.load(manifest)
    spec = data["spec"]["template"]["spec"]
    spec["serviceAccountName"] = account
    key = next(
        (e for e in spec["containers"][0].get("env") or [] if e.get("name") == "LITELLM_API_KEY"),
        None,
    )
    if key is None:
        raise inputs.BadInput("the manifest has no LITELLM_API_KEY env var; add it first")
    key["valueFrom"]["secretKeyRef"]["name"] = secret
    out = io.StringIO()
    yaml.dump(data, out)
    return out.getvalue()


def report_environment(
    ct: ControlTowerClient,
    settings: Settings,
    *,
    env: str,
    app: str,
    record_file: Path,
    iac_commit: str | None,
) -> None:
    ct_env = inputs.environment(env)
    record = read_record(record_file)
    repo = settings.repo_id(app)
    print(f"===> Control Tower: Terraform values for {repo} ({ct_env})")
    answer = ct.report_environment(
        {
            "source_repo": repo,
            "environment": ct_env,
            "record": record,
            "terraform": {"run_id": settings.pipeline_run_id, "config_commit": iac_commit},
        }
    )
    if answer:
        print(
            f"     proposal {answer.get('proposal_id')} on {answer.get('ticket_ref') or '-'}: "
            f"{answer.get('status')}"
        )
