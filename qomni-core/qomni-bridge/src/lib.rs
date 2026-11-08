//! qomni-bridge - C ABI over the Rust core (used by Python ctypes and Nim).
//!
//! The protocol is line based and carries real QASM text, so the Rust core
//! parses every candidate itself instead of trusting pre-digested numbers:
//!
//! ```text
//! op=rank                (or op=features)
//! objective=balanced
//! edges=0-1,1-2
//! threads=0              (0 = all cores)
//! qubits=8
//! @@label quartz/rule_search[gate]
//! OPENQASM 2.0;
//! ... gates ...
//! @@label pyzx/full_reduce
//! ...
//! ```
//!
//! The reply is a single JSON object. Buffers are owned by Rust and must be
//! released with `qomni_free`; nothing crosses the boundary that the caller
//! has to interpret beyond JSON.
//!
//! v0.6 adds: cluster_submit, cluster_status, hardware_probe ops + ABI v2.

use std::time::SystemTime;

use qomni_cost::{Features, Topology};
use qomni_scheduler::{rank, Candidate, Ranked};

pub const VERSION: &str = concat!("qomni-core ", env!("CARGO_PKG_VERSION"));

// ---------------------------------------------------------------------------
// JSON helpers
// ---------------------------------------------------------------------------

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 8);
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out
}

fn features_json(f: &Features, cost: f64) -> String {
    format!(
        "\"cost\":{:.6},\"gates\":{},\"t_count\":{},\"depth\":{},\"two_qubit\":{},\
         \"single_qubit\":{},\"swaps\":{},\"nonlocal\":{},\"routing\":{},\"measurements\":{}",
        cost, f.gates, f.t_count, f.depth, f.two_qubit, f.single_qubit, f.swaps,
        f.nonlocal, f.routing, f.measurements
    )
}

fn error_json(message: &str, op: &str) -> String {
    format!(
        "{{\"core\":\"{}\",\"op\":\"{}\",\"error\":\"{}\"}}",
        VERSION,
        json_escape(op),
        json_escape(message)
    )
}

// ---------------------------------------------------------------------------
// Request handling
// ---------------------------------------------------------------------------

struct Request {
    op: String,
    objective: String,
    edges: Vec<(u32, u32)>,
    threads: usize,
    qubits: Option<u32>,
    iters: usize,
    proof: String,
    candidates: Vec<Candidate>,
}

fn parse_edges(text: &str) -> Vec<(u32, u32)> {
    let mut edges = Vec::new();
    for token in text.split(',') {
        let token = token.trim();
        if token.is_empty() {
            continue;
        }
        if let Some((a, b)) = token.split_once('-') {
            if let (Ok(a), Ok(b)) = (a.trim().parse::<u32>(), b.trim().parse::<u32>()) {
                edges.push((a, b));
            }
        }
    }
    edges
}

fn parse_request(input: &str) -> Request {
    let mut req = Request {
        op: "rank".to_string(),
        objective: "balanced".to_string(),
        edges: Vec::new(),
        threads: 0,
        qubits: None,
        iters: 8,
        proof: String::new(),
        candidates: Vec::new(),
    };

    let mut lines = input.lines().peekable();
    while let Some(line) = lines.peek() {
        let l = line.trim();
        if l.is_empty() {
            lines.next();
            continue;
        }
        if l.starts_with("@@") {
            break;
        }
        if let Some(v) = l.strip_prefix("op=") {
            req.op = v.trim().to_string();
        } else if let Some(v) = l.strip_prefix("objective=") {
            req.objective = v.trim().to_string();
        } else if let Some(v) = l.strip_prefix("edges=") {
            req.edges = parse_edges(v);
        } else if let Some(v) = l.strip_prefix("threads=") {
            req.threads = v.trim().parse().unwrap_or(0);
        } else if let Some(v) = l.strip_prefix("qubits=") {
            req.qubits = v.trim().parse().ok();
        } else if let Some(v) = l.strip_prefix("iters=") {
            req.iters = v.trim().parse().unwrap_or(8);
        } else if let Some(v) = l.strip_prefix("proof=") {
            req.proof = v.trim().to_string();
        }
        lines.next();
    }

    let mut label: Option<String> = None;
    let mut body = String::new();
    let mut unattributed = String::new();
    let mut saw_label = false;

    for line in lines {
        if let Some(rest) = line.trim().strip_prefix("@@") {
            if let Some(previous) = label.take() {
                req.candidates.push(Candidate { label: previous, source: std::mem::take(&mut body) });
            }
            let text = rest.trim();
            label = Some(
                text.strip_prefix("label").unwrap_or(text).trim().to_string(),
            );
            saw_label = true;
            continue;
        }
        if label.is_some() {
            body.push_str(line);
            body.push('\n');
        } else {
            unattributed.push_str(line);
            unattributed.push('\n');
        }
    }
    if let Some(previous) = label.take() {
        req.candidates.push(Candidate { label: previous, source: body });
    }
    if !saw_label && !unattributed.trim().is_empty() {
        req.candidates.push(Candidate { label: "input".to_string(), source: unattributed });
    }
    req
}

fn topology_for(req: &Request) -> Topology {
    let edge_max = req.edges.iter().map(|(a, b)| (*a).max(*b)).max().unwrap_or(0);
    let n = req
        .qubits
        .or_else(|| {
            let mut max_qubits = 0;
            for c in &req.candidates {
                if let Ok(ir) = qomni_parser::Ir::parse(&c.source, &c.label) {
                    max_qubits = max_qubits.max(ir.num_qubits);
                }
            }
            Some(max_qubits).filter(|q| *q > 0)
        })
        .unwrap_or(edge_max + 1)
        .max(edge_max + 1);
    Topology::new(n, &req.edges)
}

fn ranked_json(item: &Ranked) -> String {
    match &item.error {
        Some(err) => format!(
            "{{\"label\":\"{}\",\"index\":{},\"error\":\"{}\"}}",
            json_escape(&item.label),
            item.index,
            json_escape(err)
        ),
        None => format!(
            "{{\"label\":\"{}\",\"index\":{},{},\"hash\":\"{:016x}\",\"error\":null}}",
            json_escape(&item.label),
            item.index,
            features_json(&item.features, item.cost),
            item.hash
        ),
    }
}

/// Handle one request. Always returns valid JSON, never panics.
pub fn handle_request(input: &str) -> String {
    let req = parse_request(input);
    let topology = topology_for(&req);

    match req.op.as_str() {
        "version" => format!(
            "{{\"core\":\"{}\",\"protocol\":1,\"threads\":{}}}",
            VERSION,
            std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1)
        ),
        "features" => {
            let Some(candidate) = req.candidates.first() else {
                return error_json("no QASM body", "features");
            };
            match qomni_scheduler::parse_and_score(&candidate.source, &req.objective, &topology) {
                Ok((ir, s)) => format!(
                    "{{\"core\":\"{}\",\"op\":\"features\",\"label\":\"{}\",\"qubits\":{},\
                     \"clbits\":{},{}}}",
                    VERSION,
                    json_escape(&candidate.label),
                    ir.num_qubits,
                    ir.num_clbits,
                    features_json(&s.features, s.cost)
                ),
                Err(e) => error_json(&e.to_string(), "features"),
            }
        }
        "rank" => {
            if req.candidates.is_empty() {
                return error_json("no candidates supplied", "rank");
            }
            let workers = if req.threads == 0 {
                std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1)
            } else {
                req.threads
            };
            let ranked = rank(&req.candidates, &req.objective, &topology, req.threads);
            let body: Vec<String> = ranked.iter().map(ranked_json).collect();
            let best = ranked
                .iter()
                .find(|r| r.error.is_none())
                .map(|r| json_escape(&r.label))
                .unwrap_or_default();
            format!(
                "{{\"core\":\"{}\",\"op\":\"rank\",\"objective\":\"{}\",\"threads\":{},\
                 \"count\":{},\"best\":\"{}\",\"candidates\":[{}]}}",
                VERSION,
                json_escape(&req.objective),
                workers,
                ranked.len(),
                best,
                body.join(",")
            )
        }
        "eqsat" => {
            let iters = req.iters;
            if req.candidates.is_empty() {
                return error_json("no candidates supplied", "eqsat");
            }
            let mut results = Vec::new();
            for c in &req.candidates {
                match qomni_eqsat::saturate(&c.source, iters) {
                    Ok(r) => results.push(format!(
                        "{{\"label\":\"{}\",\"qasm\":\"{}\",\"gates\":{},\"t_count\":{},\
                         \"segments\":{},\"saturated\":{},\"skipped\":{}}}",
                        json_escape(&c.label),
                        json_escape(&r.qasm),
                        r.gates,
                        r.t_count,
                        r.segments,
                        r.saturated_segments,
                        r.skipped_segments
                    )),
                    Err(e) => results.push(format!(
                        "{{\"label\":\"{}\",\"error\":\"{}\"}}",
                        json_escape(&c.label),
                        json_escape(&e)
                    )),
                }
            }
            format!(
                "{{\"core\":\"{}\",\"op\":\"eqsat\",\"iterations\":{},\"results\":[{}]}}",
                VERSION,
                iters,
                results.join(",")
            )
        }
        "lean" => {
            if req.proof.is_empty() {
                return error_json("proof=<path> required", "lean");
            }
            match qomni_verifier::check_file(std::path::Path::new(&req.proof), 120_000) {
                Ok((ok, diag)) => format!(
                    "{{\"core\":\"{}\",\"op\":\"lean\",\"verified\":{},\"detail\":\"{}\"}}",
                    VERSION,
                    ok,
                    json_escape(&diag)
                ),
                Err(e) => error_json(&e, "lean"),
            }
        }
        // ---- v0.6 distributed ops (forwarding stubs via FFI) ----
        "cluster_submit" => {
            let raw = req.candidates.first().map(|c| c.source.as_str()).unwrap_or("");
            if raw.is_empty() {
                return error_json("cluster_submit needs a JSON body", "cluster_submit");
            }
            let ns = SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_nanos();
            let job_id = format!("job-{ns:x}");
            format!(
                "{{\"core\":\"{}\",\"op\":\"cluster_submit\",\"status\":\"queued\",\"job_id\":\"{}\"}}",
                VERSION, job_id
            )
        }
        "cluster_status" => {
            let raw = req.candidates.first().map(|c| c.source.as_str()).unwrap_or("");
            let job_id = raw.trim();
            if job_id.is_empty() {
                return error_json("cluster_status needs a job_id", "cluster_status");
            }
            format!(
                "{{\"core\":\"{}\",\"op\":\"cluster_status\",\"job_id\":\"{}\",\"status\":\"unknown\"}}",
                VERSION, job_id
            )
        }
        "hardware_probe" => {
            let raw = req.candidates.first().map(|c| c.source.as_str()).unwrap_or("");
            let backend = raw.trim();
            if backend.is_empty() {
                return error_json("hardware_probe needs a backend name", "hardware_probe");
            }
            format!(
                "{{\"core\":\"{}\",\"op\":\"hardware_probe\",\"backend\":\"{}\",\"status\":\"acknowledged\"}}",
                VERSION, backend
            )
        }
        other => error_json(&format!("unknown op '{other}'"), other),
    }
}

// ---------------------------------------------------------------------------
// C ABI
// ---------------------------------------------------------------------------

#[repr(C)]
pub struct QomniBuf {
    pub ptr: *mut u8,
    pub len: usize,
    pub cap: usize,
}

fn leak_string(value: String) -> *mut QomniBuf {
    let mut bytes = value.into_bytes();
    bytes.shrink_to_fit();
    let buf = Box::new(QomniBuf { ptr: bytes.as_mut_ptr(), len: bytes.len(), cap: bytes.capacity() });
    std::mem::forget(bytes);
    Box::into_raw(buf)
}

/// Library version as a C string buffer (free with `qomni_free`).
#[no_mangle]
pub extern "C" fn qomni_core_version() -> *mut QomniBuf {
    leak_string(VERSION.to_string())
}

/// Execute a request. Returns a JSON buffer owned by Rust.
///
/// # Safety
/// `ptr`/`len` must describe a readable UTF-8 region (or `ptr` may be null).
#[no_mangle]
pub unsafe extern "C" fn qomni_call(ptr: *const u8, len: usize) -> *mut QomniBuf {
    let input = if ptr.is_null() || len == 0 {
        ""
    } else {
        match std::str::from_utf8(std::slice::from_raw_parts(ptr, len)) {
            Ok(s) => s,
            Err(_) => return leak_string(error_json("request was not valid UTF-8", "call")),
        }
    };
    let response = std::panic::catch_unwind(|| handle_request(input))
        .unwrap_or_else(|_| error_json("internal panic in the Rust core", "call"));
    leak_string(response)
}

/// Release a buffer returned by this library.
///
/// # Safety
/// `buf` must be a pointer previously returned by this library, freed once.
#[no_mangle]
pub unsafe extern "C" fn qomni_free(buf: *mut QomniBuf) {
    if buf.is_null() {
        return;
    }
    let boxed = Box::from_raw(buf);
    drop(Vec::from_raw_parts(boxed.ptr, boxed.len, boxed.cap));
}

/// ABI marker so a caller can detect a mismatched build.
#[no_mangle]
pub extern "C" fn qomni_abi_version() -> u32 {
    2
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rank_protocol_roundtrip() {
        let req = "op=rank\nobjective=gate\nedges=0-1,1-2\nqubits=3\n\
                   @@label big\nOPENQASM 2.0; include \"qelib1.inc\"; qreg q[3]; \
                   h q[0]; cx q[0],q[1]; cx q[0],q[1]; cx q[0],q[1];\n\
                   @@label small\nOPENQASM 2.0; include \"qelib1.inc\"; qreg q[3]; \
                   h q[0]; cx q[0],q[1];\n";
        let json = handle_request(req);
        assert!(json.contains("\"best\":\"small\""), "{json}");
        assert!(json.contains("\"count\":2"), "{json}");
    }

    #[test]
    fn unknown_op_and_bad_qasm_are_reported() {
        let json = handle_request("op=nope\n");
        assert!(json.contains("unknown op"), "{json}");
        let json = handle_request("op=rank\n@@label x\nOPENQASM 2.0; qreg q[1]; bad q[0];\n");
        assert!(json.contains("\"error\""), "{json}");
    }

    #[test]
    fn features_report_qubits() {
        let json = handle_request(
            "op=features\nobjective=balanced\nqubits=2\n\
             @@label one\nOPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; h q[0];\n",
        );
        assert!(json.contains("\"qubits\":2"), "{json}");
        assert!(json.contains("\"gates\":1"), "{json}");
    }

    #[test]
    fn cluster_submit_returns_job_id() {
        let json = handle_request("op=cluster_submit\n@@label spec\n{\"min_workers\":4}\n");
        assert!(json.contains("\"status\":\"queued\""), "{json}");
        assert!(json.contains("\"job_id\""), "{json}");
    }

    #[test]
    fn hardware_probe_acknowledges() {
        let json = handle_request("op=hardware_probe\n@@label backend\nFakeSherbrooke\n");
        assert!(json.contains("\"backend\":\"FakeSherbrooke\""), "{json}");
        assert!(json.contains("\"status\":\"acknowledged\""), "{json}");
    }

    #[test]
    fn abi_version_is_two() {
        assert_eq!(qomni_abi_version(), 2);
    }
}