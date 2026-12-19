//! commands.rs — Tauri IPC commands exposed to the React frontend.
//!
//! Each function is annotated with `#[tauri::command]` and registered in
//! `main.rs`.  The frontend calls these via `invoke("command_name", args)`.
//!
//! All commands return `Result<serde_json::Value, String>` so the frontend
//! receives either a parsed JSON object or an error string.

use serde_json::Value;
use crate::engine_bridge::call_qomni_core;
use std::{fs, path::PathBuf};

fn read_run_report(path: &std::path::Path) -> Result<Option<Value>, String> {
    let content = match fs::read_to_string(path) {
        Ok(content) => content,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => {
            return Err(format!("could not read {}: {error}", path.display()));
        }
    };
    serde_json::from_str(&content)
        .map(Some)
        .map_err(|error| format!("invalid run report at {}: {error}", path.display()))
}

fn latest_run_path() -> Result<PathBuf, String> {
    let local_app_data = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .or_else(|| {
            std::env::var_os("USERPROFILE")
                .map(|profile| PathBuf::from(profile).join("AppData").join("Local"))
        })
        .ok_or_else(|| "could not determine the current user's local app data directory".to_string())?;
    Ok(local_app_data.join("Q-OMNISCOPE").join("latest-run.json"))
}

/// Read the most recent report written by the Q-OMNISCOPE terminal launcher.
#[tauri::command]
pub fn get_latest_run() -> Result<Option<Value>, String> {
    let path = latest_run_path()?;
    read_run_report(&path)
}

fn latest_qec_report_path() -> Result<PathBuf, String> {
    let local_app_data = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .or_else(|| {
            std::env::var_os("USERPROFILE")
                .map(|profile| PathBuf::from(profile).join("AppData").join("Local"))
        })
        .ok_or_else(|| "could not determine the current user's local app data directory".to_string())?;
    Ok(local_app_data.join("Q-OMNISCOPE").join("latest-qec-report.json"))
}

/// Read the most recent real QEC experiment report written by the QEC pipeline.
///
/// Returns `Ok(None)` when no report exists; the UI shows an empty state with
/// the reason instead of any default or mock numbers.
#[tauri::command]
pub fn get_latest_qec_report() -> Result<Option<Value>, String> {
    let path = latest_qec_report_path()?;
    read_run_report(&path)
}

#[cfg(test)]
mod tests {
    use super::read_run_report;
    use std::{fs, path::PathBuf, time::{SystemTime, UNIX_EPOCH}};

    fn test_file() -> PathBuf {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("system clock")
            .as_nanos();
        std::env::temp_dir().join(format!("qomniscope-run-report-{nonce}.json"))
    }

    #[test]
    fn missing_report_is_not_an_error() {
        let path = test_file();
        assert!(read_run_report(&path).expect("missing report").is_none());
    }

    #[test]
    fn reads_latest_qec_report_json() {
        let path = test_file();
        fs::write(&path, r#"{"status":"COMPLETED","source_type":"REAL_SIMULATION"}"#)
            .expect("write fixture");
        let result = read_run_report(&path).expect("parse report").expect("report");
        assert_eq!(result["source_type"], "REAL_SIMULATION");
        fs::remove_file(path).expect("remove fixture");
    }

    #[test]
    fn reads_latest_run_json() {
        let path = test_file();
        fs::write(&path, r#"{"console_output":"verified"}"#).expect("write fixture");
        let result = read_run_report(&path).expect("parse report").expect("report");
        assert_eq!(result["console_output"], "verified");
        fs::remove_file(path).expect("remove fixture");
    }
}

/// Return the Rust core version and capabilities.
#[tauri::command]
pub fn get_version() -> Result<Value, String> {
    let json = call_qomni_core("version", "")?;
    serde_json::from_str(&json).map_err(|e| e.to_string())
}

/// Compile a QASM circuit: rank candidates and return the best one.
///
/// # Arguments
/// * `qasm`      — OpenQASM 2.0 source string
/// * `objective` — "gate" | "tcount" | "depth" | "balanced"
#[tauri::command]
pub fn compile_circuit(qasm: String, objective: String) -> Result<Value, String> {
    let payload = serde_json::json!({
        "op": "rank",
        "objective": objective,
        "qasm": qasm
    })
    .to_string();
    let json = call_qomni_core("rank", &payload)?;
    serde_json::from_str(&json).map_err(|e| e.to_string())
}

/// Get the lattice surgery schedule for a compiled QASM circuit.
///
/// # Arguments
/// * `qasm`         — OpenQASM 2.0 source
/// * `layout_style` — "row_major" | "checkerboard"
#[tauri::command]
pub fn get_lattice_schedule(qasm: String, layout_style: String) -> Result<Value, String> {
    let payload = serde_json::json!({
        "qasm": qasm,
        "layout_style": layout_style
    })
    .to_string();
    let json = call_qomni_core("lattice_schedule", &payload)?;
    serde_json::from_str(&json).map_err(|e| e.to_string())
}

/// Return all optimisation candidates for a QASM circuit (for the arena view).
///
/// # Arguments
/// * `qasm`      — OpenQASM 2.0 source
/// * `objective` — cost objective
#[tauri::command]
pub fn get_candidates(qasm: String, objective: String) -> Result<Value, String> {
    compile_circuit(qasm, objective)
}

/// Get the live hardware noise topology.
///
/// # Arguments
/// * `backend` — backend name (e.g. "ibm_sherbrooke", "mock")
#[tauri::command]
pub fn get_noise_topology(backend: String) -> Result<Value, String> {
    let json = call_qomni_core("noise_topology", &backend)?;
    serde_json::from_str(&json).map_err(|e| e.to_string())
}

/// Get the QEC closed-loop status for a compiled schedule.
///
/// # Arguments
/// * `qasm`   — OpenQASM 2.0 source
/// * `p_phys` — physical error rate (0.0–1.0)
#[tauri::command]
pub fn get_qec_status(qasm: String, p_phys: f64) -> Result<Value, String> {
    let payload = serde_json::json!({
        "qasm": qasm,
        "p_phys": p_phys
    })
    .to_string();
    let json = call_qomni_core("qec_status", &payload)?;
    serde_json::from_str(&json).map_err(|e| e.to_string())
}
