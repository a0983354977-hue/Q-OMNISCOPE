"""Detector Error Model generation (Phase 3)."""

from __future__ import annotations

from typing import Any

from ._deps import DependencyUnavailable, require


class DemGenerationError(RuntimeError):
    def __init__(self, code: str, message: str, *, unsupported: bool = False):
        self.code = code
        self.unsupported = unsupported
        super().__init__(message)


def generate_dem(circuit: Any, *, decompose_errors: bool) -> tuple[Any, dict[str, Any]]:
    """Generate the DEM from a validated Stim circuit.

    The decompose_errors option is recorded in the returned metadata.
    """
    try:
        require("stim")
    except DependencyUnavailable as exc:
        raise DemGenerationError("stim_unavailable", str(exc), unsupported=True) from exc
    try:
        dem = circuit.detector_error_model(decompose_errors=bool(decompose_errors))
    except Exception as exc:  # noqa: BLE001
        raise DemGenerationError(
            "dem_generation_failed",
            f"Stim could not generate a detector error model: {type(exc).__name__}: {exc}",
            unsupported=True,
        ) from exc
    return dem, {"decompose_errors": bool(decompose_errors)}
