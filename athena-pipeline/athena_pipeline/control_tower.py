"""Client for the Control Tower machine API.

The pipelines ask Control Tower before every important step and report after it.
This client only asks and reports: it never builds, pushes or deploys anything.
"""

import json
import textwrap
from dataclasses import dataclass
from typing import Any

import httpx

from athena_pipeline.google_identity import id_token_for
from athena_pipeline.settings import Settings

MACHINE_API = "/api/machine/v1"


class ControlTowerError(Exception):
    """Control Tower could not be reached, or it refused the request."""


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    message: str = ""


@dataclass(frozen=True)
class CommitDecision:
    """Control Tower's answer to "may this commit be built (staging) or promoted (production)?"."""

    allowed: bool
    mode: str | None  # "build" (staging) or "reuse" (production)
    check_id: str | None  # the build report must name an allowed check
    image_digest: str | None  # production only: the image that passed staging
    reason: str
    checks: list[Check]
    raw: dict[str, Any]

    @classmethod
    def from_response(cls, body: dict[str, Any]) -> "CommitDecision":
        return cls(
            allowed=body.get("decision") == "allowed",
            mode=body.get("mode"),
            check_id=body.get("check_id"),
            image_digest=body.get("image_digest"),
            reason=body.get("reason") or "see checks",
            checks=[
                Check(c["name"], bool(c.get("passed")), c.get("message") or "")
                for c in body.get("checks") or []
            ],
            raw=body,
        )


class ControlTowerClient:
    def __init__(self, settings: Settings, http: httpx.Client | None = None) -> None:
        if not settings.ct_api_url and not settings.dry_run:
            raise ControlTowerError("CT_API_URL is required")
        self._settings = settings
        self._http = http or httpx.Client(timeout=60)

    def check_commit(
        self, *, source_repo: str, environment: str, commit_id: str, git_ref: str | None
    ) -> CommitDecision | None:
        """Ask before a build. Returns None in a dry run."""
        answer = self._post(
            "/commit-checks",
            "commit check",
            {
                "source_repo": source_repo,
                "environment": environment,
                "commit_id": commit_id,
                "git_ref": git_ref,
                "pipeline_run_id": self._settings.pipeline_run_id,
            },
        )
        return None if answer is None else CommitDecision.from_response(answer)

    def report_build(
        self,
        *,
        image_digest: str,
        repo: str,
        commit_id: str,
        image_tag: str | None,
        commit_check_id: str | None,
        eval_cases_uri: str | None,
        eval_cases_sha256: str | None,
    ) -> dict[str, Any] | None:
        """Report what the build made. Control Tower refuses it without an allowed commit check."""
        return self._post(
            "/builds",
            "build report",
            {
                "image_digest": image_digest,
                "repo": repo,
                "commit_id": commit_id,
                "image_tag": image_tag,
                "pipeline_run_id": self._settings.pipeline_run_id,
                "commit_check_id": commit_check_id,
                "eval_cases_uri": eval_cases_uri,
                "eval_cases_sha256": eval_cases_sha256,
            },
        )

    def _post(self, path: str, what: str, body: dict[str, Any]) -> dict[str, Any] | None:
        base = self._settings.ct_api_url.rstrip("/") or "<CT_API_URL>"
        url = f"{base}{MACHINE_API}{path}"
        if self._settings.dry_run:
            print(f"   + POST {url}")
            print(textwrap.indent(json.dumps(body, indent=2), "     "))
            return None
        try:
            response = self._http.post(url, json=body, headers=self._auth_headers())
        except httpx.HTTPError as error:
            raise ControlTowerError(f"{what}: Control Tower is not reachable ({error})") from error
        if response.status_code not in (200, 201):
            raise ControlTowerError(
                f"{what} refused (HTTP {response.status_code}): {response.text}"
            )
        return response.json()

    def _auth_headers(self) -> dict[str, str]:
        if self._settings.dev_machine:
            return {"X-CT-Dev-Machine": self._settings.dev_machine}
        token = id_token_for(self._settings.ct_api_url, self._settings.impersonate_sa)
        if not token:
            raise ControlTowerError(
                f"could not get a Google ID token for {self._settings.ct_api_url}"
            )
        return {"Authorization": f"Bearer {token}"}
