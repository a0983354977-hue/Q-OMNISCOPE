"""Engine 06 — Lean 4 formal proof checking via the Rust verifier.

Runs the Lean kernel on `qomni/lean/Identities.lean` — the library of
gate identities the optimization engines may apply — and reports
whether every theorem still checks. This certifies the *rewrite
axioms*; per-candidate equivalence remains QCEC's job.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .. import rust_core

LEAN_FILE = Path(__file__).resolve().parent.parent / "lean" / "Identities.lean"


def theorem_count() -> int:
    try:
        return len(re.findall(r"^theorem ", LEAN_FILE.read_text(encoding="utf-8"),
                              flags=re.M))
    except OSError:
        return 0


def check(timeout_ms: int = 120_000) -> dict[str, Any]:
    """Ask the Rust verifier to run `lean` on the identities file."""
    if not rust_core.available():
        return {"status": "skipped", "detail": "rust core unavailable"}
    if not LEAN_FILE.exists():
        return {"status": "skipped", "detail": f"missing {LEAN_FILE}"}
    request = f"op=lean\nproof={LEAN_FILE}\n"
    reply = rust_core.call(request)
    if reply.get("error"):
        return {"status": "error", "detail": reply["error"]}
    return {
        "status": "verified" if reply.get("verified") else "failed",
        "theorems": theorem_count(),
        "detail": reply.get("detail", ""),
    }
