"""Files that one pipeline step leaves for the next step (folder CT_STATE_DIR, default .ct).

The names are the same as the bash scripts used, so old and new steps can share
one run while the move to Python is in progress.
"""

import json
from pathlib import Path
from typing import Any

COMMIT_CHECK = "commit-check.json"  # Control Tower's answer to the commit check
DIGEST = "digest"  # the image digest the build made (or production reuses)


class RunState:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def save_commit_check(self, answer: dict[str, Any]) -> None:
        self._write(COMMIT_CHECK, json.dumps(answer))

    def allowed_commit_check_id(self) -> str | None:
        """The id of the last commit check, only when Control Tower allowed it."""
        path = self.folder / COMMIT_CHECK
        if not path.exists():
            return None
        answer = json.loads(path.read_text())
        return answer.get("check_id") if answer.get("decision") == "allowed" else None

    def save_digest(self, digest: str) -> None:
        self._write(DIGEST, digest + "\n")

    def _write(self, name: str, text: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_text(text)
