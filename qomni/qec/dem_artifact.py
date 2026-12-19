"""DEM artifact persistence and hashing (Phase 3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._deps import DependencyUnavailable, require
from .experiment import sha256_text


def dem_text(dem: Any) -> str:
    return str(dem)


def dem_hash(text: str) -> str:
    return sha256_text(text)


def write_dem(path: Path, dem: Any) -> str:
    text = dem_text(dem)
    path.write_text(text, encoding="utf-8")
    return dem_hash(text)


def load_dem(path: str | Path) -> Any:
    try:
        stim = require("stim")
    except DependencyUnavailable as exc:
        raise RuntimeError(str(exc)) from exc
    text = Path(path).read_text(encoding="utf-8")
    return stim.DetectorErrorModel(text)
