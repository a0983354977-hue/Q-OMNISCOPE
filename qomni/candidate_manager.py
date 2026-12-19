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

from . import identity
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
    fingerprint: str                    # semantic key: the dedup identity
    structural: str = ""                # exact representation hash (audit)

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
            # `fingerprint` is the semantic key used to merge candidates;
            # `structural` distinguishes representations that share a key.
            # Neither is an equivalence proof.
            "fingerprint": self.fingerprint[:12],
            "structural": self.structural[:12],
            "identity_scope": "dedup_heuristic_only",
        }


def fingerprint(ir: CircuitIR) -> str:
    """Semantic key of a circuit (dedup identity).

    Delegates to `identity.semantic_key`: global phase is folded away and
    parameters are quantised, so two engines that express the same operator
    differently land in one class and only the cheaper one survives.

    This is a *structural identity* for deduplication, not an equivalence
    proof. Use `identity.structural_hash` for byte-exact auditing and the
    verifier for equivalence.
    """
    return identity.semantic_key(ir)


def structural_fingerprint(ir: CircuitIR) -> str:
    """Exact representation hash, for auditing what dedup merged."""
    return identity.structural_hash(ir)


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

    Deduplication merges by *semantic* key: two engines that express the same
    operator differently are one class, and only the cheaper realisation is
    kept. The merged class still records every representation's structural
    hash, so the report can show what was folded together.
    """
    by_hash: dict[str, Candidate] = {}
    merged: dict[str, list[str]] = {}
    for label, engine, ir in proposals:
        key = fingerprint(ir)
        struct = structural_fingerprint(ir)
        scored = score(ir, objective, edges)
        cand = Candidate(label, engine, ir, scored["cost"], scored, key,
                         structural=struct)
        merged.setdefault(key, []).append(struct)
        prev = by_hash.get(key)
        if prev is None or cand.cost < prev.cost:
            by_hash[key] = cand
    # Same key order as the Rust scheduler: equal cost is decided by the
    # estimated SWAP distance over the coupling graph, never by engine order.
    return sorted(by_hash.values(),
                  key=lambda c: (c.cost, c.stats.get("routing", 0), c.stats["gates"],
                                 c.stats["t_count"], c.stats["depth"], c.label))


def best(candidates: Sequence[Candidate]) -> Candidate | None:
    return candidates[0] if candidates else None
