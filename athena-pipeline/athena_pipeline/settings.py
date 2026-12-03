"""Settings for every athena command, read once from the environment."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# Athena environment (folder cloudrun-athena-<env>) -> Control Tower environment.
CONTROL_TOWER_ENVIRONMENT = {"dev": "staging", "uat": "staging", "prod": "production"}

GATE_MODES = ("enforce", "advisory")


@dataclass(frozen=True)
class Settings:
    ct_api_url: str = ""
    # enforce: a "no" from Control Tower stops the pipeline. advisory: only a warning.
    gate_mode: str = "enforce"
    # Control Tower repository id = <repo_prefix><app>, for example AIP/aix-agent-greeter.
    repo_prefix: str = "AIP/"
    # Files that one pipeline step leaves for the next step.
    state_dir: Path = Path(".ct")
    # Local runs only: get the ID token as this service account (gcloud impersonation).
    impersonate_sa: str = ""
    # Local Control Tower only: send X-CT-Dev-Machine instead of an ID token.
    dev_machine: str = ""
    # Build id or URL, stored by Control Tower with each record.
    pipeline_run_id: str | None = None
    # Deploy pipeline name, stored with the gate record (Jenkins: the job name).
    pipeline_name: str = "athena-deploy"
    # Print the requests and cloud commands; call nothing.
    dry_run: bool = False

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> "Settings":
        settings = cls(
            ct_api_url=environ.get("CT_API_URL", ""),
            gate_mode=environ.get("CT_GATE_MODE", "enforce"),
            repo_prefix=environ.get("CT_REPO_PREFIX", "AIP/"),
            state_dir=Path(environ.get("CT_STATE_DIR", ".ct")),
            impersonate_sa=environ.get("CT_IMPERSONATE_SA", ""),
            dev_machine=environ.get("CT_DEV_MACHINE", ""),
            pipeline_run_id=environ.get("PIPELINE_RUN_ID") or None,
            pipeline_name=environ.get("PIPELINE_NAME") or "athena-deploy",
            dry_run=environ.get("DRY_RUN", "0") == "1",
        )
        if settings.gate_mode not in GATE_MODES:
            raise ValueError(
                f"CT_GATE_MODE must be enforce or advisory (got '{settings.gate_mode}')"
            )
        return settings

    def repo_id(self, app: str) -> str:
        return f"{self.repo_prefix}{app}"
