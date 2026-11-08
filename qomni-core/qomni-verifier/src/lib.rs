//! qomni-verifier — Lean 4 proof checker for Engine 06.
//!
//! Locates a `lean` executable (LEAN_BIN env, PATH, or `.tools`), runs
//! it on a `.lean` proof file, and reports the kernel verdict. The
//! checker never trusts the file's claims: only Lean's own exit status
//! and diagnostics count.

use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

pub const DEFAULT_TIMEOUT_MS: u64 = 120_000;

/// Candidate lean executables, in priority order.
fn lean_candidates() -> Vec<PathBuf> {
    let mut out = Vec::new();
    if let Ok(p) = std::env::var("LEAN_BIN") {
        out.push(PathBuf::from(p));
    }
    out.push(PathBuf::from("lean"));
    // Local toolchain drop: .tools/lean*/bin/lean.exe next to the repo.
    if let Ok(cwd) = std::env::current_dir() {
        for entry in [".tools", "..\\.tools", "..\\..\\.tools"] {
            let base = cwd.join(entry);
            if let Ok(rd) = std::fs::read_dir(&base) {
                for e in rd.flatten() {
                    let cand = e.path().join("bin").join("lean.exe");
                    if cand.exists() {
                        out.push(cand);
                    }
                }
            }
        }
    }
    out
}

/// Path to a working lean executable, if any.
pub fn find_lean() -> Option<PathBuf> {
    lean_candidates().into_iter().find(|p| {
        Command::new(p)
            .arg("--version")
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .status()
            .map(|s| s.success())
            .unwrap_or(false)
    })
}

/// Run `lean <file>`; returns (ok, diagnostics tail).
/// The child is killed if it exceeds `timeout_ms`.
pub fn check_file(path: &Path, timeout_ms: u64) -> Result<(bool, String), String> {
    let lean = find_lean().ok_or_else(|| "lean executable not found".to_string())?;
    let file = path.to_string_lossy().to_string();
    let mut child = Command::new(&lean)
        .arg(&file)
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .map_err(|e| format!("spawn lean: {e}"))?;

    let deadline = std::time::Instant::now() + Duration::from_millis(timeout_ms);
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break s,
            Ok(None) => {
                if std::time::Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(format!("lean check timed out after {timeout_ms}ms"));
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(e) => return Err(format!("wait lean: {e}")),
        }
    };
    let mut out = child.wait_with_output().map_err(|e| format!("lean output: {e}"))?;
    let _ = &mut out;
    // wait_with_output after try_wait reaped status: output pipes still
    // hold the child's buffered stdout/stderr.
    let mut diag = String::from_utf8_lossy(&out.stderr).to_string();
    diag.push_str(&String::from_utf8_lossy(&out.stdout));
    let tail: Vec<&str> = diag.lines().rev().take(12).collect();
    Ok((status.success(), tail.into_iter().rev().collect::<Vec<_>>().join("\n")))
}
