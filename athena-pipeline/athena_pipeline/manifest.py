"""A Cloud Run service manifest (<config repo>/<app>/service.yaml) and the facts the gate needs."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_DIGEST = re.compile(r"@(sha256:[0-9a-f]{64})$")


@dataclass(frozen=True)
class ServiceManifest:
    path: Path
    data: dict[str, Any]

    @classmethod
    def load(cls, path: Path) -> "ServiceManifest":
        return cls(path, yaml.safe_load(path.read_text()) or {})

    @property
    def name(self) -> str:
        return self.data.get("metadata", {}).get("name", "")

    @property
    def _template_spec(self) -> dict[str, Any]:
        return self.data.get("spec", {}).get("template", {}).get("spec", {})

    @property
    def service_account(self) -> str:
        return self._template_spec.get("serviceAccountName", "")

    @property
    def image(self) -> str:
        containers = self._template_spec.get("containers") or [{}]
        return containers[0].get("image", "")

    @property
    def image_digest(self) -> str | None:
        """sha256:... when the image is pinned by digest, else None (for example ':unbuilt')."""
        match = _DIGEST.search(self.image)
        return match.group(1) if match else None

    @property
    def key_secret(self) -> str:
        """The Secret Manager secret that holds the agent's LiteLLM key ('' when there is none)."""
        containers = self._template_spec.get("containers") or [{}]
        for item in containers[0].get("env") or []:
            if item.get("name") == "LITELLM_API_KEY":
                return item.get("valueFrom", {}).get("secretKeyRef", {}).get("name", "")
        return ""
