"""The few gcloud commands the pipeline uses, in one place."""

import subprocess


class GcloudError(RuntimeError):
    """A gcloud command failed. The message has gcloud's own error text."""


def gcloud(*args: str) -> str:
    """Run gcloud and return its output. Raise GcloudError when it fails."""
    result = subprocess.run(["gcloud", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise GcloudError(
            f"gcloud {args[0]} {args[1] if len(args) > 1 else ''} failed: {result.stderr.strip()}"
        )
    return result.stdout.strip()


def gcloud_or_empty(*args: str) -> str:
    """Run gcloud and return its output, or "" when it fails (the caller tries something else)."""
    try:
        return gcloud(*args)
    except (GcloudError, FileNotFoundError):
        return ""
