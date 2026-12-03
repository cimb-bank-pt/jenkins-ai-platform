"""Add the IAST Seeker agent to an app's pyproject.toml (bank feature, same rules).

    python iast_pyproject.py <index URL>      # run in the app folder

- index `iast-repo` at <index URL>, and `seeker-agent` comes from it
- dependency `seeker-agent` for Linux x86_64, Python 3.11 / 3.12
- uv environments limited to what `requires-python` allows
- old uv fields that break the TOML parse are removed
"""

import re
import sys
from pathlib import Path

import tomlkit

SEEKER = (
    "seeker-agent; (python_version == '3.11' or python_version == '3.12') "
    "and sys_platform == 'linux' and platform_machine == 'x86_64'"
)
LINUX_311 = "sys_platform == 'linux' and platform_machine == 'x86_64' and python_version == '3.11'"
LINUX_312 = "sys_platform == 'linux' and platform_machine == 'x86_64' and python_version == '3.12'"


def uv_environments(requires_python: str) -> list[str] | None:
    """The Linux environments to lock for, from requires-python (None = leave as is)."""
    has_311, has_312 = "3.11" in requires_python, "3.12" in requires_python
    open_ended = any(op in requires_python for op in (">=", ">"))
    if has_311 and ((not has_312 and not open_ended) or "<3.12" in requires_python):
        return [LINUX_311]
    if has_312 and not has_311:
        return [LINUX_312]
    if has_311:
        return [LINUX_311, LINUX_312]
    return None


def add_seeker(doc: tomlkit.TOMLDocument, index_url: str) -> None:
    uv = doc.setdefault("tool", tomlkit.table()).setdefault("uv", tomlkit.table())

    indexes = uv.setdefault("index", tomlkit.aot())
    for index in indexes:
        if index.get("name") == "iast-repo":
            index["url"] = index_url
            break
    else:
        indexes.append({"name": "iast-repo", "url": index_url})

    uv.setdefault("sources", tomlkit.table())["seeker-agent"] = {"index": "iast-repo"}

    project = doc.setdefault("project", tomlkit.table())
    deps = [d for d in project.get("dependencies", []) if _name(d) != "seeker-agent"]
    dependencies = tomlkit.array()
    dependencies.extend([*deps, SEEKER])
    project["dependencies"] = dependencies.multiline(True)

    environments = uv_environments(project.get("requires-python", ""))
    if environments:
        uv["environments"] = environments

    for obsolete in ("constraint", "override", "required-environments"):
        uv.pop(obsolete, None)


def _name(dependency: str) -> str:
    """The package name of a dependency line, e.g. 'seeker-agent>=1; ...' -> 'seeker-agent'.

    The bank's version split only on ';' and '[', so 'seeker-agent>=1' stayed and a second
    seeker-agent line was added.
    """
    return re.split(r"[\s;\[<>=!~@]", dependency.strip(), maxsplit=1)[0]


if __name__ == "__main__":
    path = Path("pyproject.toml")
    document = tomlkit.parse(path.read_text())
    add_seeker(document, sys.argv[1])
    path.write_text(tomlkit.dumps(document))
