"""Tests for iast_pyproject.py.

uv run --no-project --with tomlkit --with pytest pytest pipelines/utilities
"""

import tomlkit
from iast_pyproject import LINUX_311, LINUX_312, SEEKER, add_seeker, uv_environments

GREETER = """
[project]
name = "aix-agent-greeter"
requires-python = ">=3.11,<3.13"
dependencies = ["fastapi>=0.115.0", "seeker-agent>=1"]

[tool.uv]
constraint = ["x"]
"""


def test_environments_follow_requires_python():
    assert uv_environments("==3.11.*") == [LINUX_311]
    assert uv_environments(">=3.11,<3.12") == [LINUX_311]
    assert uv_environments("==3.12.*") == [LINUX_312]
    assert uv_environments(">=3.11,<3.13") == [LINUX_311, LINUX_312]
    assert uv_environments(">=3.13") is None


def test_seeker_is_added_once_and_the_index_url_is_updated():
    doc = tomlkit.parse(GREETER)
    add_seeker(doc, "https://first/simple/")
    add_seeker(doc, "https://second/simple/")
    uv = doc["tool"]["uv"]
    assert [i["url"] for i in uv["index"]] == ["https://second/simple/"]
    assert uv["sources"]["seeker-agent"]["index"] == "iast-repo"
    assert list(doc["project"]["dependencies"]) == ["fastapi>=0.115.0", SEEKER]
    assert uv["environments"] == [LINUX_311, LINUX_312]
    assert "constraint" not in uv
