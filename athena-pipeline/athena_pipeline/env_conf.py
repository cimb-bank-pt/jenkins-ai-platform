"""Settings of one environment, from the config repository's env.conf.

env.conf lines look like  PROJECT_ID="${PROJECT_ID:-devx-cimb-ct-poc}"  (a value already set in
the environment wins) or  REGION="asia-southeast2". Comments and blank lines are skipped.
"""

import os
import re
from collections.abc import Mapping
from pathlib import Path

_WITH_DEFAULT = re.compile(r'^([A-Z_][A-Z0-9_]*)="?\$\{\1:-([^}]*)\}"?$')
_PLAIN = re.compile(r'^([A-Z_][A-Z0-9_]*)="?([^"]*)"?$')


def read_env_conf(path: Path, environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _WITH_DEFAULT.match(line) or _PLAIN.match(line)
        if match:
            name, default = match.groups()
            values[name] = environ.get(name, default)
    return values
