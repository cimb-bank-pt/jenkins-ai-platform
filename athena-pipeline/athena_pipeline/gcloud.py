"""The gcloud commands the pipeline uses, in one place."""

import json
import subprocess
from dataclasses import dataclass
from typing import Any


class GcloudError(RuntimeError):
    """A gcloud command failed. The message has gcloud's own error text."""


@dataclass(frozen=True)
class GcloudResult:
    ok: bool
    output: str
    error: str

    def json(self) -> Any:
        return json.loads(self.output) if self.output else None


def run_gcloud(*args: str) -> GcloudResult:
    """Run gcloud. Never raises for a failed command: the caller decides."""
    try:
        result = subprocess.run(["gcloud", *args], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return GcloudResult(False, "", "gcloud is not installed")
    return GcloudResult(result.returncode == 0, result.stdout.strip(), result.stderr.strip())


def gcloud(*args: str) -> str:
    """Run gcloud and return its output. Raise GcloudError when it fails."""
    result = run_gcloud(*args)
    if not result.ok:
        raise GcloudError(f"gcloud {' '.join(args[:3])} failed: {result.error}")
    return result.output


def gcloud_or_empty(*args: str) -> str:
    """Run gcloud and return its output, or "" when it fails (the caller tries something else)."""
    result = run_gcloud(*args)
    return result.output if result.ok else ""
