"""IR Validator -- semantic and structural checks on a CircuitIR.

The validator answers one question: *is this CircuitIR internally consistent
and exportable, or did an engine hand us something that only looks like a
circuit?* It never rewrites the circuit. It returns a list of diagnostics and
a machine-readable summary, so callers can decide what to do.

Two severity levels, deliberately kept apart:

  error    the IR is malformed. It cannot be exported, verified or executed.
           Examples: wire index out of range, unknown gate name, control and
           target wire overlapping, NaN/inf parameter, measure without a
           classical destination.
  warning  the IR is well-formed but carries a property that a later stage
           may silently mishandle. Examples: measurement not trailing (ZX
           engines cannot consume it), parameters already folded to floats
           (symbolic information was lost upstream), a non-zero global phase
           (OpenQASM 2 cannot express it), duplicated measurement of the same
           classical bit.

The distinction matters for the pipeline: errors must abort, warnings must be
reported. Conflating them is how "we optimised a circuit that was never a
circuit" becomes a silent success.

Validation is structural only. Passing it says nothing about equivalence to
any other circuit -- that is the verifier's job.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable

from .ir import (ARITY, CONTROLLED, PARAM_KEYS, CircuitIR, QasmExportError,
                 _expand_for_qasm)

# Codes are stable identifiers; tests and reports match on these, never on the
# human-readable message.
E_UNKNOWN_GATE = "unknown_gate"
E_BAD_ARITY = "bad_arity"
E_QUBIT_RANGE = "qubit_out_of_range"
E_CLBIT_RANGE = "clbit_out_of_range"
E_WIRE_OVERLAP = "wire_overlap"
E_DUPLICATE_WIRE = "duplicate_wire"
E_BAD_PARAM = "bad_parameter"
E_MISSING_PARAM = "missing_parameter"
E_EXTRA_PARAM = "unexpected_parameter"
E_MEASURE_NO_CLBIT = "measure_without_clbit"
E_MEASURE_INTERLEAVED = "measurement_interleaved"
E_BAD_DIMENSIONS = "bad_dimensions"
E_GLOBAL_PHASE = "bad_global_phase"

W_MEASURE_NOT_TRAILING = "measurement_not_trailing"
W_RESET_PRESENT = "reset_present"
W_DUPLICATE_MEASURE = "duplicate_measurement"
W_NONZERO_PHASE = "nonzero_global_phase"
W_FLOAT_PARAM = "floating_point_parameter"
W_SYMBOLIC_UNEVALUATED = "symbolic_parameter_unevaluated"
W_UNEXPORTABLE = "not_openqasm2_exportable"
W_EMPTY = "empty_circuit"
W_CLBITS_UNUSED = "unused_classical_bits"


@dataclass(frozen=True)
class Diagnostic:
    severity: str            # "error" | "warning"
    code: str
    message: str
    gate_index: int | None = None
    gate_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }
        if self.gate_index is not None:
            out["gate_index"] = self.gate_index
        if self.gate_name is not None:
            out["gate_name"] = self.gate_name
        return out

    def __str__(self) -> str:
        where = ""
        if self.gate_index is not None:
            where = f" [gate #{self.gate_index}"
            if self.gate_name:
                where += f" {self.gate_name}"
            where += "]"
        return f"{self.severity}: {self.code}{where}: {self.message}"


@dataclass
class ValidationResult:
    diagnostics: list[Diagnostic] = field(default_factory=list)
    checks_run: int = 0

    # ---- queries ----
    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "error"]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "warning"]

    @property
    def ok(self) -> bool:
        """True when the IR is structurally usable (warnings are allowed)."""
        return not self.errors

    def has(self, code: str) -> bool:
        return any(d.code == code for d in self.diagnostics)

    def codes(self) -> set[str]:
        return {d.code for d in self.diagnostics}

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.ok,
            "errors": [d.to_dict() for d in self.errors],
            "warnings": [d.to_dict() for d in self.warnings],
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "checks_run": self.checks_run,
            # Explicit: structural validity is not an equivalence claim.
            "scope": "structural_only",
        }

    def summary(self) -> str:
        if self.ok:
            tail = (f" ({len(self.warnings)} warning(s))"
                    if self.warnings else "")
            return f"valid{tail}"
        return f"invalid ({len(self.errors)} error(s))"


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def validate(ir: CircuitIR, *,
             check_export: bool = True,
             require_trailing_measure: bool = False,
             symbolic_params: dict[int, dict[str, str]] | None = None,
             ) -> ValidationResult:
    """Validate one CircuitIR.

    `check_export` also proves every gate has an OpenQASM 2.0 encoding; turn
    it off for IR that is only consumed by the Rust core.
    `require_trailing_measure` promotes W_MEASURE_NOT_TRAILING to an error,
    for callers (ZX-based engines) that cannot handle interleaved measurement.
    `symbolic_params` maps a gate index to its unevaluated parameter
    expressions, as produced by the OpenQASM 3 front end. A gate listed there
    legitimately has empty `params`; without this argument it would be
    reported as a parameter error, which is why it is passed explicitly
    instead of guessed from the shape of the dict.
    """
    symbolic_params = symbolic_params or {}
    result = ValidationResult()
    def err(code: str, message: str, **kw: Any) -> None:
        result.diagnostics.append(Diagnostic("error", code, message, **kw))

    def warn(code: str, message: str, **kw: Any) -> None:
        result.diagnostics.append(Diagnostic("warning", code, message, **kw))

    # ---- circuit-level ----
    result.checks_run += 1
    if not isinstance(ir.num_qubits, int) or isinstance(ir.num_qubits, bool):
        err(E_BAD_DIMENSIONS, f"num_qubits must be an int, got {ir.num_qubits!r}")
    elif ir.num_qubits < 0:
        err(E_BAD_DIMENSIONS, f"num_qubits must be >= 0, got {ir.num_qubits}")

    result.checks_run += 1
    if not isinstance(ir.num_clbits, int) or isinstance(ir.num_clbits, bool):
        err(E_BAD_DIMENSIONS, f"num_clbits must be an int, got {ir.num_clbits!r}")
    elif ir.num_clbits < 0:
        err(E_BAD_DIMENSIONS, f"num_clbits must be >= 0, got {ir.num_clbits}")

    result.checks_run += 1
    if not _is_finite_number(ir.global_phase):
        err(E_GLOBAL_PHASE,
            f"global_phase must be a finite real, got {ir.global_phase!r}")

    n_q = ir.num_qubits if isinstance(ir.num_qubits, int) and ir.num_qubits >= 0 else 0
    n_c = ir.num_clbits if isinstance(ir.num_clbits, int) and ir.num_clbits >= 0 else 0

    result.checks_run += 1
    if not ir.gates:
        warn(W_EMPTY, "circuit has no gates")

    # ---- per gate ----
    measured_clbits: dict[int, int] = {}
    has_measure = False
    has_reset = False
    saw_non_measure = False
    interleaved = False
    used_clbits: set[int] = set()

    for index, gate in enumerate(ir.gates):
        name = getattr(gate, "name", None)
        if not isinstance(name, str) or not name:
            err(E_UNKNOWN_GATE, f"gate name must be a non-empty string, "
                                f"got {name!r}", gate_index=index)
            continue

        result.checks_run += 1
        if name not in ARITY and name != "barrier":
            err(E_UNKNOWN_GATE, f"unknown gate '{name}'", gate_index=index,
                gate_name=name)
            continue

        if name == "measure":
            has_measure = True
        elif name == "reset":
            has_reset = True
        else:
            if has_measure:
                interleaved = True
            saw_non_measure = True

        # ---- wires ----
        qubits = getattr(gate, "qubits", None)
        controls = getattr(gate, "controls", None)
        clbits = getattr(gate, "clbits", None)
        if not isinstance(qubits, list) or not isinstance(controls, list) \
                or not isinstance(clbits, list):
            err(E_BAD_ARITY, "qubits/controls/clbits must be lists",
                gate_index=index, gate_name=name)
            continue

        result.checks_run += 1
        if name != "barrier":
            expected = ARITY[name]
            actual = len(qubits) + len(controls)
            if actual != expected:
                err(E_BAD_ARITY,
                    f"gate '{name}' needs {expected} qubit wire(s), got {actual} "
                    f"({len(controls)} control + {len(qubits)} target)",
                    gate_index=index, gate_name=name)
        else:
            if not qubits and not controls:
                err(E_BAD_ARITY, "barrier needs at least one wire",
                    gate_index=index, gate_name=name)

        result.checks_run += 1
        all_wires = controls + qubits
        for wire in all_wires:
            if not isinstance(wire, int) or isinstance(wire, bool):
                err(E_QUBIT_RANGE, f"wire index must be an int, got {wire!r}",
                    gate_index=index, gate_name=name)
            elif not 0 <= wire < n_q:
                err(E_QUBIT_RANGE,
                    f"wire {wire} out of range for {n_q} qubit(s)",
                    gate_index=index, gate_name=name)

        result.checks_run += 1
        if len(set(all_wires)) != len(all_wires):
            dupes = sorted({w for w in all_wires if all_wires.count(w) > 1})
            err(E_DUPLICATE_WIRE,
                f"gate '{name}' uses wire(s) {dupes} more than once",
                gate_index=index, gate_name=name)

        # A control wire that is also a target shows up as a duplicate wire
        # above; report each defect once so the diagnostic count stays honest.
        result.checks_run += 1
        if name in CONTROLLED and len(controls) != CONTROLLED[name] \
                and len(qubits) != ARITY[name] - len(controls):
            err(E_BAD_ARITY,
                f"gate '{name}' expects {CONTROLLED[name]} control wire(s), "
                f"got {len(controls)}", gate_index=index, gate_name=name)

        # ---- classical wires ----
        if name == "measure":
            result.checks_run += 1
            if len(clbits) != 1:
                err(E_MEASURE_NO_CLBIT,
                    f"measure needs exactly 1 classical bit, got {len(clbits)}",
                    gate_index=index, gate_name=name)
            else:
                clbit = clbits[0]
                if not isinstance(clbit, int) or isinstance(clbit, bool):
                    err(E_CLBIT_RANGE,
                        f"classical bit must be an int, got {clbit!r}",
                        gate_index=index, gate_name=name)
                elif n_c and not 0 <= clbit < n_c:
                    err(E_CLBIT_RANGE,
                        f"classical bit {clbit} out of range for {n_c} bit(s)",
                        gate_index=index, gate_name=name)
                else:
                    used_clbits.add(clbit)
                    measured_clbits[clbit] = measured_clbits.get(clbit, 0) + 1
        elif clbits:
            err(E_CLBIT_RANGE,
                f"gate '{name}' must not carry classical bit(s)",
                gate_index=index, gate_name=name)

        # ---- parameters ----
        params = getattr(gate, "params", None)
        result.checks_run += 1
        if not isinstance(params, dict):
            err(E_BAD_PARAM, "params must be a dict", gate_index=index,
                gate_name=name)
            continue

        declared_keys = PARAM_KEYS.get(name, ())
        symbolic_here = symbolic_params.get(index) or {}
        for key, value in params.items():
            result.checks_run += 1
            if not isinstance(key, str):
                err(E_BAD_PARAM, f"parameter name must be a string, got {key!r}",
                    gate_index=index, gate_name=name)
                continue
            if not _is_finite_number(value):
                err(E_BAD_PARAM,
                    f"parameter '{key}' must be a finite real, got {value!r}",
                    gate_index=index, gate_name=name)
        for key in declared_keys:
            result.checks_run += 1
            if key not in params and key not in symbolic_here:
                err(E_MISSING_PARAM,
                    f"gate '{name}' is missing parameter '{key}'",
                    gate_index=index, gate_name=name)
        for key in params:
            result.checks_run += 1
            if isinstance(key, str) and key not in declared_keys:
                err(E_EXTRA_PARAM,
                    f"gate '{name}' has no parameter '{key}' "
                    f"(expected {declared_keys or 'none'})",
                    gate_index=index, gate_name=name)

        # A gate whose parameters were kept symbolic is representable, but it
        # is not executable and cannot enter a numeric proof. Say so once per
        # gate instead of letting a downstream stage read empty params as 0.0.
        result.checks_run += 1
        if symbolic_here:
            warn(W_SYMBOLIC_UNEVALUATED,
                 f"gate '{name}' has unevaluated symbolic parameter(s) "
                 f"{sorted(symbolic_here)}; it must not enter a numeric proof "
                 f"or be evaluated with default values",
                 gate_index=index, gate_name=name)

        # ---- exportability ----
        if check_export and not symbolic_here:
            result.checks_run += 1
            try:
                _expand_for_qasm(gate)
            except QasmExportError as exc:
                warn(W_UNEXPORTABLE, str(exc), gate_index=index, gate_name=name)

        # ---- symbolic-loss signal ----
        result.checks_run += 1
        if hasattr(gate, "symbolic_params") or (
                isinstance(params, dict)
                and any(isinstance(v, str) for v in params.values())):
            # A numeric IR that already carries strings is a schema mismatch,
            # not a symbolic circuit: this IR has no expression nodes.
            warn(W_FLOAT_PARAM,
                 f"gate '{name}' carries non-numeric parameters; the numeric IR "
                 f"cannot represent symbolic values", gate_index=index,
                 gate_name=name)

    # ---- circuit-wide consequences ----
    result.checks_run += 1
    if interleaved:
        warn(W_MEASURE_NOT_TRAILING,
             "measurement is not trailing: ZX-based engines cannot consume "
             "this circuit and some transforms would reorder classical bits")

    result.checks_run += 1
    if require_trailing_measure and interleaved:
        result.diagnostics = [d for d in result.diagnostics
                              if d.code != W_MEASURE_NOT_TRAILING]
        err(E_MEASURE_INTERLEAVED,
            "measurement must be trailing for this consumer")

    result.checks_run += 1
    if has_reset:
        warn(W_RESET_PRESENT,
             "circuit contains reset: not a unitary map, and any transform "
             "must preserve the wall-op schedule")

    result.checks_run += 1
    repeated = {c: n for c, n in measured_clbits.items() if n > 1}
    if repeated:
        warn(W_DUPLICATE_MEASURE,
             f"classical bit(s) {sorted(repeated)} are written more than once; "
             f"only the last write survives on real hardware")

    result.checks_run += 1
    if _is_finite_number(ir.global_phase):
        if abs(float(ir.global_phase)) > 1e-12:
            warn(W_NONZERO_PHASE,
                 f"global_phase={ir.global_phase!r} is physically unobservable "
                 f"but OpenQASM 2 cannot express it; exports drop it")

    result.checks_run += 1
    if n_c and not used_clbits and not has_measure:
        warn(W_CLBITS_UNUSED,
             f"{n_c} classical bit(s) declared but never measured")

    return result


def validate_dict(data: Any, **kwargs: Any) -> ValidationResult:
    """Validate a serialised IR dict without trusting its shape."""
    result = ValidationResult()
    if not isinstance(data, dict):
        result.diagnostics.append(Diagnostic(
            "error", "bad_document", f"IR must be a JSON object, got {type(data).__name__}"))
        return result
    required = ("num_qubits", "gates")
    missing = [k for k in required if k not in data]
    if missing:
        result.diagnostics.append(Diagnostic(
            "error", "missing_field", f"IR is missing required field(s) {missing}"))
        return result
    try:
        ir = CircuitIR.from_dict(data)
    except Exception as exc:  # noqa: BLE001 - malformed input is the point
        result.diagnostics.append(Diagnostic(
            "error", "undeserialisable",
            f"IR could not be deserialised: {type(exc).__name__}: {exc}"))
        return result
    nested = validate(ir, **kwargs)
    nested.diagnostics.extend(result.diagnostics)
    return nested


def assert_valid(ir: CircuitIR, **kwargs: Any) -> ValidationResult:
    """Validate and raise on structural errors. Warnings are returned only."""
    result = validate(ir, **kwargs)
    if not result.ok:
        detail = "; ".join(str(d) for d in result.errors)
        raise ValueError(f"invalid CircuitIR: {detail}")
    return result
