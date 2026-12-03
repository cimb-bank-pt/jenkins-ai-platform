import json
from collections.abc import Callable

import httpx
import pytest

CT_URL = "https://ct.example"
COMMIT = "a" * 40
DIGEST = "sha256:" + "b" * 64


class FakeControlTower:
    """Answers Control Tower calls from a script and records every request."""

    def __init__(self, answers: dict[str, httpx.Response]) -> None:
        self.answers = answers
        self.requests: list[httpx.Request] = []
        self.client = httpx.Client(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.answers.get(request.url.path, httpx.Response(404, json={"code": "not_found"}))

    def body(self, index: int = -1) -> dict:
        return json.loads(self.requests[index].content)


@pytest.fixture
def pipeline_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Callable[..., None]:
    """Set the environment of a pipeline step. A dev machine header avoids any token lookup."""

    def apply(**extra: str) -> None:
        monkeypatch.setenv("CT_API_URL", CT_URL)
        monkeypatch.setenv("CT_STATE_DIR", str(tmp_path / ".ct"))
        monkeypatch.setenv("CT_DEV_MACHINE", "ct-build@test")
        for key in ("CT_GATE_MODE", "DRY_RUN", "PIPELINE_RUN_ID", "CT_IMPERSONATE_SA"):
            monkeypatch.delenv(key, raising=False)
        for key, value in extra.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)

    apply()
    return apply
