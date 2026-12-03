"""The few GitHub calls the pipelines make: read one file, and commit one file to a branch.

The token comes from GITHUB_TOKEN (the Jenkins credential github-token). It is never printed.
"""

import base64
import os
import re
from dataclasses import dataclass

import httpx

API = "https://api.github.com"


class GitHubError(Exception):
    """GitHub refused a call, or the repository URL is not a GitHub URL."""


@dataclass(frozen=True)
class RepoFile:
    text: str
    sha: str  # the blob sha; GitHub needs it to replace the file


def repo_from_url(url: str) -> str:
    """owner/name from https://github.com/owner/name(.git)."""
    match = re.fullmatch(r"https://github\.com/([^/]+/[^/]+?)(\.git)?/?", url.strip())
    if not match:
        raise GitHubError(f"not a GitHub repository URL: {url}")
    return match.group(1)


class GitHubClient:
    def __init__(self, token: str | None = None, http: httpx.Client | None = None) -> None:
        self._token = token if token is not None else os.environ.get("GITHUB_TOKEN", "")
        self._http = http or httpx.Client(timeout=60)

    def read_file(self, repo: str, path: str, branch: str) -> RepoFile:
        answer = self._call("GET", f"/repos/{repo}/contents/{path}", params={"ref": branch})
        return RepoFile(base64.b64decode(answer["content"]).decode(), answer["sha"])

    def commit_file(
        self, repo: str, path: str, branch: str, text: str, sha: str, message: str
    ) -> str:
        """Replace one file with a new commit on `branch`. Returns the commit id."""
        answer = self._call(
            "PUT",
            f"/repos/{repo}/contents/{path}",
            json={
                "message": message,
                "content": base64.b64encode(text.encode()).decode(),
                "sha": sha,
                "branch": branch,
            },
        )
        return answer["commit"]["sha"]

    def _call(self, method: str, path: str, **kwargs) -> dict:
        if not self._token:
            raise GitHubError("GITHUB_TOKEN is not set")
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
        }
        try:
            response = self._http.request(method, f"{API}{path}", headers=headers, **kwargs)
        except httpx.HTTPError as error:
            raise GitHubError(f"GitHub is not reachable ({error})") from error
        if response.status_code not in (200, 201):
            raise GitHubError(
                f"GitHub {method} {path} refused (HTTP {response.status_code}): "
                f"{response.text[:300]}"
            )
        return response.json()
