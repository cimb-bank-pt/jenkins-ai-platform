"""Files that one pipeline step leaves for the next step (folder CT_STATE_DIR, default .ct).

The names are the same as the bash scripts used, so old and new steps can share one run.
"""

import json
import os
from pathlib import Path
from typing import Any

COMMIT_CHECK = "commit-check.json"  # build: Control Tower's answer to the commit check
DIGEST = "digest"  # build: the image digest the build made (or production reuses)
IAM = "iam.json"  # deploy: the live IAM snapshot sent to the gate
GATE = "gate.json"  # deploy: {request_id, decision}
DEPLOY_TOKEN = "deploy-token"  # deploy: single-use token for the deploy report (mode 0600)
OTEL = "otel-attributes"  # deploy: OTEL_RESOURCE_ATTRIBUTES from the gate answer
RUNTIME = "runtime.json"  # deploy: what the deploy made (revision, tag, candidate URL, ...)
RELEASE = "release.json"  # deploy: {release_id, state, next}


class RunState:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    # ----- build -------------------------------------------------------------

    def save_commit_check(self, answer: dict[str, Any]) -> None:
        self.write_json(COMMIT_CHECK, answer)

    def allowed_commit_check_id(self) -> str | None:
        """The id of the last commit check, only when Control Tower allowed it."""
        answer = self.read_json(COMMIT_CHECK) or {}
        return answer.get("check_id") if answer.get("decision") == "allowed" else None

    def save_digest(self, digest: str) -> None:
        self.write_text(DIGEST, digest + "\n")

    # ----- deploy ------------------------------------------------------------

    def save_deploy_token(self, token: str) -> None:
        path = self._path(DEPLOY_TOKEN)
        path.write_text(token)
        os.chmod(path, 0o600)

    def take_deploy_token(self) -> str | None:
        """Read the deploy token and remove it: it can be used only once."""
        path = self.folder / DEPLOY_TOKEN
        if not path.exists():
            return None
        token = path.read_text().strip()
        path.unlink()
        return token or None

    def remove(self, name: str) -> None:
        (self.folder / name).unlink(missing_ok=True)

    # ----- files -------------------------------------------------------------

    def write_json(self, name: str, data: Any) -> None:
        self._path(name).write_text(json.dumps(data))

    def read_json(self, name: str) -> Any:
        path = self.folder / name
        return json.loads(path.read_text()) if path.exists() else None

    def write_text(self, name: str, text: str) -> None:
        self._path(name).write_text(text)

    def read_text(self, name: str) -> str:
        path = self.folder / name
        return path.read_text().strip() if path.exists() else ""

    def _path(self, name: str) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        return self.folder / name
