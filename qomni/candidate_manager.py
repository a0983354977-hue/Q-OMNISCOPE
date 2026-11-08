"""Candidate pool, structural dedup and multi-objective cost model (v0.2).

Engines propose circuits; this module decides which one is actually better.
A candidate is scored on four real, measurable properties:

    cost = w1 * gates + w2 * t_count + w3 * depth + w4 * swaps

`swaps` counts explicit SWAP gates plus two-qubit gates that are not backed
by a physical edge of the target coupling map (each one costs about a SWAP
to route). Two circuits with the same structure hash are the same circuit:
only the cheaper one is kept.

Weight presets are deliberate, not cosmetic: `gate` optimises raw gate
count, `tcount` pushes Clifford+T cost (Toffoli = 7 T), `depth` minimises
wall-clock layers, `balanced` is the default compromise.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from .ir import CircuitIR, ir_stats

# (gates, t_count, depth, swaps)
WEIGHTS: dict[str, tuple[float, float, float, float]] = {
    "balanced": (1.0, 1.0, 0.25, 1.0),
    "gate": (1.0, 0.05, 0.02, 0.3),
    "tcount": (0.05, 1.0, 0.02, 0.3),
    "depth": (0.05, 0.1, 1.0, 0.5),
}

OBJECTIVES = tuple(WEIGHTS)


@dataclass
class Candidate:
    label: str
    engine: str
    ir: CircuitIR
    cost: float
    stats: dict[str, Any]
    fingerprint: str

    def brief(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "engine": self.engine,
            "cost": round(self.cost, 4),
            "gates": self.stats["gates"],
            "t_count": self.stats["t_count"],
            "depth": self.stats["depth"],
            "two_qubit": self.stats["two_qubit"],
            "swaps": self.stats["swaps"],
            "nonlocal": self.stats.get("nonlocal", 0),
            "routing": self.stats.get("routing", 0),
            "fingerprint": self.fingerprint[:12],
        }


def fingerprint(ir: CircuitIR) -> str:
    """Structural hash over the canonical gate sequence.

    Parameters are quantised to 1e-9 so that the same circuit produced by
    two engines (which round phases differently in the last bits) hashes
    identically; anything above that tolerance is a different circuit.
    """
    h = hashlib.sha1()
    h.update(f"{ir.num_qubits}/{ir.num_clbits}".encode())
    for g in ir.gates:
        params = ",".join(f"{k}={g.params[k]:.9g}" for k in sorted(g.params))
        h.update(f"|{g.name}{tuple(g.controls)}{tuple(g.qubits)}"
                 f"{tuple(g.clbits)}({params})".encode())
    return h.hexdigest()


def score(ir: CircuitIR, objective: str = "balanced",
          edges: Iterable[tuple[int, int]] | None = None) -> dict[str, Any]:
    """Score a circuit under one objective. Lower cost is better."""
    if objective not in WEIGHTS:
        raise ValueError(f"unknown objective '{objective}'; "
                         f"expected one of {', '.join(OBJECTIVES)}")
    edge_list = list(edges) if edges else []
    stats = ir_stats(ir, edge_list if edge_list else None)
    stats.setdefault("nonlocal", 0)
    stats.setdefault("routing", 0)
    stats["swaps"] = stats["swaps"] + stats["nonlocal"]
    w = WEIGHTS[objective]
    total = (w[0] * stats["gates"]
             + w[1] * stats["t_count"]
             + w[2] * stats["depth"]
             + w[3] * stats["swaps"])
    return {
        "objective": objective,
        "cost": round(total, 6),
        "weights": dict(zip(("gates", "t_count", "depth", "swaps"), w)),
        **stats,
    }


def collect(proposals: Sequence[tuple[str, str, CircuitIR]], objective: str,
            edges: Iterable[tuple[int, int]] | None = None) -> list[Candidate]:
    """Score, dedup and rank engine proposals. Best first.

    `proposals` is a sequence of (label, engine, circuit).
    """
    by_hash: dict[str, Candidate] = {}
    for label, engine, ir in proposals:
        fp = fingerprint(ir)
        scored = score(ir, objective, edges)
        cand = Candidate(label, engine, ir, scored["cost"], scored, fp)
        prev = by_hash.get(fp)
        if prev is None or cand.cost < prev.cost:
            by_hash[fp] = cand
    # Same key order as the Rust scheduler: equal cost is decided by the
    # estimated SWAP distance over the coupling graph, never by engine order.
    return sorted(by_hash.values(),
                  key=lambda c: (c.cost, c.stats.get("routing", 0), c.stats["gates"],
                                 c.stats["t_count"], c.stats["depth"], c.label))


def best(candidates: Sequence[Candidate]) -> Candidate | None:
    return candidates[0] if candidates else None
