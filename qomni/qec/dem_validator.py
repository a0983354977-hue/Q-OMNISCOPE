"""DEM validation: syntax, counts, error mechanisms and decoder suitability (Phase 3)."""

from __future__ import annotations

from typing import Any

from ._deps import DependencyUnavailable, require


class DemValidationError(ValueError):
    def __init__(self, code: str, message: str, *, unsupported: bool = False,
                 diagnostics: list[dict[str, Any]] | None = None):
        self.code = code
        self.unsupported = unsupported
        self.diagnostics = diagnostics or []
        super().__init__(message)


def inspect_dem(dem: Any) -> dict[str, Any]:
    """Inspect a Stim DEM without discarding information.

    Returns detector/observable/error counts and every error mechanism whose
    connected component touches more than two detectors (hyperedge).
    """
    mechanisms = 0
    hyperedges: list[dict[str, Any]] = []
    for inst in dem.flattened():
        if inst.type != "error":
            continue
        mechanisms += 1
        probability = inst.args_copy()[0] if inst.args_copy() else None
        component_detectors: list[int] = []
        component_observables: list[int] = []
        components: list[dict[str, Any]] = []

        def flush() -> None:
            nonlocal component_detectors, component_observables
            if component_detectors or component_observables:
                components.append({
                    "detectors": list(component_detectors),
                    "observables": list(component_observables),
                })
            component_detectors = []
            component_observables = []

        for target in inst.targets_copy():
            if target.is_separator():
                flush()
            elif target.is_relative_detector_id():
                component_detectors.append(target.val)
            elif target.is_logical_observable_id():
                component_observables.append(target.val)
        flush()

        for component in components:
            if len(component["detectors"]) > 2:
                hyperedges.append({
                    "probability": probability,
                    "detectors": component["detectors"],
                    "observables": component["observables"],
                })

    return {
        "num_detectors": dem.num_detectors,
        "num_observables": dem.num_observables,
        "num_error_mechanisms": mechanisms,
        "hyperedges": hyperedges,
    }


def parse_dem_text(text: str) -> Any:
    try:
        stim = require("stim")
    except DependencyUnavailable as exc:
        raise DemValidationError("stim_unavailable", str(exc), unsupported=True) from exc
    try:
        return stim.DetectorErrorModel(text)
    except Exception as exc:  # noqa: BLE001
        raise DemValidationError(
            "invalid_dem_syntax", f"Stim rejected the DEM: {type(exc).__name__}: {exc}", unsupported=True
        ) from exc


def validate_dem(
    dem: Any,
    *,
    expected_detectors: int | None = None,
    expected_observables: int | None = None,
    require_graphlike: bool = True,
) -> dict[str, Any]:
    report = inspect_dem(dem)
    if expected_detectors is not None and report["num_detectors"] != expected_detectors:
        raise DemValidationError(
            "dem_detector_count_mismatch",
            f"DEM has {report['num_detectors']} detectors, expected {expected_detectors}",
            diagnostics=[report],
        )
    if expected_observables is not None and report["num_observables"] != expected_observables:
        raise DemValidationError(
            "dem_observable_count_mismatch",
            f"DEM has {report['num_observables']} observables, expected {expected_observables}",
            diagnostics=[report],
        )
    if require_graphlike and report["hyperedges"]:
        raise DemValidationError(
            "hyperedge_error_mechanism",
            f"DEM contains {len(report['hyperedges'])} error mechanism(s) touching more than two detectors; "
            "PyMatching cannot decode them without silently dropping information",
            unsupported=True,
            diagnostics=report["hyperedges"][:20],
        )
    report["graphlike"] = not report["hyperedges"]
    return report
