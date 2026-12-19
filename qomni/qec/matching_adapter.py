"""PyMatching adapter and graph validation (Phase 4)."""

from __future__ import annotations

from typing import Any

from ._deps import DependencyUnavailable, require


class MatchingGraphError(ValueError):
    def __init__(self, code: str, message: str, *, unsupported: bool = False):
        self.code = code
        self.unsupported = unsupported
        super().__init__(message)


def build_matching(dem: Any, *, enable_correlations: bool) -> Any:
    """Build a real PyMatching Matching object from a validated DEM."""
    try:
        pymatching = require("pymatching")
    except DependencyUnavailable as exc:
        raise MatchingGraphError("pymatching_unavailable", str(exc), unsupported=True) from exc
    try:
        return pymatching.Matching.from_detector_error_model(
            dem, enable_correlations=bool(enable_correlations)
        )
    except Exception as exc:  # noqa: BLE001
        raise MatchingGraphError(
            "decoder_incompatible_dem",
            f"PyMatching rejected the DEM: {type(exc).__name__}: {exc}",
            unsupported=True,
        ) from exc


def inspect_matching(matching: Any, *, num_detectors: int, num_observables: int) -> dict[str, Any]:
    nodes = getattr(matching, "num_nodes", None)
    edges = getattr(matching, "num_edges", None)
    fault_ids = getattr(matching, "num_fault_ids", None)
    if nodes is not None and nodes != num_detectors:
        raise MatchingGraphError(
            "matching_graph_node_mismatch",
            f"matching graph has {nodes} nodes, DEM declares {num_detectors} detectors",
        )
    if fault_ids is not None and fault_ids != num_observables:
        raise MatchingGraphError(
            "matching_graph_observable_mismatch",
            f"matching graph has {fault_ids} fault ids, DEM declares {num_observables} observables",
        )
    return {
        "num_nodes": nodes,
        "num_edges": edges,
        "num_fault_ids": fault_ids,
    }


def decode_detectors(matching: Any, dets: Any) -> Any:
    try:
        return matching.decode_batch(dets)
    except Exception as exc:  # noqa: BLE001
        raise MatchingGraphError(
            "decoding_failed", f"PyMatching decode_batch failed: {type(exc).__name__}: {exc}"
        ) from exc
