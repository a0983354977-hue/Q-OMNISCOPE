"""Engine 07 — GUDHI topology-guided feature extraction.

Builds the circuit's qubit-interaction flag complex with a time
filtration and computes persistent homology invariants. The features
are real topological measurements of the circuit's structure — used in
the report today, and designed as scheduler guidance signals.

Filtration model: each qubit is a vertex at filtration 0; a simplex
(edge/triangle/...) gets the earliest normalized time index at which a
single gate touched all of its vertices. Persistence then measures how
topologically "entangled" the circuit's interaction pattern is over
its execution.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from ..ir import CircuitIR

try:
    import gudhi
    _HAS_GUDHI = True
except Exception:  # noqa: BLE001
    _HAS_GUDHI = False
    gudhi = None


def available() -> bool:
    return _HAS_GUDHI


def _interaction_times(ir: CircuitIR) -> dict[frozenset[int], float]:
    """Earliest normalized time each vertex set is jointly touched."""
    n = max(1, len([g for g in ir.gates if g.name != "measure"]))
    times: dict[frozenset[int], float] = {}
    for idx, g in enumerate(ir.gates):
        if g.name in ("measure", "reset", "barrier"):
            continue
        wires = frozenset(g.controls + g.qubits)
        if len(wires) < 2:
            continue
        t = idx / n
        # A gate touching k wires jointly activates every subset of
        # size >= 2 (flag complex property).
        wl = sorted(wires)
        from itertools import combinations
        for r in range(2, len(wl) + 1):
            for combo in combinations(wl, r):
                key = frozenset(combo)
                if key not in times or t < times[key]:
                    times[key] = t
    return times


def features(ir: CircuitIR, *, max_dim: int = 2) -> dict[str, Any]:
    """Persistent-homology invariants of the interaction complex."""
    if not _HAS_GUDHI:
        return {"status": "skipped", "detail": "gudhi not installed"}

    times = _interaction_times(ir)
    n_qubits = ir.num_qubits
    vertices = set()
    for s in times:
        vertices.update(s)
    if not vertices:
        return {"status": "ok", "vertices": 0, "edges": 0,
                "h0_finite": 0, "h1_finite": 0,
                "total_persistence": 0.0, "max_lifetime": 0.0}

    st = gudhi.SimplexTree()
    for v in vertices:
        st.insert([v], filtration=0.0)
    dim_counts: dict[int, int] = {}
    for simplex, filt in times.items():
        if len(simplex) <= max_dim + 1:
            st.insert(sorted(simplex), filtration=filt)
            dim_counts[len(simplex) - 1] = dim_counts.get(len(simplex) - 1, 0) + 1

    diag = st.persistence(homology_coeff_field=2, min_persistence=0.0)
    h0 = h1 = 0
    total = 0.0
    max_life = 0.0
    for dim, (birth, death) in diag:
        if death == float("inf"):
            continue
        life = death - birth
        total += life
        max_life = max(max_life, life)
        if dim == 0:
            h0 += 1
        elif dim == 1:
            h1 += 1

    return {
        "status": "ok",
        "vertices": len(vertices),
        "edges": dim_counts.get(1, 0),
        "h0_finite": h0,
        "h1_finite": h1,
        "total_persistence": round(total, 6),
        "max_lifetime": round(max_life, 6),
    }


def compare(before: CircuitIR, after: CircuitIR) -> dict[str, Any]:
    """Topology drift between input and optimized circuit."""
    fb = features(before)
    fa = features(after)
    if fb.get("status") != "ok" or fa.get("status") != "ok":
        return {"status": "skipped"}
    return {
        "status": "ok",
        "input": fb,
        "output": fa,
        "delta_h1": fa["h1_finite"] - fb["h1_finite"],
        "delta_persistence": round(
            fa["total_persistence"] - fb["total_persistence"], 6),
    }
