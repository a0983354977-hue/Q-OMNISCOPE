"""Engine 03 ??MQT QCEC equivalence checker bridge.

v0.1 status: optional dependency (`mqt-qcec`). QCEC operates on
OpenQASM directly ??no Qiskit required. The verifier writes both
circuits to temp .qasm files and calls `qcec.verify_compilation`
(falls back to `qcec.verify`).

Permutation note: Qiskit's transpiler may permute logical qubits. QCEC
infers the output permutation from terminal measurements, so both sides
are annotated with a measure on every qubit before checking.
"""

from __future__ import annotations

import copy
import tempfile
from pathlib import Path
from typing import Any

from .. import phase as _phase
from ..ir import CircuitIR, Gate
from .qiskit_engine import _HAS_QISKIT, ir_to_qiskit

try:
    from mqt import qcec
    _HAS_QCEC = True
except Exception:
    _HAS_QCEC = False
    qcec = None


def available() -> bool:
    return _HAS_QCEC


# ---------------------------------------------------------------------------
# Verdict contract
# ---------------------------------------------------------------------------
#
# `status` says what the verifier concluded; `reason_code` says why. They are
# independent: ``skipped`` covers three very different situations, and only
# ``verified`` is ever a proof. Nothing here changes the mathematical behaviour
# of the verifier -- it only makes the result legible to the pipeline.

STATUS_REASON: dict[str, str] = {
    "verified": "proof_success",
    "not_equivalent": "counterexample_found",
    "unknown": "inconclusive",
    "timeout": "time_limit",
    "error": "verifier_error",
}

SKIP_REASONS = ("disabled", "missing_dependency", "not_applicable")


def verdict(status: str, *, reason_code: str | None = None,
            method: str = "mqt-qcec", **extra: Any) -> dict[str, Any]:
    """Build a uniform verdict record.

    `verified` is False for every status except ``verified``; `equivalent`
    is a tri-state where ``None`` means "insufficient evidence", never
    "false". Downstream code must test `status`, not truthiness.
    """
    if reason_code is None:
        reason_code = STATUS_REASON.get(status, "unknown")
    record: dict[str, Any] = {
        "status": status,
        "reason_code": reason_code,
        "verified": status == "verified",
        "equivalent": (True if status == "verified"
                       else False if status == "not_equivalent"
                       else None),
        "engine": method,
        "method": method,
    }
    record.update(extra)
    return record


def not_requested(*, method: str = "mqt-qcec") -> dict[str, Any]:
    """The user switched verification off (--no-verify)."""
    return verdict("skipped", reason_code="disabled", method=method,
                   detail="--no-verify")


def _with_full_measurements(ir: CircuitIR) -> CircuitIR:
    """Return a copy where every qubit is measured exactly once.

    Existing measures are kept; missing ones are appended to fresh
    clbits. Used only for the equivalence check, never for artifacts.
    """
    out = copy.deepcopy(ir)
    measured = {g.qubits[0] for g in out.gates
                if g.name == "measure" and g.qubits}
    next_clbit = out.num_clbits
    for q in range(out.num_qubits):
        if q not in measured:
            out.gates.append(Gate(name="measure", qubits=[q],
                                  clbits=[next_clbit]))
            next_clbit += 1
    out.num_clbits = next_clbit
    return out


def _canonical_measurements(ir: CircuitIR) -> CircuitIR:
    """Replace a terminal measurement block by measure(q) -> c[q].

    The transpile verification variant measures every qubit onto its own
    classical bit; QCEC cannot normalise output permutations when the two
    sides disagree about classical destinations, so the baseline is
    annotated the same way. Only valid when measurements are terminal.
    """
    out = ir.copy()
    out.gates = [g for g in out.gates if g.name != "measure"]
    out.num_clbits = out.num_qubits
    for q in range(out.num_qubits):
        out.gates.append(Gate("measure", [q], clbits=[q]))
    return out


def _to_qasm(ir: CircuitIR) -> str:
    return ir.to_qasm()


def _unitary_pairs(before: CircuitIR, after: CircuitIR) -> bool:
    """True when both sides are plain unitary programs with terminal reads.

    Then the comparison can be done on the operators themselves. That is a
    strictly stronger verdict than comparing measurement distributions: a
    phase that no measurement can see still counts as a difference.
    """
    for ir in (before, after):
        if any(g.name == "reset" for g in ir.gates):
            return False
        if not ir.measurements_are_trailing():
            return False
    return True


def _verify_unitaries(before: CircuitIR, after: CircuitIR, timeout_s: float | None = None) -> dict[str, Any] | None:
    """Compare the two operators up to global phase. None if unavailable."""
    ua, ub = before.unitary(), after.unitary()
    result = None
    vkw = {"timeout": timeout_s} if timeout_s else {}
    if _HAS_QISKIT:
        try:
            result = qcec.verify(ir_to_qiskit(ua), ir_to_qiskit(ub), **vkw)
        except Exception:  # noqa: BLE001 - try the QASM path next
            result = None
    if result is None:
        try:
            with tempfile.TemporaryDirectory(prefix="qomni_qcec_u_") as td:
                pa, pb = Path(td) / "before.qasm", Path(td) / "after.qasm"
                pa.write_text(_to_qasm(ua))
                pb.write_text(_to_qasm(ub))
                result = qcec.verify(str(pa), str(pb), **vkw)
        except Exception:  # noqa: BLE001
            return None
    return _verdict(result, before, after, mode="unitary")


def _is_dynamic(ir: CircuitIR) -> bool:
    """reset or measurement before the end: not a plain unitary program."""
    return (any(g.name == "reset" for g in ir.gates)
            or not ir.measurements_are_trailing())


# ---------------------------------------------------------------------------
# Segmented verification for dynamic circuits
#
# A circuit with mid-circuit measurements/resets decomposes as
#   M_k . U_k . M_{k-1} . U_{k-1} . ... . U_0
# where U_i are unitary segments and M_i are classical side-effects.
# The channel is identical iff every U_i matches (up to global phase,
# which is unobservable after a measurement wall) AND the side-effect
# sequence is identical. Each segment is a plain unitary problem, so
# QCEC's exact operator check applies per segment ??a real proof, not a
# sampling heuristic.
# ---------------------------------------------------------------------------

_WALL_OPS = {"measure", "reset"}


def _walls(ir: CircuitIR) -> list[tuple]:
    return [(g.name, tuple(g.qubits), tuple(g.clbits))
            for g in ir.gates if g.name in _WALL_OPS]


def _unitary_segments(ir: CircuitIR) -> list[list[Gate]]:
    segs: list[list[Gate]] = [[]]
    for g in ir.gates:
        if g.name in _WALL_OPS:
            segs.append([])
        else:
            segs[-1].append(g)
    return segs


def _verify_segmented(before: CircuitIR, after: CircuitIR,
                      timeout_s: float | None = None) -> dict[str, Any] | None:
    """Segment-wise QCEC proof for dynamic circuits. None if inapplicable."""
    wb, wa = _walls(before), _walls(after)
    if wb != wa:
        return verdict("not_equivalent", mode="segmented",
                       detail=f"{before.name} vs {after.name}",
                       reason="classical side-effect sequence differs")
    segs_b, segs_a = _unitary_segments(before), _unitary_segments(after)
    if len(segs_b) != len(segs_a):
        return None  # wall positions differ structurally; shouldn't happen

    n_qubits = before.num_qubits
    for i, (sb, sa) in enumerate(zip(segs_b, segs_a)):
        ub = CircuitIR(num_qubits=n_qubits, num_clbits=0,
                       name=f"{before.name}#seg{i}", gates=list(sb))
        ua = CircuitIR(num_qubits=n_qubits, num_clbits=0,
                       name=f"{after.name}#seg{i}", gates=list(sa))
        seg = _verify_unitaries(ub, ua, timeout_s=timeout_s)
        if seg is None:
            return None
        if seg["status"] == "not_equivalent":
            return verdict("not_equivalent", mode="segmented",
                           detail=f"{before.name} vs {after.name}",
                           reason=f"unitary segment {i} differs")
        if seg["status"] != "verified":
            # A segment we could not prove is *not* proof of anything: the
            # whole-circuit claim stays unverified.
            return verdict("unknown", mode="segmented",
                           detail=f"{before.name} vs {after.name}",
                           reason=f"segment {i}: {seg['status']}")
    return verdict("verified", mode="segmented",
                   detail=f"{before.name} vs {after.name}",
                   segments=len(segs_b) - 1)


def _cfg_kwargs(before: CircuitIR, after: CircuitIR) -> dict[str, Any]:
    """QCEC options required by this circuit pair.

    Dynamic primitives (reset, mid-circuit measurement) are not unitary,
    so QCEC refuses them unless asked to transform the dynamic circuit.
    """
    if _is_dynamic(before) or _is_dynamic(after):
        return {"transform_dynamic_circuit": True}
    return {}


def verify_equivalent(before: CircuitIR, after: CircuitIR,
                      *, after_verify_ir: dict | None = None,
                      optimization_level: int = 3,
                      timeout_s: float | None = None) -> dict[str, Any]:
    """Check mathematical equivalence of two IR circuits.

    `after_verify_ir` optionally supplies the measurement-annotated
    variant produced by the compile stage (needed for QCEC to infer
    the transpiler's output qubit permutation).

    Returns a verdict record from `verdict()`:
        status      : verified | not_equivalent | unknown | timeout | error
                      | skipped       (skipped keeps its legacy status name
                                     so callers that only look at `status`
                                     keep working; the three flavours are
                                     separated by `reason_code`)
        reason_code : proof_success | counterexample_found | inconclusive
                      | time_limit | verifier_error | disabled
                      | missing_dependency | not_applicable
        verified    : True only for the proof case
        equivalent  : True / False / None (None = no evidence either way)

    It never upgrades partial information to a proof.
    """
    if not available():
        return verdict("skipped", reason_code="missing_dependency",
                       detail="mqt.qcec not installed (pip install mqt-qcec)")

    if _unitary_pairs(before, after):
        unit = _verify_unitaries(before, after, timeout_s=timeout_s)
        if unit is not None:
            return unit

    # Dynamic circuits (interleaved measurements / resets): prove
    # segment-wise instead of asking QCEC to transform the whole thing.
    if _is_dynamic(before) or _is_dynamic(after):
        seg = _verify_segmented(before, after, timeout_s=timeout_s)
        if seg is not None:
            return seg
        # fall through to the QCEC dynamic path as a last resort

    trailing = before.measurements_are_trailing() and after.measurements_are_trailing()
    if after_verify_ir is not None and trailing:
        # Compile stage ran: both sides get the canonical terminal annotation.
        before_v = _canonical_measurements(before)
        after_v = CircuitIR.from_dict(after_verify_ir)
    else:
        # No compile: keep the original destinations on both sides.
        before_v = _with_full_measurements(before)
        after_v = _with_full_measurements(after)

    # Preferred path: pass QuantumCircuit objects. QCEC's QASM frontend
    # loses the measure->clbit permutation info that its compilation
    # profile needs; circuit objects preserve it.
    kwargs = _cfg_kwargs(before_v, after_v)
    if timeout_s:
        kwargs["timeout"] = timeout_s

    if _HAS_QISKIT:
        try:
            qc_a = ir_to_qiskit(before_v)
            qc_b = ir_to_qiskit(after_v)
            return _run_qcec(qc_a, qc_b, before, after,
                             optimization_level, kwargs)
        except Exception:
            pass  # fall through to QASM path

    with tempfile.TemporaryDirectory(prefix="qomni_qcec_") as td:
        pa = Path(td) / "before.qasm"
        pb = Path(td) / "after.qasm"
        pa.write_text(_to_qasm(before_v))
        pb.write_text(_to_qasm(after_v))
        try:
            fn = getattr(qcec, "verify_compilation", None) or qcec.verify
            if fn is qcec.verify_compilation:
                result = fn(str(pa), str(pb),
                            optimization_level=optimization_level, **kwargs)
            else:
                result = fn(str(pa), str(pb), **kwargs)
            return _verdict(result, before, after)
        except Exception as exc:  # noqa: BLE001
            return verdict("error", detail=str(exc))


def _run_qcec(circ_a, circ_b, before: CircuitIR, after: CircuitIR,
              optimization_level: int,
              kwargs: dict[str, Any] | None = None) -> dict[str, Any]:
    fn = getattr(qcec, "verify_compilation", None)
    try:
        if fn is not None:
            result = fn(circ_a, circ_b, optimization_level=optimization_level,
                        **(kwargs or {}))
        else:
            result = qcec.verify(circ_a, circ_b, **(kwargs or {}))
        return _verdict(result, before, after)
    except Exception as exc:  # noqa: BLE001
        # QCEC raises on some resource-limit paths; a wall-clock deadline is a
        # timeout, not a verifier defect, and must not be reported as `error`.
        name = type(exc).__name__.lower()
        text = str(exc).lower()
        if "timeout" in name or "time" in name or "timeout" in text:
            return verdict("timeout", detail=str(exc))
        return verdict("error", detail=str(exc))


def _checker_verdicts(result: Any) -> list[dict[str, Any]]:
    """Per-checker results from QCEC's JSON report (stable public output)."""
    try:
        data = result.json()
    except Exception:  # noqa: BLE001 - diagnostics only
        return []
    checkers = data.get("checkers") if isinstance(data, dict) else None
    return [c for c in checkers or [] if isinstance(c, dict)]


def _verdict(result: Any, before: CircuitIR, after: CircuitIR,
             mode: str = "measurement") -> dict[str, Any]:
    equiv = getattr(result, "equivalence", None)
    eq_name = getattr(equiv, "name", str(equiv))
    proved = {"equivalent", "equivalent_up_to_phase",
              "equivalent_up_to_global_phase"}
    resolved_by = None

    if eq_name in proved:
        status = "verified"
    elif eq_name == "not_equivalent":
        status = "not_equivalent"
    elif eq_name == "no_information":
        # QCEC's aggregate declines when one checker proves non-equivalence
        # and a sampling-based checker only "probably" agrees. A definitive
        # not_equivalent from a single checker is a proof, so it wins; the
        # reverse never does: partial information is never upgraded to
        # "verified". This also removes the aggregate's run-to-run noise.
        decisive = [c.get("checker") for c in _checker_verdicts(result)
                    if c.get("equivalence") == "not_equivalent"]
        if decisive:
            status, resolved_by = "not_equivalent", ",".join(
                str(d) for d in decisive)
        else:
            status = "unknown"
    elif eq_name == "probably_equivalent":
        # Sampling agreement is evidence, not a proof: it must never be
        # reported as verified.
        status = "unknown"
    else:  # probably_not_equivalent and anything unknown
        status = "unknown"

    out = verdict(status, mode=mode,
                  detail=f"{before.name} vs {after.name}",
                  equivalence=eq_name)
    if resolved_by:
        out["resolved_by"] = resolved_by

    # Record *which* equality was proved, and downgrade an exact-equality
    # claim when the two circuits declare conflicting global phases. QCEC
    # checks the operator up to global phase; a `verified` verdict alone
    # must not be read as "the declared phase is preserved".
    relation = _phase.classify_equivalence(eq_name)
    if status == "verified":
        reconciled = _phase.reconcile(
            relation,
            getattr(before, "global_phase", 0.0),
            getattr(after, "global_phase", 0.0))
        out["equivalence_relation"] = reconciled["relation"]
        if reconciled.get("downgraded_from"):
            out["phase_delta"] = reconciled.get("phase_delta")
            out["downgraded_from"] = reconciled["downgraded_from"]
            out["note"] = ("both operators match up to a global phase, but the "
                           "declared global phases differ; the result is not "
                           "exact equality")
    return out
