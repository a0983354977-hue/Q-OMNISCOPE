"""Phase 8: evidence artifacts, SHA-256 checksums and reproducibility metadata."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def append_log(path: Path, message: str) -> None:
    timestamp = _dt.datetime.now(_dt.timezone.utc).isoformat()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"[{timestamp}] {message}\n")


def _module_version(name: str) -> str:
    try:
        module = __import__(name)
        return str(getattr(module, "__version__", "installed(unknown version)"))
    except Exception:  # noqa: BLE001
        return "unavailable"


def _command_version(command: list[str]) -> str:
    executable = shutil.which(command[0])
    if executable is None:
        return "unavailable"
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
        output = (proc.stdout or proc.stderr or "").strip().splitlines()
        return output[0] if output else "unavailable"
    except Exception:  # noqa: BLE001
        return "unavailable"


def dependency_versions() -> dict[str, Any]:
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "os": os.name,
        "stim": _module_version("stim"),
        "pymatching": _module_version("pymatching"),
        "sinter": _module_version("sinter"),
        "numpy": _module_version("numpy"),
        "rustc": _command_version(["rustc", "--version"]),
        "cargo": _command_version(["cargo", "--version"]),
    }


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_checksums(directory: Path, artifact_names: list[str]) -> dict[str, Any]:
    files: dict[str, str] = {}
    for name in artifact_names:
        path = directory / name
        if path.exists() and path.name != "checksums.json":
            files[name] = sha256_file(path)
    payload = {"algorithm": "sha256", "files": files}
    write_json(directory / "checksums.json", payload)
    return payload


def verify_checksums(directory: str | Path) -> dict[str, Any]:
    """Verify all files covered by checksums.json. Never repairs silent damage."""
    directory = Path(directory)
    path = directory / "checksums.json"
    issues: list[dict[str, str]] = []
    if not path.exists():
        return {"valid": False, "issues": [{"code": "artifact_missing", "file": "checksums.json"}]}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        files = payload["files"]
        if not isinstance(files, dict):
            raise ValueError("files is not an object")
    except Exception as exc:  # noqa: BLE001
        return {"valid": False, "issues": [{"code": "record_corrupted", "file": "checksums.json",
                                            "message": f"{type(exc).__name__}: {exc}"}]}
    for name, expected in files.items():
        target = directory / name
        if not target.exists():
            issues.append({"code": "artifact_missing", "file": name})
            continue
        actual = sha256_file(target)
        if actual != expected:
            issues.append({"code": "checksum_mismatch", "file": name,
                           "expected": expected, "actual": actual})
    return {"valid": not issues, "issues": issues}
