//! QEC Experiment Specification (Phase 1) — Rust data contract.
//!
//! Mirrors `schemas/qec_experiment.schema.json` and the Python validator in
//! `qomni/qec/experiment.py`. Golden fixtures in `tests/fixtures/qec/` are
//! shared by both languages.

use serde::{Deserialize, Serialize};
use serde_json::Value;

pub const SCHEMA_VERSION: &str = "1.0.0";

pub const REQUIRED_FIELDS: &[&str] = &[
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
];

pub const STATUSES: &[&str] = &[
    "CREATED", "VALIDATING", "RUNNING", "COMPLETED", "FAILED", "CANCELLED",
    "INCOMPLETE", "UNSUPPORTED",
];

pub const SOURCE_TYPES: &[&str] = &[
    "REAL_SIMULATION", "REAL_HARDWARE", "HEURISTIC", "MOCK", "UNAVAILABLE",
];

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Issue {
    pub code: String,
    pub field: String,
    pub message: String,
    pub severity: String,
}

fn issue(code: &str, field: &str, message: impl Into<String>, severity: &str) -> Issue {
    Issue {
        code: code.to_string(),
        field: field.to_string(),
        message: message.into(),
        severity: severity.to_string(),
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ValidationResult {
    pub valid: bool,
    pub unsupported: bool,
    pub issues: Vec<Issue>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct PhysicalErrorParameters {
    pub p: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct GateErrorParameters {
    pub after_clifford_depolarization: f64,
    pub after_reset_flip_probability: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct MeasurementErrorParameters {
    pub before_measure_flip_probability: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct IdleErrorParameters {
    pub before_round_data_depolarization: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct DecoderConfiguration {
    pub enable_correlations: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct DecompositionConfiguration {
    pub decompose_errors: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ExperimentSpec {
    pub schema_version: String,
    pub experiment_id: String,
    pub experiment_name: String,
    pub experiment_type: String,
    pub creation_time: String,
    pub source_type: String,
    pub backend: String,
    pub random_seed: i64,
    pub circuit_source: String,
    pub circuit_format: String,
    pub code_family: String,
    pub code_distance: i64,
    pub rounds: i64,
    pub detector_count: Option<i64>,
    pub observable_count: Option<i64>,
    pub circuit_hash: Option<String>,
    pub noise_model_id: String,
    pub noise_model_type: String,
    pub physical_error_parameters: PhysicalErrorParameters,
    pub gate_error_parameters: GateErrorParameters,
    pub measurement_error_parameters: MeasurementErrorParameters,
    pub idle_error_parameters: IdleErrorParameters,
    pub unsupported_noise_channels: Vec<String>,
    pub decoder_name: String,
    pub decoder_version: String,
    pub decoder_configuration: DecoderConfiguration,
    pub matching_graph_hash: Option<String>,
    pub decomposition_configuration: DecompositionConfiguration,
    pub requested_shots: i64,
    pub maximum_errors: Option<i64>,
    pub actual_shots: Option<i64>,
    pub actual_errors: Option<i64>,
    pub batch_size: i64,
    pub worker_count: i64,
    pub logical_error_rate: Option<f64>,
    pub confidence_interval: Option<Vec<f64>>,
    pub confidence_level: Option<f64>,
    pub statistical_method: Option<String>,
    pub completion_status: Option<String>,
}

fn probability_ok(value: f64) -> bool {
    value.is_finite() && (0.0..1.0).contains(&value)
}

fn is_hex_sha256(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// Validate a specification document against the shared contract.
pub fn validate_spec_value(value: &Value) -> ValidationResult {
    let mut issues: Vec<Issue> = Vec::new();
    let Some(obj) = value.as_object() else {
        return ValidationResult {
            valid: false,
            unsupported: false,
            issues: vec![issue("invalid_document", "$", "specification must be a JSON object", "error")],
        };
    };

    for field in REQUIRED_FIELDS {
        if !obj.contains_key(*field) {
            issues.push(issue("missing_field", field, "required field is missing", "error"));
        }
    }
    if !issues.is_empty() {
        return ValidationResult { valid: false, unsupported: false, issues };
    }

    if obj.get("schema_version").and_then(Value::as_str) != Some(SCHEMA_VERSION) {
        issues.push(issue(
            "schema_version_incompatible",
            "schema_version",
            format!("expected schema_version {SCHEMA_VERSION}"),
            "unsupported",
        ));
    }

    let spec: ExperimentSpec = match serde_json::from_value(value.clone()) {
        Ok(spec) => spec,
        Err(err) => {
            issues.push(issue("invalid_type", "$", format!("specification does not match schema: {err}"), "error"));
            let unsupported = issues.iter().any(|i| i.severity == "unsupported");
            return ValidationResult { valid: false, unsupported, issues };
        }
    };

    for (field, value) in [
        ("experiment_id", spec.experiment_id.as_str()),
        ("experiment_name", spec.experiment_name.as_str()),
        ("creation_time", spec.creation_time.as_str()),
        ("noise_model_id", spec.noise_model_id.as_str()),
        ("decoder_version", spec.decoder_version.as_str()),
    ] {
        if value.trim().is_empty() {
            issues.push(issue("invalid_value", field, "must be a non-empty string", "error"));
        }
    }

    if !SOURCE_TYPES.contains(&spec.source_type.as_str()) {
        issues.push(issue("invalid_source_type", "source_type", "unsupported source type", "error"));
    } else if spec.source_type != "REAL_SIMULATION" {
        issues.push(issue(
            "unsupported_source_type_for_stim",
            "source_type",
            "Stim backend produces REAL_SIMULATION data only; other source types are rejected",
            "unsupported",
        ));
    }
    if spec.backend != "stim" {
        issues.push(issue("unsupported_backend", "backend", "unsupported backend", "unsupported"));
    }
    if spec.experiment_type != "rotated_surface_code_memory" {
        issues.push(issue(
            "unsupported_experiment_type",
            "experiment_type",
            "unsupported experiment_type",
            "unsupported",
        ));
    }
    if spec.random_seed < 0 {
        issues.push(issue("invalid_seed", "random_seed", "random_seed must be a non-negative integer", "error"));
    }
    if spec.circuit_format != "stim" {
        issues.push(issue("unsupported_circuit_format", "circuit_format", "unsupported circuit_format", "unsupported"));
    }
    if spec.code_family != "rotated_surface_code" {
        issues.push(issue("unsupported_code_family", "code_family", "unsupported code_family", "unsupported"));
    }
    if spec.code_distance < 3 || spec.code_distance % 2 == 0 {
        issues.push(issue("invalid_distance", "code_distance", "code_distance must be an odd integer >= 3", "error"));
    }
    if spec.rounds < 1 {
        issues.push(issue("invalid_rounds", "rounds", "rounds must be an integer >= 1", "error"));
    }
    if let Some(v) = spec.detector_count {
        if v < 1 {
            issues.push(issue("invalid_count", "detector_count", "must be an integer >= 1", "error"));
        }
    }
    if let Some(v) = spec.observable_count {
        if v < 1 {
            issues.push(issue("invalid_count", "observable_count", "must be an integer >= 1", "error"));
        }
    }
    if let Some(hash) = &spec.circuit_hash {
        if !is_hex_sha256(hash) {
            issues.push(issue("invalid_hash", "circuit_hash", "circuit_hash must be a 64-character lowercase hex SHA-256", "error"));
        }
    }
    let source_ok = spec.circuit_source == "builtin:rotated_memory_x"
        || spec.circuit_source == "builtin:rotated_memory_z"
        || spec.circuit_source.starts_with("file:");
    if spec.circuit_source.trim().is_empty() {
        issues.push(issue("invalid_circuit_source", "circuit_source", "circuit_source must be a non-empty string", "error"));
    } else if !source_ok {
        issues.push(issue(
            "unsupported_circuit_source",
            "circuit_source",
            "circuit_source must be a supported builtin circuit or begin with 'file:'",
            "unsupported",
        ));
    }
    if spec.noise_model_type != "circuit_level_depolarizing" {
        issues.push(issue("unsupported_noise_model", "noise_model_type", "unsupported noise_model_type", "unsupported"));
    }
    if !spec.unsupported_noise_channels.is_empty() {
        issues.push(issue(
            "unsupported_noise_channel",
            "unsupported_noise_channels",
            format!("unsupported noise channels requested: {}", spec.unsupported_noise_channels.join(", ")),
            "unsupported",
        ));
    }

    let probs = [
        ("physical_error_parameters.p", spec.physical_error_parameters.p),
        ("gate_error_parameters.after_clifford_depolarization", spec.gate_error_parameters.after_clifford_depolarization),
        ("gate_error_parameters.after_reset_flip_probability", spec.gate_error_parameters.after_reset_flip_probability),
        ("measurement_error_parameters.before_measure_flip_probability", spec.measurement_error_parameters.before_measure_flip_probability),
        ("idle_error_parameters.before_round_data_depolarization", spec.idle_error_parameters.before_round_data_depolarization),
    ];
    let mut probs_valid = true;
    for (field, value) in probs {
        if !probability_ok(value) {
            probs_valid = false;
            issues.push(issue("invalid_probability", field, "probability must be in [0, 1)", "error"));
        }
    }
    if probs_valid {
        let first = probs[0].1;
        if probs.iter().any(|(_, v)| *v != first) {
            issues.push(issue(
                "inconsistent_noise_parameters",
                "physical_error_parameters",
                "all circuit-level noise channels must use the same p",
                "error",
            ));
        }
    }

    if spec.decoder_name != "pymatching" {
        issues.push(issue("unsupported_decoder", "decoder_name", "unsupported decoder", "unsupported"));
    }
    if spec.requested_shots < 1 {
        issues.push(issue("invalid_sampling_parameter", "requested_shots", "must be an integer >= 1", "error"));
    }
    if spec.batch_size < 1 {
        issues.push(issue("invalid_sampling_parameter", "batch_size", "must be an integer >= 1", "error"));
    }
    if spec.worker_count < 1 {
        issues.push(issue("invalid_sampling_parameter", "worker_count", "must be an integer >= 1", "error"));
    }
    if let Some(v) = spec.maximum_errors {
        if v < 1 {
            issues.push(issue("invalid_sampling_parameter", "maximum_errors", "must be null or an integer >= 1", "error"));
        }
    }
    if let Some(v) = spec.detector_count {
        if v < 0 {
            issues.push(issue("invalid_count", "detector_count", "must be >= 1", "error"));
        }
    }
    if spec.completion_status.is_none() {
        issues.push(issue("missing_field", "completion_status", "completion_status must be set", "error"));
    } else if let Some(status) = &spec.completion_status {
        if !STATUSES.contains(&status.as_str()) {
            issues.push(issue("invalid_status", "completion_status", "unknown lifecycle status", "error"));
        }
    }

    let unsupported = issues.iter().any(|i| i.severity == "unsupported");
    ValidationResult { valid: issues.is_empty(), unsupported, issues }
}

pub fn validate_experiment_spec_json(text: &str) -> ValidationResult {
    let value: Value = match serde_json::from_str(text) {
        Ok(v) => v,
        Err(err) => {
            return ValidationResult {
                valid: false,
                unsupported: false,
                issues: vec![issue("invalid_json", "$", format!("invalid JSON: {err}"), "error")],
            };
        }
    };
    validate_spec_value(&value)
}

/// JSON string wrapper used by the C ABI bridge.
pub fn validate_experiment_spec_json_text(text: &str) -> String {
    let result = validate_experiment_spec_json(text);
    serde_json::to_string(&result).unwrap_or_else(|_| {
        "{\"valid\":false,\"unsupported\":false,\"issues\":[{\"code\":\"serialization_failed\",\"field\":\"$\",\"message\":\"could not serialize validation result\",\"severity\":\"error\"}]}".to_string()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const VALID: &str = include_str!("../../../tests/fixtures/qec/valid_experiment.json");
    const INVALID_MISSING_SEED: &str = include_str!("../../../tests/fixtures/qec/invalid_missing_seed.json");
    const INVALID_SCHEMA: &str = include_str!("../../../tests/fixtures/qec/invalid_schema_version.json");
    const INVALID_NOISE: &str = include_str!("../../../tests/fixtures/qec/invalid_noise_probability.json");
    const INVALID_CHANNEL: &str = include_str!("../../../tests/fixtures/qec/invalid_unsupported_channel.json");
    const SCHEMA_TEXT: &str = include_str!("../../../schemas/qec_experiment.schema.json");

    #[test]
    fn valid_fixture_passes() {
        let result = validate_experiment_spec_json(VALID);
        assert!(result.valid, "{:?}", result.issues);
        assert!(!result.unsupported);
    }

    #[test]
    fn valid_fixture_roundtrips_to_typed_spec() {
        let spec: ExperimentSpec = serde_json::from_str(VALID).expect("decode typed spec");
        assert_eq!(spec.schema_version, SCHEMA_VERSION);
        assert_eq!(spec.code_distance, 3);
        let encoded = serde_json::to_string(&spec).expect("encode typed spec");
        let again: ExperimentSpec = serde_json::from_str(&encoded).expect("decode re-encoded");
        assert_eq!(spec, again);
    }

    #[test]
    fn invalid_missing_seed_is_rejected() {
        let result = validate_experiment_spec_json(INVALID_MISSING_SEED);
        assert!(!result.valid);
        assert!(result.issues.iter().any(|i| i.code == "missing_field" && i.field == "random_seed"));
    }

    #[test]
    fn invalid_schema_version_is_unsupported() {
        let result = validate_experiment_spec_json(INVALID_SCHEMA);
        assert!(!result.valid);
        assert!(result.unsupported);
        assert!(result.issues.iter().any(|i| i.code == "schema_version_incompatible"));
    }

    #[test]
    fn invalid_noise_probability_is_rejected() {
        let result = validate_experiment_spec_json(INVALID_NOISE);
        assert!(!result.valid);
        assert!(result.issues.iter().any(|i| i.code == "invalid_probability"));
    }

    #[test]
    fn unsupported_noise_channel_is_unsupported() {
        let result = validate_experiment_spec_json(INVALID_CHANNEL);
        assert!(!result.valid);
        assert!(result.unsupported);
        assert!(result.issues.iter().any(|i| i.code == "unsupported_noise_channel"));
    }

    #[test]
    fn fixture_fields_match_shared_schema_required_list() {
        let schema: Value = serde_json::from_str(SCHEMA_TEXT).expect("parse schema");
        let required: Vec<&str> = schema["required"]
            .as_array()
            .expect("required array")
            .iter()
            .filter_map(Value::as_str)
            .collect();
        assert_eq!(required, REQUIRED_FIELDS);
        assert_eq!(schema["properties"]["schema_version"]["const"], SCHEMA_VERSION);
        let fixture: Value = serde_json::from_str(VALID).expect("parse fixture");
        for field in REQUIRED_FIELDS {
            assert!(fixture.get(*field).is_some(), "fixture missing {field}");
        }
    }
}
