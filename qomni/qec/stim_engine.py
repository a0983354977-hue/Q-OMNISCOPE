"""Stim execution engine (Phase 2): real sampling with seed control."""

from __future__ import annotations

from typing import Any

from ._deps import DependencyUnavailable, require


class StimExecutionError(RuntimeError):
    def __init__(self, code: str, message: str, *, unsupported: bool = False):
        self.code = code
        self.unsupported = unsupported
        super().__init__(message)


class StimEngine:
    """Thin, explicit wrapper around the real Stim API."""

    def __init__(self, circuit: Any):
        try:
            require("stim")
        except DependencyUnavailable as exc:
            raise StimExecutionError("stim_unavailable", str(exc), unsupported=True) from exc
        self.circuit = circuit
        try:
            self.circuit.compile_detector_sampler()
        except Exception as exc:  # noqa: BLE001
            raise StimExecutionError(
                "stim_circuit_compile_failed",
                f"Stim failed to compile detector sampler: {type(exc).__name__}: {exc}",
                unsupported=True,
            ) from exc

    def sample(
        self,
        shots: int,
        *,
        seed: int | None,
    ) -> tuple[Any, Any]:
        """Sample detector and observable flips with the real Stim simulator."""
        if shots < 1:
            raise StimExecutionError("invalid_shot_count", "shots must be >= 1")
        try:
            sampler = self.circuit.compile_detector_sampler(seed=seed)
            detectors, observables = sampler.sample(shots, separate_observables=True)
        except Exception as exc:  # noqa: BLE001
            raise StimExecutionError(
                "stim_sampling_failed", f"Stim sampling failed: {type(exc).__name__}: {exc}"
            ) from exc
        return detectors, observables
