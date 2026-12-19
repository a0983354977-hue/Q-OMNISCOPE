"""Phase 1 — QEC Experiment Specification.

Single data contract shared by Python, Rust and the Tauri Studio report.
Schema: schemas/qec_experiment.schema.json

Rules enforced here:
- No missing required field is filled with a silent default.
- Unsupported values return explicit error codes (UNSUPPORTED where applicable).
- Validation never mutates the input specification.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0.0"
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "qec_experiment.schema.json"

STATUSES = (
    "CREATED",
    "VALIDATING",
    "RUNNING",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
    "INCOMPLETE",
    "UNSUPPORTED",
)
SOURCE_TYPES = (
    "REAL_SIMULATION",
    "REAL_HARDWARE",
    "HEURISTIC",
    "MOCK",
    "UNAVAILABLE",
)

REQUIRED_FIELDS = (
    "schema_version",
    "experiment_id",
    "experiment_name",
    "experiment_type",
    "creation_time",
    "source_type",
    "backend",
    "random_seed",
    "circuit_source",
    "circuit_format",
    "code_family",
    "code_distance",
    "rounds",
    "detector_count",
    "observable_count",
    "circuit_hash",
    "noise_model_id",
    "noise_model_type",
    "physical_error_parameters",
    "gate_error_parameters",
    "measurement_error_parameters",
    "idle_error_parameters",
    "unsupported_noise_channels",
    "decoder_name",
    "decoder_version",
    "decoder_configuration",
    "matching_graph_hash",
    "decomposition_configuration",
    "requested_shots",
    "maximum_errors",
    "actual_shots",
    "actual_errors",
    "batch_size",
    "worker_count",
    "logical_error_rate",
    "confidence_interval",
    "confidence_level",
    "statistical_method",
    "completion_status",
)

# Fields that make up the experiment identity for reproducibility / resume checks.
INPUT_FIELDS = (
    "schema_version",
    "experiment_id",
    "experiment_name",
    "experiment_type",
    "source_type",
    "backend",
    "random_seed",
    "circuit_source",
    "circuit_format",
    "code_family",
    "code_distance",
    "rounds",
    "detector_count",
    "observable_count",
    "circuit_hash",
    "noise_model_id",
    "noise_model_type",
    "physical_error_parameters",
    "gate_error_parameters",
    "measurement_error_parameters",
    "idle_error_parameters",
    "unsupported_noise_channels",
    "decoder_name",
    "decoder_version",
    "decoder_configuration",
    "decomposition_configuration",
    "requested_shots",
    "maximum_errors",
    "batch_size",
    "worker_count",
)

SUPPORTED_EXPERIMENT_TYPES = ("rotated_surface_code_memory",)
SUPPORTED_NOISE_MODEL_TYPES = ("circuit_level_depolarizing",)
SUPPORTED_DECODERS = ("pymatching",)
SUPPORTED_BACKENDS = ("stim",)
SUPPORTED_CIRCUIT_FORMATS = ("stim",)
SUPPORTED_CODE_FAMILIES = ("rotated_surface_code",)
SUPPORTED_CIRCUIT_SOURCES = (
    "builtin:rotated_memory_x",
    "builtin:rotated_memory_z",
)


class SpecValidationError(ValueError):
    """Raised when a specification fails validation."""

    def __init__(self, issues: list[dict[str, Any]]):
        self.issues = issues
        codes = ", ".join(i["code"] for i in issues)
        super().__init__(f"experiment specification validation failed: {codes}")


def _issue(code: str, field: str, message: str, severity: str = "error") -> dict[str, Any]:
    return {"code": code, "field": field, "message": message, "severity": severity}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_probability(issues: list[dict[str, Any]], field: str, value: Any) -> None:
    if not _is_number(value):
        issues.append(_issue("invalid_probability", field, "must be a number in [0, 1)"))
    elif not (0.0 <= float(value) < 1.0):
        issues.append(_issue("invalid_probability", field, f"probability {value} is outside [0, 1)"))


def validate_spec(spec: Any, *, require_circuit_binding: bool = False) -> list[dict[str, Any]]:
    """Return a list of structured validation issues. Empty list means valid."""
    issues: list[dict[str, Any]] = []
    if not isinstance(spec, dict):
        return [_issue("invalid_document", "$", "specification must be a JSON object")]

    for field in REQUIRED_FIELDS:
        if field not in spec:
            issues.append(_issue("missing_field", field, "required field is missing"))

    if issues:
        return issues

    schema_version = spec.get("schema_version")
    if schema_version != SCHEMA_VERSION:
        issues.append(_issue(
            "schema_version_incompatible", "schema_version",
            f"expected schema_version {SCHEMA_VERSION}, got {schema_version!r}",
            severity="unsupported",
        ))

    for field in ("experiment_id", "experiment_name", "creation_time", "noise_model_id", "decoder_version"):
        value = spec.get(field)
        if not isinstance(value, str) or not value.strip():
            issues.append(_issue("invalid_value", field, "must be a non-empty string"))

    source_type = spec.get("source_type")
    if source_type not in SOURCE_TYPES:
        issues.append(_issue("invalid_source_type", "source_type", f"unsupported source type {source_type!r}"))
    elif source_type != "REAL_SIMULATION":
        issues.append(_issue(
            "unsupported_source_type_for_stim", "source_type",
            "Stim backend produces REAL_SIMULATION data only; other source types are rejected",
            severity="unsupported",
        ))

    backend = spec.get("backend")
    if backend not in SUPPORTED_BACKENDS:
        issues.append(_issue("unsupported_backend", "backend", f"unsupported backend {backend!r}", severity="unsupported"))

    experiment_type = spec.get("experiment_type")
    if experiment_type not in SUPPORTED_EXPERIMENT_TYPES:
        issues.append(_issue(
            "unsupported_experiment_type", "experiment_type",
            f"unsupported experiment_type {experiment_type!r}", severity="unsupported",
        ))

    if isinstance(spec.get("random_seed"), bool) or not isinstance(spec.get("random_seed"), int) or spec["random_seed"] < 0:
        issues.append(_issue("invalid_seed", "random_seed", "random_seed must be a non-negative integer"))

    circuit_format = spec.get("circuit_format")
    if circuit_format not in SUPPORTED_CIRCUIT_FORMATS:
        issues.append(_issue("unsupported_circuit_format", "circuit_format", f"unsupported circuit_format {circuit_format!r}", severity="unsupported"))

    code_family = spec.get("code_family")
    if code_family not in SUPPORTED_CODE_FAMILIES:
        issues.append(_issue("unsupported_code_family", "code_family", f"unsupported code_family {code_family!r}", severity="unsupported"))

    distance = spec.get("code_distance")
    if isinstance(distance, bool) or not isinstance(distance, int) or distance < 3 or distance % 2 == 0:
        issues.append(_issue("invalid_distance", "code_distance", "code_distance must be an odd integer >= 3"))

    rounds = spec.get("rounds")
    if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 1:
        issues.append(_issue("invalid_rounds", "rounds", "rounds must be an integer >= 1"))

    for field in ("detector_count", "observable_count"):
        value = spec.get(field)
        if value is None:
            if require_circuit_binding:
                issues.append(_issue("missing_field", field, "circuit binding requires a concrete count"))
        elif isinstance(value, bool) or not isinstance(value, int) or value < 1:
            issues.append(_issue("invalid_count", field, "must be an integer >= 1"))

    circuit_hash = spec.get("circuit_hash")
    if circuit_hash is None:
        if require_circuit_binding:
            issues.append(_issue("missing_field", "circuit_hash", "circuit binding requires a hash"))
    elif not isinstance(circuit_hash, str) or len(circuit_hash) != 64 or any(c not in "0123456789abcdef" for c in circuit_hash):
        issues.append(_issue("invalid_hash", "circuit_hash", "circuit_hash must be a 64-character lowercase hex SHA-256"))

    circuit_source = spec.get("circuit_source")
    if not isinstance(circuit_source, str) or not circuit_source.strip():
        issues.append(_issue("invalid_circuit_source", "circuit_source", "circuit_source must be a non-empty string"))
    elif circuit_source not in SUPPORTED_CIRCUIT_SOURCES and not circuit_source.startswith("file:"):
        issues.append(_issue(
            "unsupported_circuit_source", "circuit_source",
            "circuit_source must be a supported builtin circuit or begin with 'file:'",
            severity="unsupported",
        ))

    noise_type = spec.get("noise_model_type")
    if noise_type not in SUPPORTED_NOISE_MODEL_TYPES:
        issues.append(_issue("unsupported_noise_model", "noise_model_type", f"unsupported noise_model_type {noise_type!r}", severity="unsupported"))

    channels = spec.get("unsupported_noise_channels")
    if not isinstance(channels, list) or not all(isinstance(c, str) for c in channels):
        issues.append(_issue("invalid_noise_channels", "unsupported_noise_channels", "must be a list of strings"))
    elif channels:
        issues.append(_issue(
            "unsupported_noise_channel", "unsupported_noise_channels",
            f"unsupported noise channels requested: {', '.join(channels)}",
            severity="unsupported",
        ))

    def check_param_map(field: str, required_keys: tuple[str, ...], extra: tuple[str, ...] = ()) -> None:
        value = spec.get(field)
        if not isinstance(value, dict):
            issues.append(_issue("invalid_parameters", field, "must be an object"))
            return
        for key in required_keys:
            if key not in value:
                issues.append(_issue("missing_parameter", f"{field}.{key}", "required noise parameter is missing"))
            else:
                _check_probability(issues, f"{field}.{key}", value[key])
        for key in value:
            if key not in required_keys and key not in extra:
                issues.append(_issue("unsupported_noise_parameter", f"{field}.{key}", "noise parameter is not supported", severity="unsupported"))

    check_param_map("physical_error_parameters", ("p",))
    check_param_map("gate_error_parameters", ("after_clifford_depolarization", "after_reset_flip_probability"))
    check_param_map("measurement_error_parameters", ("before_measure_flip_probability",))
    check_param_map("idle_error_parameters", ("before_round_data_depolarization",))

    # Consistency of symmetric circuit-level noise (no silent mismatch between fields).
    if not any(i["field"].startswith(("physical_error_parameters", "gate_error_parameters", "measurement_error_parameters", "idle_error_parameters")) for i in issues):
        values = [
            float(spec["physical_error_parameters"]["p"]),
            float(spec["gate_error_parameters"]["after_clifford_depolarization"]),
            float(spec["gate_error_parameters"]["after_reset_flip_probability"]),
            float(spec["measurement_error_parameters"]["before_measure_flip_probability"]),
            float(spec["idle_error_parameters"]["before_round_data_depolarization"]),
        ]
        if any(v != values[0] for v in values[1:]):
            issues.append(_issue("inconsistent_noise_parameters", "physical_error_parameters",
                                 "all circuit-level noise channels must use the same p"))

    decoder_name = spec.get("decoder_name")
    if decoder_name not in SUPPORTED_DECODERS:
        issues.append(_issue("unsupported_decoder", "decoder_name", f"unsupported decoder {decoder_name!r}", severity="unsupported"))

    decoder_config = spec.get("decoder_configuration")
    if not isinstance(decoder_config, dict) or not isinstance(decoder_config.get("enable_correlations"), bool):
        issues.append(_issue("invalid_decoder_configuration", "decoder_configuration",
                             "decoder_configuration.enable_correlations (bool) is required"))
    elif set(decoder_config) - {"enable_correlations"}:
        issues.append(_issue("unsupported_decoder_option", "decoder_configuration",
                             "unknown decoder configuration option", severity="unsupported"))

    decomposition = spec.get("decomposition_configuration")
    if not isinstance(decomposition, dict) or not isinstance(decomposition.get("decompose_errors"), bool):
        issues.append(_issue("invalid_decomposition_configuration", "decomposition_configuration",
                             "decomposition_configuration.decompose_errors (bool) is required"))
    elif set(decomposition) - {"decompose_errors"}:
        issues.append(_issue("unsupported_decomposition_option", "decomposition_configuration",
                             "unknown decomposition configuration option", severity="unsupported"))

    for field, minimum in (("requested_shots", 1), ("batch_size", 1), ("worker_count", 1)):
        value = spec.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            issues.append(_issue("invalid_sampling_parameter", field, f"must be an integer >= {minimum}"))

    max_errors = spec.get("maximum_errors")
    if max_errors is not None and (isinstance(max_errors, bool) or not isinstance(max_errors, int) or max_errors < 1):
        issues.append(_issue("invalid_sampling_parameter", "maximum_errors", "must be null or an integer >= 1"))

    for field in ("actual_shots", "actual_errors", "logical_error_rate", "confidence_interval",
                  "confidence_level", "statistical_method"):
        pass  # result fields are filled by the runner; null is allowed before completion

    status = spec.get("completion_status")
    if status is None:
        issues.append(_issue("missing_field", "completion_status", "completion_status must be set"))
    elif status not in STATUSES:
        issues.append(_issue("invalid_status", "completion_status", f"unknown lifecycle status {status!r}"))

    return issues


def has_unsupported(issues: list[dict[str, Any]]) -> bool:
    return any(i.get("severity") == "unsupported" for i in issues)


def assert_valid(spec: Any, *, require_circuit_binding: bool = False) -> None:
    issues = validate_spec(spec, require_circuit_binding=require_circuit_binding)
    if issues:
        raise SpecValidationError(issues)


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def spec_fingerprint(spec: dict[str, Any]) -> str:
    """Hash of all experiment input fields (used to check resume consistency)."""
    return sha256_text(canonical_json({field: spec.get(field) for field in INPUT_FIELDS}))


def load_spec_file(path: str | Path) -> dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SpecValidationError([_issue("invalid_json", "$", f"invalid JSON: {exc}")]) from exc
    if not isinstance(data, dict):
        raise SpecValidationError([_issue("invalid_document", "$", "specification must be a JSON object")])
    return data


def create_experiment_spec(
    *,
    experiment_id: str,
    experiment_name: str,
    basis: str,
    distance: int,
    rounds: int,
    p: float,
    requested_shots: int,
    maximum_errors: int | None,
    batch_size: int,
    worker_count: int,
    random_seed: int,
    inspection_only: bool = False,
) -> dict[str, Any]:
    """Build a schema-complete specification for a builtin rotated surface code.

    All parameters are explicit; detector/observable counts and circuit hash are
    derived from the actual Stim circuit, not guessed.
    """
    if basis not in ("x", "z"):
        raise SpecValidationError([_issue("invalid_basis", "circuit_source", "basis must be 'x' or 'z'")])

    from . import stim_builder  # local import to avoid cycle

    circuit_source = f"builtin:rotated_memory_{basis}"
    noise = {
        "noise_model_id": f"circuit_level_depolarizing_p_{p}",
        "noise_model_type": "circuit_level_depolarizing",
        "physical_error_parameters": {"p": p},
        "gate_error_parameters": {
            "after_clifford_depolarization": p,
            "after_reset_flip_probability": p,
        },
        "measurement_error_parameters": {"before_measure_flip_probability": p},
        "idle_error_parameters": {"before_round_data_depolarization": p},
        "unsupported_noise_channels": [],
    }
    try:
        import pymatching
        decoder_version = pymatching.__version__
    except Exception:
        decoder_version = "unavailable"

    spec: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "experiment_id": experiment_id,
        "experiment_name": experiment_name,
        "experiment_type": "rotated_surface_code_memory",
        "creation_time": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "source_type": "REAL_SIMULATION",
        "backend": "stim",
        "random_seed": random_seed,
        "circuit_source": circuit_source,
        "circuit_format": "stim",
        "code_family": "rotated_surface_code",
        "code_distance": distance,
        "rounds": rounds,
        "detector_count": None,
        "observable_count": None,
        "circuit_hash": None,
        **noise,
        "decoder_name": "pymatching",
        "decoder_version": decoder_version,
        "decoder_configuration": {"enable_correlations": False},
        "matching_graph_hash": None,
        "decomposition_configuration": {"decompose_errors": True},
        "requested_shots": requested_shots,
        "maximum_errors": maximum_errors,
        "actual_shots": None,
        "actual_errors": None,
        "batch_size": batch_size,
        "worker_count": worker_count,
        "logical_error_rate": None,
        "confidence_interval": None,
        "confidence_level": None,
        "statistical_method": None,
        "completion_status": "CREATED",
    }

    issues = validate_spec(spec)
    if issues:
        raise SpecValidationError(issues)

    if not inspection_only:
        circuit, sha = stim_builder.build_circuit_with_hash(spec)
        spec["detector_count"] = circuit.num_detectors
        spec["observable_count"] = circuit.num_observables
        spec["circuit_hash"] = sha
    return spec


def write_experiment_json(path: Path, spec: dict[str, Any]) -> None:
    path.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
