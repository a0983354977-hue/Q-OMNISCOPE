"""Engine 04 — egglog equality saturation via the Rust core.

The Rust `qomni-eqsat` crate owns the E-graph: circuits are split at
measurement/reset walls and unsupported gates, each Clifford+T segment
is saturated with proven rewrite rules, and the cheapest extraction is
reassembled into QASM. This module is only the FFI + IR bridge.
"""

from __future__ import annotations

from typing import Any

from .. import rust_core
from ..ir import CircuitIR


def available() -> bool:
    return rust_core.available()


def saturate(ir: CircuitIR, *, iterations: int = 8) -> CircuitIR:
    """Run equality saturation on `ir`; return the extracted circuit.

    Raises ValueError when the core is unavailable or rejects the run.
    """
    if not available():
        raise RuntimeError("rust core unavailable")
    qasm = ir.to_qasm()
    request = (
        f"op=eqsat\niters={iterations}\n"
        f"@@label eqsat/egglog\n{qasm}"
    )
    reply = rust_core.call(request)
    if reply.get("error"):
        raise ValueError(f"eqsat failed: {reply['error']}")
    results = reply.get("results") or []
    if not results:
        raise ValueError("eqsat returned no results")
    first = results[0]
    if first.get("error"):
        raise ValueError(f"eqsat candidate failed: {first['error']}")
    out = CircuitIR.from_qasm(first["qasm"], name=ir.name)
    out.meta["eqsat"] = {
        "iterations": iterations,
        "segments": first.get("segments"),
        "saturated": first.get("saturated"),
        "skipped": first.get("skipped"),
    }
    return out
