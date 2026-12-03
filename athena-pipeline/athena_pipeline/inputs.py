"""Checks for the values that a pipeline passes to a command."""

import re

from athena_pipeline.settings import CONTROL_TOWER_ENVIRONMENT


class BadInput(ValueError):
    """A command got a value it cannot use. The pipeline must fix its call."""


def full_commit_id(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise BadInput("the commit must be the full 40-character Git commit ID")
    return value


def image_digest(value: str) -> str:
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise BadInput(f"invalid digest '{value}' (want sha256:<64 hex>)")
    return value


def environment(value: str) -> str:
    """Return the Control Tower environment for an Athena environment (dev, uat, prod)."""
    if value not in CONTROL_TOWER_ENVIRONMENT:
        raise BadInput(f"the environment must be dev, uat or prod (got '{value}')")
    return CONTROL_TOWER_ENVIRONMENT[value]
