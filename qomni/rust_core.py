"""ctypes bridge to the Rust core (`qomni_core.dll` / `.so` / `.dylib`).

The core does its own OpenQASM 2.0 parsing, so nothing here hands it a
pre-computed number: Python sends real QASM text and gets back the JSON the
core measured. When the library is missing the callers fall back to the pure
Python path, and the report says which core produced the ranking.

Protocol (see `qomni-core/qomni-bridge/src/lib.rs`):

    op=rank
    objective=balanced
    edges=0-1,1-2
    threads=0
    qubits=5
    @@label candidate-a
    OPENQASM 2.0;
    ...
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

ENV_VAR = "QOMNI_CORE_LIB"

_LIB_NAMES = {
    "win32": ("qomni_core.dll",),
    "darwin": ("libqomni_core.dylib", "qomni_core.dylib"),
}
_DEFAULT_LIB_NAMES = ("libqomni_core.so", "qomni_core.so")

_ROOT = Path(__file__).resolve().parent.parent
_RELEASE = Path("qomni-core") / "target" / "release"


class CoreUnavailable(RuntimeError):
    """The Rust core library could not be loaded."""


class _Buf(ctypes.Structure):
    _fields_ = [
        ("ptr", ctypes.POINTER(ctypes.c_ubyte)),
        ("len", ctypes.c_size_t),
        ("cap", ctypes.c_size_t),
    ]


def library_names() -> tuple[str, ...]:
    return _LIB_NAMES.get(sys.platform, _DEFAULT_LIB_NAMES)


def candidate_paths() -> list[Path]:
    """Every place the library may live, most specific first."""
    paths: list[Path] = []
    override = os.environ.get(ENV_VAR)
    if override:
        paths.append(Path(override))
    roots = [_ROOT, Path(sys.executable).resolve().parent]
    for root in roots:
        for name in library_names():
            paths.append(root / name)
            paths.append(root / _RELEASE / name)
            paths.append(root / "qomni-core" / "target" / "debug" / name)
    seen: set[Path] = set()
    unique: list[Path] = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            unique.append(p)
    return unique


def library_path() -> Path | None:
    for path in candidate_paths():
        if path.is_file():
            return path
    return None


_lib: Any = None
_load_error: str | None = None


def _load() -> Any:
    """Load (once) and return the core library, or raise CoreUnavailable."""
    global _lib, _load_error
    if _lib is not None:
        return _lib
    if _load_error is not None:
        raise CoreUnavailable(_load_error)

    path = library_path()
    if path is None:
        _load_error = (
            "rust core not built: expected "
            + ", ".join(str(p) for p in candidate_paths()[:3])
            + f" (build with `cargo build --release` in qomni-core, or set {ENV_VAR})"
        )
        raise CoreUnavailable(_load_error)

    try:
        lib = ctypes.CDLL(str(path))
        lib.qomni_abi_version.restype = ctypes.c_uint32
        lib.qomni_abi_version.argtypes = []
        lib.qomni_call.restype = ctypes.POINTER(_Buf)
        lib.qomni_call.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.qomni_free.restype = None
        lib.qomni_free.argtypes = [ctypes.POINTER(_Buf)]
        abi = lib.qomni_abi_version()
    except (OSError, AttributeError) as exc:  # pragma: no cover - platform
        _load_error = f"cannot load {path}: {type(exc).__name__}: {exc}"
        raise CoreUnavailable(_load_error) from exc

    if abi != 1:
        _load_error = f"{path}: unsupported ABI version {abi} (expected 1)"
        raise CoreUnavailable(_load_error)

    _lib = lib
    return lib


def available() -> bool:
    try:
        _load()
    except CoreUnavailable:
        return False
    return True


def unavailable_reason() -> str | None:
    try:
        _load()
    except CoreUnavailable as exc:
        return str(exc)
    return None


def call(request: str) -> dict[str, Any]:
    """Send one protocol request, return the parsed JSON reply."""
    lib = _load()
    data = request.encode("utf-8")
    buf = lib.qomni_call(data, len(data))
    if not buf:
        raise CoreUnavailable("core returned a null buffer")
    try:
        raw = ctypes.string_at(buf.contents.ptr, buf.contents.len)
    finally:
        lib.qomni_free(buf)
    reply = json.loads(raw.decode("utf-8"))
    if not isinstance(reply, dict):
        raise CoreUnavailable(f"core returned {type(reply).__name__}, expected an object")
    return reply


def info() -> dict[str, Any]:
    """Version, protocol and worker count reported by the core."""
    reply = call("op=version\n")
    reply["library"] = str(library_path())
    return reply


def _edges_text(edges: Iterable[tuple[int, int]] | None) -> str:
    if not edges:
        return ""
    return ",".join(f"{int(a)}-{int(b)}" for a, b in edges)


def _header(op: str, objective: str, edges, qubits, threads) -> list[str]:
    lines = [f"op={op}", f"objective={objective}"]
    edge_text = _edges_text(edges)
    if edge_text:
        lines.append(f"edges={edge_text}")
    if threads:
        lines.append(f"threads={int(threads)}")
    if qubits:
        lines.append(f"qubits={int(qubits)}")
    return lines


def _label_safe(label: str) -> str:
    return " ".join(str(label).split())


def features(
    qasm: str,
    *,
    objective: str = "balanced",
    edges: Sequence[tuple[int, int]] | None = None,
    qubits: int | None = None,
    label: str = "input",
) -> dict[str, Any]:
    """Parse and score one circuit in the Rust core."""
    body = qasm if qasm.endswith("\n") else qasm + "\n"
    request = "\n".join(_header("features", objective, edges, qubits, 0)) + "\n"
    request += f"@@label {_label_safe(label)}\n{body}"
    reply = call(request)
    if reply.get("error"):
        raise ValueError(f"core rejected {label}: {reply['error']}")
    return reply


def rank(
    candidates: Sequence[tuple[str, str]],
    *,
    objective: str = "balanced",
    edges: Sequence[tuple[int, int]] | None = None,
    qubits: int | None = None,
    threads: int = 0,
) -> dict[str, Any]:
    """Rank (label, qasm) pairs in the core. Best first; errors come last."""
    if not candidates:
        raise ValueError("rank needs at least one candidate")
    request = "\n".join(_header("rank", objective, edges, qubits, threads)) + "\n"
    for label, qasm in candidates:
        body = qasm if qasm.endswith("\n") else qasm + "\n"
        request += f"@@label {_label_safe(label)}\n{body}"
    return call(request)


if __name__ == "__main__":  # pragma: no cover - manual probe
    try:
        print(json.dumps(info(), indent=2))
    except CoreUnavailable as exc:
        print(f"core unavailable: {exc}")
        raise SystemExit(1) from exc
