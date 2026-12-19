//! engine_bridge.rs — Bridge to the Q-OMNISCOPE Rust core (qomni_core.dll / .so).
//!
//! Current state: the production core library is not bundled with the Studio
//! build, so every call returns an explicit UNAVAILABLE error. No mock data is
//! returned; the UI must show the failure instead of fabricated numbers.

/// Call the Q-OMNISCOPE Rust core with an operation name and JSON payload.
///
/// Until the real `qomni_core` library is bundled and loaded through FFI, this
/// returns a structured error. It never fabricates a successful response.
pub fn call_qomni_core(op: &str, _payload: &str) -> Result<String, String> {
    Err(format!(
        "UNAVAILABLE: qomni_core library is not bundled; operation '{op}' was not executed"
    ))
}
