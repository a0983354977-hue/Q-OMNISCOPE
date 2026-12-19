"""Input validation for decoding (Phase 4)."""

from __future__ import annotations

from typing import Any


class DecoderValidationError(ValueError):
    def __init__(self, code: str, message: str, *, unsupported: bool = False):
        self.code = code
        self.unsupported = unsupported
        super().__init__(message)


def validate_decoder_configuration(spec: dict[str, Any]) -> dict[str, Any]:
    if spec.get("decoder_name") != "pymatching":
        raise DecoderValidationError(
            "unsupported_decoder", f"decoder {spec.get('decoder_name')!r} is not supported", unsupported=True
        )
    config = spec.get("decoder_configuration")
    if not isinstance(config, dict) or not isinstance(config.get("enable_correlations"), bool):
        raise DecoderValidationError(
            "invalid_decoder_configuration",
            "decoder_configuration.enable_correlations (bool) is required",
        )
    return config


def validate_detector_samples(dets: Any, num_detectors: int) -> None:
    if dets is None:
        raise DecoderValidationError("invalid_detector_samples", "detector samples are missing")
    if getattr(dets, "ndim", None) != 2:
        raise DecoderValidationError(
            "syndrome_dimension_mismatch", f"detector sample array must be 2-D, got ndim={getattr(dets, 'ndim', None)}"
        )
    if dets.shape[1] != num_detectors:
        raise DecoderValidationError(
            "syndrome_dimension_mismatch",
            f"detector sample has {dets.shape[1]} columns, DEM expects {num_detectors}",
        )
    if str(dets.dtype) != "bool":
        raise DecoderValidationError(
            "invalid_detector_dtype", f"detector samples must have bool dtype, got {dets.dtype}"
        )


def validate_prediction(prediction: Any, shots: int, num_observables: int) -> None:
    if prediction is None or getattr(prediction, "ndim", None) != 2:
        raise DecoderValidationError("observable_dimension_mismatch", "decoder prediction must be a 2-D array")
    if prediction.shape[0] != shots:
        raise DecoderValidationError(
            "observable_dimension_mismatch",
            f"prediction has {prediction.shape[0]} rows, expected {shots} shots",
        )
    if prediction.shape[1] != num_observables:
        raise DecoderValidationError(
            "observable_dimension_mismatch",
            f"prediction has {prediction.shape[1]} observable columns, DEM declares {num_observables}",
        )
