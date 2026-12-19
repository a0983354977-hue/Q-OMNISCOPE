"""PyMatching decoder engine (Phase 4): real decoding and observable comparison."""

from __future__ import annotations

from typing import Any

from . import decoder_validator, matching_adapter
from .decoder_validator import DecoderValidationError
from .matching_adapter import MatchingGraphError


class DecoderEngineError(RuntimeError):
    def __init__(self, code: str, message: str, *, unsupported: bool = False):
        self.code = code
        self.unsupported = unsupported
        super().__init__(message)


class PyMatchingDecoder:
    """Decoder backed by the real PyMatching matching graph."""

    def __init__(self, dem: Any, spec: dict[str, Any]):
        config = decoder_validator.validate_decoder_configuration(spec)
        self.num_detectors = dem.num_detectors
        self.num_observables = dem.num_observables
        try:
            self.matching = matching_adapter.build_matching(
                dem, enable_correlations=config["enable_correlations"]
            )
            self.graph_info = matching_adapter.inspect_matching(
                self.matching,
                num_detectors=self.num_detectors,
                num_observables=self.num_observables,
            )
        except MatchingGraphError as exc:
            raise DecoderEngineError(exc.code, str(exc), unsupported=exc.unsupported) from exc

    def decode(self, dets: Any) -> Any:
        decoder_validator.validate_detector_samples(dets, self.num_detectors)
        try:
            prediction = matching_adapter.decode_detectors(self.matching, dets)
        except MatchingGraphError as exc:
            raise DecoderEngineError(exc.code, str(exc), unsupported=exc.unsupported) from exc
        decoder_validator.validate_prediction(prediction, dets.shape[0], self.num_observables)
        return prediction

    def compare(self, dets: Any, actual_observables: Any, *, shot_offset: int = 0,
                batch_index: int = 0) -> dict[str, Any]:
        """Decode syndromes and compare predicted vs actual observable flips.

        Predicted and actual observables are kept separate; a logical failure is
        counted only when the decoder prediction differs from the actual flips.
        """
        prediction = self.decode(dets)
        if actual_observables is None or getattr(actual_observables, "ndim", None) != 2:
            raise DecoderValidationError("observable_dimension_mismatch", "actual observables must be a 2-D array")
        if actual_observables.shape[0] != dets.shape[0] or actual_observables.shape[1] != self.num_observables:
            raise DecoderValidationError(
                "observable_dimension_mismatch",
                f"actual observables shape {actual_observables.shape} does not match "
                f"shots={dets.shape[0]} and observables={self.num_observables}",
            )
        import numpy as np

        mismatch = np.asarray(prediction, dtype=bool) != np.asarray(actual_observables, dtype=bool)
        per_shot_failure = mismatch.any(axis=1)
        rows = []
        for i in range(dets.shape[0]):
            rows.append({
                "shot_index": shot_offset + i,
                "batch": batch_index,
                "actual_observables": "".join("1" if bool(v) else "0" for v in actual_observables[i]),
                "predicted_observables": "".join("1" if bool(v) else "0" for v in prediction[i]),
                "mismatch": bool(per_shot_failure[i]),
                "logical_failure": bool(per_shot_failure[i]),
            })
        return {
            "rows": rows,
            "predicted": prediction,
            "actual": actual_observables,
            "shots": int(dets.shape[0]),
            "logical_failures": int(per_shot_failure.sum()),
            "mismatch_shots": int(per_shot_failure.sum()),
            "observable_mismatch_bits": int(mismatch.sum()),
        }
