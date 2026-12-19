"""Validate Stim circuits before execution (Clifford / detector / observable checks)."""

from __future__ import annotations

from typing import Any

from ._deps import DependencyUnavailable, require

# Non-Clifford gates that Stim's tableau sampler cannot execute. Stim may reject
# some of them at parse time already; this explicit list gives a stable error.
NON_CLIFFORD_GATES = {
    "T", "TDAG", "CCX", "CCY", "CCZ", "CH", "CS", "CS_DAG", "CRX", "CRY", "CRZ",
    "U", "U2", "U3",
}


class CircuitValidationError(ValueError):
    def __init__(self, code: str, message: str, *, unsupported: bool = False):
        self.code = code
        self.unsupported = unsupported
        super().__init__(message)


def validate_circuit(
    circuit: Any,
    *,
    expected_detectors: int | None = None,
    expected_observables: int | None = None,
) -> dict[str, Any]:
    """Validate a Stim circuit and return its real structural counts.

    Raises CircuitValidationError with a code when invalid or unsupported.
    """
    try:
        stim = require("stim")
    except DependencyUnavailable as exc:
        raise CircuitValidationError("stim_unavailable", str(exc), unsupported=True) from exc

    if not isinstance(circuit, stim.Circuit):
        raise CircuitValidationError("invalid_circuit", "object is not a stim.Circuit")

    for instruction in circuit:
        name = instruction.name
        if name in NON_CLIFFORD_GATES:
            raise CircuitValidationError(
                "unsupported_non_clifford_gate",
                f"Stim cannot simulate non-Clifford gate '{name}'",
                unsupported=True,
            )

    if circuit.num_detectors < 1:
        raise CircuitValidationError("invalid_detector_declaration", "circuit declares no detectors")
    if circuit.num_observables < 1:
        raise CircuitValidationError("invalid_observable_declaration", "circuit declares no observables")

    if expected_detectors is not None and circuit.num_detectors != expected_detectors:
        raise CircuitValidationError(
            "detector_count_mismatch",
            f"circuit has {circuit.num_detectors} detectors, specification expects {expected_detectors}",
        )
    if expected_observables is not None and circuit.num_observables != expected_observables:
        raise CircuitValidationError(
            "observable_count_mismatch",
            f"circuit has {circuit.num_observables} observables, specification expects {expected_observables}",
        )

    # Compiling the detector sampler is the real Stim check that the circuit is a
    # valid stabilizer circuit with well-formed detector/observable declarations.
    try:
        circuit.compile_detector_sampler()
    except Exception as exc:  # noqa: BLE001
        raise CircuitValidationError(
            "unsupported_circuit", f"Stim rejected the circuit: {type(exc).__name__}: {exc}",
            unsupported=True,
        ) from exc

    return {
        "valid": True,
        "detector_count": circuit.num_detectors,
        "observable_count": circuit.num_observables,
        "instruction_count": len(circuit),
    }
