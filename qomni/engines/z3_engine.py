"""Engine 08 — Z3 SMT constraint solver for candidate selection.

Given the ranked candidate pool, Z3 picks the cost-optimal candidate
that satisfies hard hardware constraints (T-count cap, depth cap,
two-qubit cap, routing-distance cap). This is a real Optimize solve
over the pool's measured statistics — not a heuristic re-rank.

The solver only *reorders selection priority*; QCEC still has the
final word on mathematical equivalence.
"""

from __future__ import annotations

from typing import Any, Sequence

try:
    import z3
    _HAS_Z3 = True
except Exception:  # noqa: BLE001
    _HAS_Z3 = False
    z3 = None

from ..candidate_manager import WEIGHTS


def available() -> bool:
    return _HAS_Z3


def solve(pool: Sequence[Any], *,
          constraints: dict[str, float] | None = None,
          objective: str = "balanced",
          top_k: int | None = None) -> dict[str, Any]:
    """Pick the best feasible candidate index via Z3 Optimize.

    `pool` items need `.stats` dicts with gates/t_count/depth/
    two_qubit/swaps (routing). `constraints` keys: max_t, max_depth,
    max_gates, max_two_qubit, max_swaps. Returns
    {"status": "sat"|"unsat"|"unknown", "index": int|None, ...}.
    """
    if not _HAS_Z3:
        return {"status": "skipped", "detail": "z3-solver not installed"}
    constraints = constraints or {}
    candidates = list(pool[:top_k]) if top_k else list(pool)
    n = len(candidates)
    if n == 0:
        return {"status": "unsat", "detail": "empty pool"}

    opt = z3.Optimize()
    sel = [z3.Bool(f"c{i}") for i in range(n)]
    opt.add(z3.PbEq([(s, 1) for s in sel], 1))

    def stat(i: int, key: str) -> z3.ArithRef:
        return z3.If(sel[i], z3.IntVal(int(candidates[i].stats.get(key, 0))), 0)

    def cap(key: str, stat_key: str) -> None:
        if key in constraints:
            opt.add(z3.Sum([stat(i, stat_key) for i in range(n)])
                    <= int(constraints[key]))

    cap("max_t", "t_count")
    cap("max_depth", "depth")
    cap("max_gates", "gates")
    cap("max_two_qubit", "two_qubit")
    cap("max_swaps", "swaps")

    w = WEIGHTS.get(objective, WEIGHTS["balanced"])
    cost = z3.Sum([
        int(round(w[0] * 1000)) * stat(i, "gates")
        + int(round(w[1] * 1000)) * stat(i, "t_count")
        + int(round(w[2] * 1000)) * stat(i, "depth")
        + int(round(w[3] * 1000)) * stat(i, "swaps")
        for i in range(n)
    ])
    opt.minimize(cost)

    if opt.check() != z3.sat:
        return {"status": "unsat", "detail": "no candidate satisfies constraints"}
    model = opt.model()
    chosen = next(i for i in range(n) if z3.is_true(model.eval(sel[i], model_completion=True)))
    return {
        "status": "sat",
        "index": chosen,
        "label": candidates[chosen].label,
        "constraints": constraints,
        "objective": objective,
        "pool_size": n,
    }


def solve_with_noise(pool, noise, *, objective="balanced", error_threshold=0.01, constraints=None, top_k=None):
    """Noise-aware selection is not implemented.

    This function must not pretend to use the noise topology: it returns an
    explicit UNSUPPORTED result instead of silently delegating to solve().
    """
    return {
        "status": "unsupported",
        "detail": "solve_with_noise is not implemented; no noise-aware selection was performed",
        "noise_used": False,
    }
