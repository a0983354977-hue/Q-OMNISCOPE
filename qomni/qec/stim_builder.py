"""Stim circuit construction and loading (Phase 2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._deps import DependencyUnavailable, require
from .circuit_validator import CircuitValidationError, validate_circuit
from .experiment import sha256_text


class CircuitBuildError(ValueError):
    def __init__(self, code: str, message: str, *, unsupported: bool = False):
        self.code = code
        self.unsupported = unsupported
        super().__init__(message)


def _noise_kwargs(spec: dict[str, Any]) -> dict[str, float]:
    return {
        "after_clifford_depolarization": float(spec["gate_error_parameters"]["after_clifford_depolarization"]),
        "after_reset_flip_probability": float(spec["gate_error_parameters"]["after_reset_flip_probability"]),
        "before_measure_flip_probability": float(spec["measurement_error_parameters"]["before_measure_flip_probability"]),
        "before_round_data_depolarization": float(spec["idle_error_parameters"]["before_round_data_depolarization"]),
    }


def build_rotated_memory(basis: str, distance: int, rounds: int, noise: dict[str, float]) -> Any:
    stim = require("stim")
    if basis not in ("x", "z"):
        raise CircuitBuildError("unsupported_circuit", f"unknown basis {basis!r}", unsupported=True)
    return stim.Circuit.generated(
        f"surface_code:rotated_memory_{basis}",
        distance=distance,
        rounds=rounds,
        **noise,
    )


def build_circuit_from_spec(spec: dict[str, Any], *, base_dir: str | Path | None = None) -> Any:
    """Build or load the circuit for a specification, then validate it."""
    try:
        stim = require("stim")
    except DependencyUnavailable as exc:
        raise CircuitBuildError("stim_unavailable", str(exc), unsupported=True) from exc

    source = spec["circuit_source"]
    try:
        if source == "builtin:rotated_memory_x":
            circuit = build_rotated_memory("x", spec["code_distance"], spec["rounds"], _noise_kwargs(spec))
        elif source == "builtin:rotated_memory_z":
            circuit = build_rotated_memory("z", spec["code_distance"], spec["rounds"], _noise_kwargs(spec))
        elif source.startswith("file:"):
            raw_path = source[len("file:"):]
            path = Path(raw_path)
            if not path.is_absolute() and base_dir is not None:
                path = Path(base_dir) / path
            text = path.read_text(encoding="utf-8")
            circuit = stim.Circuit(text)
        else:
            raise CircuitBuildError("unsupported_circuit", f"unsupported circuit_source {source!r}", unsupported=True)
    except CircuitBuildError:
        raise
    except FileNotFoundError as exc:
        raise CircuitBuildError("circuit_file_missing", str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise CircuitBuildError("invalid_circuit", f"Stim could not load circuit: {type(exc).__name__}: {exc}", unsupported=True) from exc

    try:
        validate_circuit(
            circuit,
            expected_detectors=spec.get("detector_count"),
            expected_observables=spec.get("observable_count"),
        )
    except CircuitValidationError as exc:
        raise CircuitBuildError(exc.code, str(exc), unsupported=exc.unsupported) from exc
    return circuit


def circuit_text(circuit: Any) -> str:
    return str(circuit)


def build_circuit_with_hash(spec: dict[str, Any], *, base_dir: str | Path | None = None) -> tuple[Any, str]:
    circuit = build_circuit_from_spec(spec, base_dir=base_dir)
    return circuit, sha256_text(circuit_text(circuit))
