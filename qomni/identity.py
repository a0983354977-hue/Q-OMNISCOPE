"""Circuit identity at two levels, deliberately kept apart.

Three questions look similar and are not:

  structural_hash(c)   "is this the same *text* of a circuit?"
                        byte-for-byte over the canonical representation,
                        including the exact stored global phase.

  semantic_key(c)      "would two circuits that hash differently still be
                        *the same operator*?" Built from a normalised form:
                        phase folded modulo 2*pi, parameters quantised,
                        identity gates dropped. Two circuits with the same
                        semantic key are *probably* equivalent; the key is a
                        cheap filter, not a proof.

  equivalence(c1, c2)  "was equality actually *proved*?" That is the
                        verifier's job (QCEC), and it is never inferred from
                        either hash.

Why the split matters
----------------------
Deduplication in the candidate pool needs `semantic_key`: two engines that
both emit `u1(0.5)` and `rz(0.5)+global phase` produce different text for the
same operator, and the pool should keep only the cheaper one.

Auditing needs `structural_hash`: when two circuits claim the same identity,
we must be able to check that nothing was lost, including a phase that the
semantic key folds away.

Neither may be reported as proof. `IdentityRecord` records which level was
used and says plainly that it is not evidence of equivalence.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Any

from . import phase as phase_mod
from .ir import CircuitIR

# Which level of identity a record refers to.
STRUCTURAL = "structural"
SEMANTIC = "semantic"

# Identity gates that carry no operator and whose presence must not split a
# semantic class.
_NEUTRAL = frozenset({"id", "barrier"})

SCHEMA = "qomni-ir/1"


def _gate_text(gate: Any, *, quantise: bool, digits: int = 9) -> str:
    params = gate.params or {}
    if quantise:
        body = ",".join(f"{k}={float(params[k]):.{digits}g}"
                        for k in sorted(params))
    else:
        body = ",".join(f"{k}={float(params[k]).hex()}"
                        for k in sorted(params))
    return (f"{gate.name}{tuple(gate.controls)}{tuple(gate.qubits)}"
            f"{tuple(gate.clbits)}({body})")


def structural_hash(ir: CircuitIR) -> str:
    """Exact identity of the recorded representation.

    Nothing is normalised: phases keep every bit (`float.hex()`), parameters
    keep every bit, and gate order is significant. Two circuits share this
    hash only when their serialised form is literally the same.
    """
    h = hashlib.sha256()
    h.update(f"{SCHEMA}/{STRUCTURAL}|{ir.num_qubits}/{ir.num_clbits}"
             f"|phase={float(ir.global_phase).hex()}".encode())
    for gate in ir.gates:
        h.update(f"|{_gate_text(gate, quantise=False)}".encode())
    return h.hexdigest()


def semantic_key(ir: CircuitIR) -> str:
    """Normalised identity: same operator should give the same key.

    Normalisation applied here (and nowhere else):
      * global phase folded into (-pi, pi] and ignored entirely -- it is
        physically unobservable, so it must not split a semantic class;
      * identity/barrier gates dropped;
      * parameters quantised to 9 significant digits, matching the precision
        at which engines reconstruct phases.

    This is a *heuristic*. Circuits with equal keys are almost certainly
    equivalent, and circuits with different keys may still be equivalent
    (different decompositions of the same unitary). It is a dedup filter.
    """
    h = hashlib.sha256()
    h.update(f"{SCHEMA}/{SEMANTIC}|{ir.num_qubits}/{ir.num_clbits}".encode())
    for gate in ir.gates:
        if gate.name in _NEUTRAL:
            continue
        h.update(f"|{_gate_text(gate, quantise=True)}".encode())
    return h.hexdigest()


def same_structure(a: CircuitIR, b: CircuitIR) -> bool:
    return structural_hash(a) == structural_hash(b)


def same_semantic_class(a: CircuitIR, b: CircuitIR) -> bool:
    return semantic_key(a) == semantic_key(b)


@dataclass(frozen=True)
class IdentityRecord:
    """What we know about one circuit's identity, and what we do not."""

    structural: str
    semantic: str
    global_phase: float
    phase_negligible: bool
    phase_loose: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "structural_hash": self.structural,
            "semantic_key": self.semantic,
            "global_phase": self.global_phase,
            "phase_negligible": self.phase_negligible,
            "phase_loose": self.phase_loose,
            # Two explicit disclaimers. Neither hash proves equivalence.
            "structural_hash_scope": "exact_recorded_representation",
            "semantic_key_scope": "dedup_heuristic_only",
            "proves_equivalence": False,
        }


def identify(ir: CircuitIR) -> IdentityRecord:
    phase_value = float(ir.global_phase)
    return IdentityRecord(
        structural=structural_hash(ir),
        semantic=semantic_key(ir),
        global_phase=phase_value,
        phase_negligible=phase_mod.phases_equal(phase_value, 0.0),
        phase_loose=bool((ir.meta or {}).get("phase_loose")),
    )


# ---------------------------------------------------------------------------
# Comparing two circuits at every level we can honestly report
# ---------------------------------------------------------------------------

def compare(a: CircuitIR, b: CircuitIR,
            *, verified_relation: str | None = None) -> dict[str, Any]:
    """Report every identity level for a pair, without upgrading any of them.

    `verified_relation` is whatever a *proof* established
    (`equivalent` / `equivalent_up_to_global_phase` / `not_equivalent`).
    When it is absent the result says `unproven`, no matter how equal the
    hashes look.
    """
    ia, ib = identify(a), identify(b)
    by_structure = ia.structural == ib.structural
    by_semantic = ia.semantic == ib.semantic

    if verified_relation:
        read_as = verified_relation
    elif by_structure:
        read_as = "identical_representation"
    elif by_semantic:
        read_as = "same_semantic_key_unproven"
    else:
        read_as = "unproven"

    return {
        "structural_equal": by_structure,
        "semantic_equal": by_semantic,
        "verified_relation": verified_relation,
        "read_as": read_as,
        "proven": bool(verified_relation),
        "a": ia.to_dict(),
        "b": ib.to_dict(),
    }


def dedupe_key(ir: CircuitIR) -> str:
    """Key the candidate pool should use.

    Semantic, not structural: the pool exists to find the *cheapest*
    realisation of an operator, so two textual versions of one operator must
    collide. Structural identity is preserved in the report for auditing.
    """
    return semantic_key(ir)


def phase_only_difference(a: CircuitIR, b: CircuitIR) -> bool:
    """True when the circuits match structurally except for the global phase.

    The exact case the split exists for: same text, different phase, so
    `structural_hash` differs and `semantic_key` does not.
    """
    if a.num_qubits != b.num_qubits or a.num_clbits != b.num_clbits:
        return False
    if len(a.gates) != len(b.gates):
        return False
    if phase_mod.phases_equal(a.global_phase, b.global_phase):
        return False
    return all(_gate_text(x, quantise=False) == _gate_text(y, quantise=False)
               for x, y in zip(a.gates, b.gates))
