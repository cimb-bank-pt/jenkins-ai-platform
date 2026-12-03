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


class Blocked(Exception):
    """Control Tower said no. The pipeline must stop (enforce mode)."""


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    message: str = ""


def _checks(body: dict[str, Any]) -> list[Check]:
    return [
        Check(c["name"], bool(c.get("passed")), c.get("message") or "")
        for c in body.get("checks") or []
    ]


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
            checks=_checks(body),
            raw=body,
        )


@dataclass(frozen=True)
class GateDecision:
    """Control Tower's answer to "may this image be deployed, with this identity and roles?"."""

    allowed: bool
    request_id: str  # also the release id; the revision name carries its first 8 hex
    reason: str
    checks: list[Check]
    deploy_token: str | None  # single use: the deploy report must carry it
    token_expires_at: str | None
    otel_attributes: str  # "k=v,k=v" for OTEL_RESOURCE_ATTRIBUTES (release, agent, tier, ...)

    @classmethod
    def from_response(cls, body: dict[str, Any]) -> "GateDecision":
        otel = body.get("otel_resource_attributes") or {}
        return cls(
            allowed=body.get("decision") == "allowed",
            request_id=body.get("request_id", ""),
            reason=body.get("reason") or "see checks",
            checks=_checks(body),
            deploy_token=body.get("deploy_token"),
            token_expires_at=body.get("token_expires_at"),
            otel_attributes=",".join(f"{key}={value}" for key, value in otel.items()),
        )


class ControlTowerClient:
    def __init__(self, settings: Settings, http: httpx.Client | None = None) -> None:
        if not settings.ct_api_url and not settings.dry_run:
            raise ControlTowerError("CT_API_URL is required")
        self._settings = settings
        self.http = http or httpx.Client(timeout=60)

    # ----- build pipeline ----------------------------------------------------

    def check_commit(
        self, *, source_repo: str, environment: str, commit_id: str, git_ref: str | None
    ) -> CommitDecision | None:
        """Ask before a build. Returns None in a dry run."""
        answer = self._call(
            "POST",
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
        return self._call(
            "POST",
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

    # ----- deploy pipeline ---------------------------------------------------

    def ask_gate(self, body: dict[str, Any], idempotency_key: str) -> GateDecision | None:
        """Ask before a deploy. The same key gets the same answer: a re-run does not ask twice."""
        answer = self._call(
            "POST", "/gate-requests", "gate request", body, {"Idempotency-Key": idempotency_key}
        )
        return None if answer is None else GateDecision.from_response(answer)

    def report_deploy(
        self, *, deploy_token: str, result: str, deploy_url: str | None, runtime: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Report the deploy (succeeded | failed). Control Tower then starts the eval."""
        return self._call(
            "POST",
            "/deployments",
            "deploy report",
            {
                "deploy_token": deploy_token,
                "result": result,
                "deploy_url": deploy_url,
                "runtime": runtime,
            },
        )

    def release(self, release_id: str) -> dict[str, Any] | None:
        """The release state and what comes next (switch, done, stop, kick_eval, wait)."""
        return self._call("GET", f"/releases/{release_id}", "release status")

    def kick_eval(self, release_id: str) -> dict[str, Any] | None:
        return self._call("POST", f"/releases/{release_id}/eval:kick", "eval kick")

    def report_traffic(
        self, release_id: str, *, switch_token: str, result: str, observed: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Report the production traffic switch, with what Cloud Run shows now."""
        return self._call(
            "POST",
            f"/releases/{release_id}/traffic",
            "traffic report",
            {
                "switch_token": switch_token,
                "result": result,
                "observed": observed,
            },
        )

    # ----- IaC pipeline ------------------------------------------------------

    def report_environment(self, body: dict[str, Any]) -> dict[str, Any] | None:
        """Send the Terraform values of one environment (a proposal on the ticket)."""
        return self._call("POST", "/environment-records", "environment record", body)

    # ----- transport ---------------------------------------------------------

    def _call(
        self,
        method: str,
        path: str,
        what: str,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        base = self._settings.ct_api_url.rstrip("/") or "<CT_API_URL>"
        url = f"{base}{MACHINE_API}{path}"
        if self._settings.dry_run:
            print(
                f"   + {method} {url} {' '.join(f'{k}: {v}' for k, v in (headers or {}).items())}"
            )
            if body is not None:
                print(textwrap.indent(json.dumps(body, indent=2), "     "))
            return None
        try:
            response = self.http.request(
                method, url, json=body, headers={**self._auth_headers(), **(headers or {})}
            )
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
