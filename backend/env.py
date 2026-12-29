from __future__ import annotations

import os


def env_get(suffix: str, default: str = "") -> str:
    primary = f"RUNBUG_{suffix}"
    if primary in os.environ:
        return os.environ[primary]
    legacy = f"ADAPTRUN_{suffix}"
    if legacy in os.environ:
        return os.environ[legacy]
    return default
