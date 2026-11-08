//! engine_bridge.rs — Bridge to the Q-OMNISCOPE Rust core (qomni_core.dll / .so).
//!
//! This module provides `call_qomni_core`, a thin wrapper that sends a
//! JSON request to the compiled Rust core via the C ABI defined in
//! qomni-bridge/src/lib.rs and returns a JSON response string.
//!
//! # Current state
//!
//! The DLL path is resolved at runtime from the Tauri resource directory.
//! Until the production DLL is bundled, all calls fall back to mock responses
//! so the UI can be developed and tested independently.
//!
//! # TODO: production wiring
//!
//! 1. Add `qomni_core.dll` / `libqomni_core.so` to `src-tauri/binaries/`.
//! 2. Uncomment the `libloading` dependency in Cargo.toml.
//! 3. Replace `mock_response()` with the actual FFI call via `qomni_call`.

// ---------------------------------------------------------------------------
// Mock responses (used until DLL is bundled)
// ---------------------------------------------------------------------------

fn mock_response(op: &str, _payload: &str) -> String {
    match op {
        "version" => r#"{"core":"qomni-core 0.9.0","protocol":2,"threads":8}"#.to_string(),
        "rank" => r#"{
            "op":"rank","objective":"balanced","count":2,"best":"eqsat",
            "candidates":[
                {"label":"eqsat","index":0,"cost":3.2,"gates":4,"t_count":1,"depth":3,"error":null},
                {"label":"pyzx","index":1,"cost":5.1,"gates":6,"t_count":2,"depth":4,"error":null}
            ]}"#.to_string(),
        "lattice_schedule" => r#"{
            "op":"lattice_schedule","total_time_steps":24,"spacetime_volume":288,
            "magic_injections":2,"merges":3,
            "layout":{"rows":2,"cols":4},
            "ops":[
                {"time_step":0,"kind":"CliffordInPlace","qubit":0,"gate":"h"},
                {"time_step":0,"kind":"Merge","a":0,"b":1,"basis":"ZZ"},
                {"time_step":8,"kind":"Split","a":0,"b":1},
                {"time_step":8,"kind":"MagicInject","src":8,"dst":1},
                {"time_step":16,"kind":"MagicInject","src":9,"dst":2}
            ]}"#.to_string(),
        "noise_topology" => r#"{
            "op":"noise_topology","backend_name":"mock",
            "qubits":[
                {"qubit_id":0,"t1_us":120.0,"t2_us":80.0,"readout_error":0.01,"gate_error":0.001,"cx_error":0.005,"frequency_ghz":5.0,"hot":false},
                {"qubit_id":1,"t1_us":40.0,"t2_us":25.0,"readout_error":0.08,"gate_error":0.04,"cx_error":0.09,"frequency_ghz":5.1,"hot":true},
                {"qubit_id":2,"t1_us":110.0,"t2_us":75.0,"readout_error":0.012,"gate_error":0.0015,"cx_error":0.006,"frequency_ghz":4.9,"hot":false},
                {"qubit_id":3,"t1_us":95.0,"t2_us":60.0,"readout_error":0.02,"gate_error":0.002,"cx_error":0.007,"frequency_ghz":5.2,"hot":false}
            ]}"#.to_string(),
        "qec_status" => r#"{
            "op":"qec_status",
            "logical_failure_rate":0.000031,
            "decoding_latency_us":1.4,
            "defect_islands":1,
            "min_sed":3,
            "syndromes":[
                {"x":0,"y":0,"t":4,"type":"Z"},
                {"x":1,"y":0,"t":4,"type":"Z"},
                {"x":2,"y":1,"t":12,"type":"X"}
            ]}"#.to_string(),
        _ => format!(r#"{{"error":"unknown op: {op}"}}"#),
    }
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/// Call the Q-OMNISCOPE Rust core with a given operation and JSON payload.
///
/// Returns a JSON string on success, or an error message on failure.
///
/// # Arguments
/// * `op`      — operation name (e.g. "rank", "lattice_schedule", "version")
/// * `payload` — JSON body (the QASM string or parameter object)
pub fn call_qomni_core(op: &str, payload: &str) -> Result<String, String> {
    // TODO: replace with real FFI call when DLL is bundled.
    // The real implementation would:
    //   1. Load qomni_core.dll from the Tauri resource directory.
    //   2. Call `qomni_call(ptr, len) -> *mut QomniBuf` with the request bytes.
    //   3. Read the response and call `qomni_free`.
    Ok(mock_response(op, payload))
}
