"""Global-phase semantics for the Unified IR.

A circuit's operator is only defined up to a global phase: |psi> and e^{i*phi}
|psi> are the same physical state. The IR still stores `global_phase` because
*translations* are allowed to trade a phase, and a translator that silently
drops one is a translator whose errors cannot be audited.

This module is the single authority on that field. Three rules:

1. OPENQASM 2 cannot express a global phase. Every export through
   `CircuitIR.to_qasm()` loses it. That loss is *recorded*, never hidden:
   `export_phase_note()` produces the comment line and `phase_delta()`
   describes what was dropped.

2. A transform that is only equivalent up to a global phase must say so by
   setting `global_phase` (or `meta["phase_loose"]`) and by using
   `phase_relation()` to report *which kind* of equality it established.

3. Two kinds of equivalence must never be conflated:

       equivalent                     the operators are equal
       equivalent_up_to_global_phase  the operators differ by e^{i*phi}

   The second is what ZX-calculus reductions actually prove when they drop
   phases. Reporting it as the first is the bug this module exists to prevent.

Normalisation is deliberately *not* applied automatically. Two phases that
differ by exactly 2*pi are physically identical but are different numbers;
whether to fold them is a caller decision (`same_physics()` explains it), not
a hidden side effect of storing a value.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

TWO_PI = 2.0 * math.pi
# Equality tolerance for phase comparisons. Anything below this is treated as
# numerical noise from a floating-point reconstruction, not as a real phase.
PHASE_EPS = 1e-9

# The three relations a verifier or engine may establish.
EQUIVALENT = "equivalent"
UP_TO_GLOBAL_PHASE = "equivalent_up_to_global_phase"
NOT_EQUIVALENT = "not_equivalent"


def is_finite_phase(value: Any) -> bool:
    """True for a finite real that can be stored as a global phase."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def normalise(phase: float) -> float:
    """Fold a phase into (-pi, pi].

    Only for reporting and comparison. The IR keeps the stored value untouched
    so that a transform's exact arithmetic stays auditable.
    """
    if not is_finite_phase(phase):
        raise ValueError(f"phase must be a finite real, got {phase!r}")
    wrapped = math.remainder(float(phase), TWO_PI)
    return TWO_PI + wrapped if wrapped <= -math.pi else wrapped


def phases_equal(a: float, b: float, *, eps: float = PHASE_EPS) -> bool:
    """Physical equality of two global phases (modulo 2*pi)."""
    if not (is_finite_phase(a) and is_finite_phase(b)):
        return False
    return abs(normalise(float(a) - float(b))) <= eps


def same_physics(a: float, b: float, *, eps: float = PHASE_EPS) -> bool:
    """Alias kept explicit at call sites: 'equal numbers' vs 'same state'."""
    return phases_equal(a, b, eps=eps)


@dataclass(frozen=True)
class PhaseDelta:
    """What an operation did to a phase."""

    before: float
    after: float
    epsilon: float = PHASE_EPS

    @property
    def relation(self) -> str:
        """`equivalent` when nothing observable changed."""
        return EQUIVALENT if self.is_negligible else UP_TO_GLOBAL_PHASE

    @property
    def is_negligible(self) -> bool:
        return phases_equal(self.before, self.after, eps=self.epsilon)

    @property
    def raw_difference(self) -> float:
        return float(self.after) - float(self.before)

    @property
    def folded_difference(self) -> float:
        """Difference modulo 2*pi, in (-pi, pi]."""
        return normalise(self.raw_difference)

    def to_dict(self) -> dict[str, Any]:
        return {
            "before": self.before,
            "after": self.after,
            "delta": self.folded_difference,
            "relation": self.relation,
            "negligible": self.is_negligible,
            "epsilon": self.epsilon,
        }

    def describe(self) -> str:
        if self.is_negligible:
            return "global phase unchanged (modulo 2*pi)"
        return (f"differs by a global phase of {self.folded_difference:+.6g} rad "
                f"({self.folded_difference / math.pi:+.6g} pi); "
                f"equivalent up to global phase only")


def phase_delta(before: float, after: float,
                *, eps: float = PHASE_EPS) -> PhaseDelta:
    """Compare two declared global phases."""
    return PhaseDelta(float(before), float(after), eps)


# ---------------------------------------------------------------------------
# Export: OpenQASM 2 cannot carry a global phase
# ---------------------------------------------------------------------------

def export_loss(ir: Any) -> dict[str, Any] | None:
    """Describe the phase a `.to_qasm()` export will drop, or None.

    Returns None when there is nothing to lose, so callers can test truthiness.
    """
    phase = float(getattr(ir, "global_phase", 0.0) or 0.0)
    if abs(normalise(phase)) <= PHASE_EPS:
        return None
    meta = getattr(ir, "meta", {}) or {}
    return {
        "phase": phase,
        "folded": normalise(phase),
        "relation": UP_TO_GLOBAL_PHASE,
        "reason": "OpenQASM 2 has no global-phase statement",
        "phase_loose": bool(meta.get("phase_loose")),
        "source": meta.get("engine") or meta.get("phase_source"),
    }


def export_phase_note(ir: Any) -> str | None:
    """The comment line an exporter must emit when a phase is dropped."""
    loss = export_loss(ir)
    if loss is None:
        return None
    origin = f" (from {loss['source']})" if loss.get("source") else ""
    return (f"// global_phase dropped by OpenQASM 2 export: "
            f"{loss['folded']:+.12g} rad "
            f"({loss['folded'] / math.pi:+.12g} pi){origin}")


# ---------------------------------------------------------------------------
# Verification: what kind of equality was actually proved
# ---------------------------------------------------------------------------

def classify_equivalence(eq_name: str | None) -> str:
    """Map a verifier's `equivalence` string onto the three IR relations.

    Unknown strings map to NOT_EQUIVALENT's opposite -- i.e. they are *not*
    upgraded. A name we do not recognise is not evidence.
    """
    if not eq_name:
        return NOT_EQUIVALENT if False else "unknown"
    key = str(eq_name).lower()
    if key in ("equivalent", "equal"):
        return EQUIVALENT
    if key in ("equivalent_up_to_global_phase", "equivalent_up_to_phase",
               "equal_up_to_global_phase"):
        return UP_TO_GLOBAL_PHASE
    if key == "not_equivalent":
        return NOT_EQUIVALENT
    return "unknown"


def requires_global_phase_agreement(relation: str) -> bool:
    """True when a claim of `equivalent` must also match phases.

    A `verified` verdict is a claim of exact equality; if the two circuits
    declare different global phases, the claim is at most
    `equivalent_up_to_global_phase`. Turning ZX-calculus results into plain
    `equivalent` is exactly the mistake this predicate guards.
    """
    return relation == EQUIVALENT


def reconcile(declared_relation: str, before_phase: float, after_phase: float,
              *, eps: float = PHASE_EPS) -> dict[str, Any]:
    """Downgrade an equivalence claim that the declared phases contradict."""
    delta = phase_delta(before_phase, after_phase, eps=eps)
    if declared_relation == EQUIVALENT and not delta.is_negligible:
        return {
            "relation": UP_TO_GLOBAL_PHASE,
            "downgraded_from": EQUIVALENT,
            "reason": "declared global phases differ",
            "phase_delta": delta.to_dict(),
        }
    return {"relation": declared_relation, "phase_delta": delta.to_dict()}


def summary(ir: Any) -> dict[str, Any]:
    """Phase-relevant facts about one circuit, for reports and validation."""
    phase = float(getattr(ir, "global_phase", 0.0) or 0.0)
    meta = getattr(ir, "meta", {}) or {}
    return {
        "global_phase": phase,
        "folded": normalise(phase) if is_finite_phase(phase) else None,
        "negligible": abs(normalise(phase)) <= PHASE_EPS
        if is_finite_phase(phase) else None,
        "phase_loose": bool(meta.get("phase_loose")),
        "exportable_by_qasm2": export_loss(ir) is None,
    }
