"""Shared runtime-environment detection.

Render automatically injects ``RENDER=true``.  Keeping this check in one place
prevents security-sensitive production behaviour from depending on a manually
configured ``ENV`` variable.
"""
from __future__ import annotations

import os


_TRUE_VALUES = {"1", "true", "yes", "on"}


def is_production_environment() -> bool:
    return (
        os.getenv("ENV", "").strip().lower() == "production"
        or os.getenv("RENDER", "").strip().lower() in _TRUE_VALUES
    )
