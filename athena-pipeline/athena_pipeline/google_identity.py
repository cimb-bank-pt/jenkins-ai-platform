"""A Google ID token, so that a pipeline calls Control Tower as its own service account.

Control Tower checks the token and allows each endpoint only for named accounts
(for example only ct-build may ask for a commit check).
"""

import httpx

from athena_pipeline.gcloud import gcloud_or_empty

METADATA = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default"
IAM_CREDENTIALS = "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts"


def id_token_for(audience: str, impersonate_sa: str = "") -> str:
    """Return an ID token for `audience`, or "" when no source works.

    Sources, in order:
    1. impersonate_sa is set (a person runs a command locally): gcloud gets the
       token as that account.
    2. The metadata server (Cloud Run, Compute Engine, Jenkins agents on GCE or GKE).
    3. IAM Credentials for the runtime account. Cloud Build with a user-specified
       service account has no metadata identity endpoint, so it needs this way.
    4. The gcloud login of the person on this machine.
    """
    if impersonate_sa:
        return _valid(
            gcloud_or_empty(
                "auth",
                "print-identity-token",
                f"--impersonate-service-account={impersonate_sa}",
                f"--audiences={audience}",
                "--include-email",
            )
        )
    return (
        _from_metadata_server(audience)
        or _from_iam_credentials(audience)
        or _valid(gcloud_or_empty("auth", "print-identity-token", f"--audiences={audience}"))
    )


def _from_metadata_server(audience: str) -> str:
    try:
        response = httpx.get(
            f"{METADATA}/identity",
            params={"audience": audience, "format": "full"},
            headers={"Metadata-Flavor": "Google"},
            timeout=3,
        )
    except httpx.HTTPError:
        return ""
    return _valid(response.text) if response.status_code == 200 else ""


def _runtime_account() -> str:
    try:
        response = httpx.get(f"{METADATA}/email", headers={"Metadata-Flavor": "Google"}, timeout=3)
        if response.status_code == 200:
            return response.text.strip()
    except httpx.HTTPError:
        pass
    return gcloud_or_empty("config", "get-value", "account")


def _from_iam_credentials(audience: str) -> str:
    account = _runtime_account()
    access_token = gcloud_or_empty("auth", "print-access-token")
    if not account or not access_token:
        return ""
    try:
        response = httpx.post(
            f"{IAM_CREDENTIALS}/{account}:generateIdToken",
            json={"audience": audience, "includeEmail": True},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
    except httpx.HTTPError:
        return ""
    if response.status_code != 200:
        return ""
    return _valid(response.json().get("token", ""))


def _valid(token: str) -> str:
    """A JWT starts with "eyJ". Anything else (an error text, an empty answer) is not a token."""
    token = token.strip()
    return token if token.startswith("eyJ") else ""
