//! qomni-runtime — Runtime noise-aware routing (v0.7)
//!
//! Bridges the gap between a statically compiled quantum circuit and the
//! actual noisy state of a physical QPU *at execution time*.
//!
//! # Motivation
//!
//! A static transpiler commits to a qubit mapping and routing at compile time,
//! using an average calibration snapshot.  In reality, qubit quality drifts:
//! a qubit that was perfect yesterday may have T1 collapse or elevated CX
//! error today.  This module injects a live `NoiseTopology` — a calibration
//! JSON from IBM Quantum, AWS Braket, or any custom QPU — into the routing
//! decision, so the final circuit *avoids hot qubits* and *prefers low-error
//! paths*.
//!
//! # Architecture
//!
//! ```text
//! CalibrationJson (IBM / Braket / custom)
//!       │
//!       ▼
//! NoiseTopology::from_json()        ← parse & build noise graph
//!       │
//!       ├─► hot_qubits()            ← find qubits above error threshold
//!       ├─► best_path()             ← shortest path avoiding hot qubits
//!       └─► dynamic_reroute()       ← rewrite circuit, migrate hot-qubit gates
//! ```
//!
//! The module is *pure Rust with no network I/O* — callers (Python / Nim CLI)
//! fetch the calibration JSON from the cloud and pass it as a string.

use std::collections::{BinaryHeap, HashMap, HashSet};

use qomni_cost::Topology;
use qomni_parser::{Gate, Ir};
use serde::{Deserialize, Serialize};

// ---------------------------------------------------------------------------
// Calibration data model
// ---------------------------------------------------------------------------

/// Per-qubit calibration snapshot.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct QubitCalibration {
    /// Physical qubit index.
    pub qubit_id: u32,
    /// Energy-relaxation time T1 in microseconds.
    pub t1_us: f64,
    /// Dephasing time T2 in microseconds.
    pub t2_us: f64,
    /// Single-qubit readout error rate.
    pub readout_error: f64,
    /// Mean single-qubit gate error rate.
    pub gate_error: f64,
    /// CNOT/CX error rate (towards the best-connected neighbour).
    pub cx_error: f64,
    /// Resonance frequency in GHz.
    pub frequency_ghz: f64,
}

impl QubitCalibration {
    /// Aggregate error score: combines gate error, readout, and decoherence.
    /// Higher = worse qubit.  Used by hot-qubit detection.
    pub fn aggregate_error(&self) -> f64 {
        // Weighted sum: gate errors dominate, then CX, then readout, then
        // decoherence (short T1/T2 mapped to equivalent error rate at 1 µs gate).
        let decoherence_error = (1.0 - (-1.0 / self.t1_us.max(1e-9)).exp())
            .max(1.0 - (-1.0 / self.t2_us.max(1e-9)).exp());
        0.5 * self.gate_error
            + 0.3 * self.cx_error
            + 0.1 * self.readout_error
            + 0.1 * decoherence_error
    }
}

/// Crosstalk matrix: strength of parasitic coupling between qubit pairs.
#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
pub struct CrosstalkMatrix {
    /// (q_i, q_j) → crosstalk strength (dimensionless, 0..1).
    pub pairs: HashMap<(u32, u32), f64>,
}

impl CrosstalkMatrix {
    pub fn get(&self, a: u32, b: u32) -> f64 {
        let key = (a.min(b), a.max(b));
        self.pairs.get(&key).copied().unwrap_or(0.0)
    }

    pub fn set(&mut self, a: u32, b: u32, strength: f64) {
        let key = (a.min(b), a.max(b));
        self.pairs.insert(key, strength);
    }
}

/// Complete live noise topology of a QPU.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NoiseTopology {
    /// Backend identifier (e.g. "ibm_sherbrooke", "sv1").
    pub backend_name: String,
    /// Per-qubit calibration data keyed by qubit index.
    pub qubits: HashMap<u32, QubitCalibration>,
    /// Crosstalk between neighbouring qubits.
    pub crosstalk: CrosstalkMatrix,
    /// Directed coupling map: (control, target) pairs where CX is native.
    pub coupling_map: Vec<(u32, u32)>,
    /// ISO 8601 timestamp of when the calibration was measured.
    pub measured_at: String,
}

impl NoiseTopology {
    // -----------------------------------------------------------------------
    // Construction
    // -----------------------------------------------------------------------

    /// Parse a hardware calibration JSON.
    ///
    /// Accepts two formats:
    ///
    /// **IBM Quantum / qiskit-ibm-runtime** `backend.properties()` shape:
    /// ```json
    /// {
    ///   "backend_name": "ibm_sherbrooke",
    ///   "last_update_date": "2025-01-01T00:00:00Z",
    ///   "qubits": [
    ///     [{"name":"T1","value":120.0},{"name":"T2","value":80.0},
    ///      {"name":"readout_error","value":0.015},
    ///      {"name":"gate_error","value":0.002}],
    ///     ...
    ///   ],
    ///   "gates": [
    ///     {"gate":"cx","qubits":[0,1],"parameters":[{"name":"gate_error","value":0.008}]},
    ///     ...
    ///   ],
    ///   "general": []
    /// }
    /// ```
    ///
    /// **Q-OMNISCOPE native** calibration shape (flat, easier to construct
    /// from AWS Braket or custom QPUs):
    /// ```json
    /// {
    ///   "backend_name": "my_qpu",
    ///   "measured_at": "2025-01-01T00:00:00Z",
    ///   "coupling_map": [[0,1],[1,2],[2,3]],
    ///   "qubits": {
    ///     "0": {"qubit_id":0,"t1_us":120,"t2_us":80,
    ///           "readout_error":0.015,"gate_error":0.002,"cx_error":0.008,
    ///           "frequency_ghz":5.1},
    ///     ...
    ///   },
    ///   "crosstalk": {"0-1": 0.001, "1-2": 0.0005}
    /// }
    /// ```
    pub fn from_json(json: &str) -> Result<Self, String> {
        let v: serde_json::Value =
            serde_json::from_str(json).map_err(|e| format!("JSON parse: {e}"))?;

        // Try IBM format first (has "qubits" as an array-of-arrays)
        if v["qubits"].is_array() {
            if let Some(arr) = v["qubits"].as_array() {
                if arr.first().map(|x| x.is_array()).unwrap_or(false) {
                    return Self::from_ibm_json(&v);
                }
            }
        }
        // Fall through to native format
        Self::from_native_json(&v)
    }

    fn from_ibm_json(v: &serde_json::Value) -> Result<Self, String> {
        let backend_name = v["backend_name"]
            .as_str()
            .unwrap_or("unknown")
            .to_string();
        let measured_at = v["last_update_date"]
            .as_str()
            .unwrap_or("")
            .to_string();

        let mut qubits = HashMap::new();
        for (idx, qubit_props) in v["qubits"]
            .as_array()
            .ok_or("missing qubits array")?
            .iter()
            .enumerate()
        {
            let mut cal = QubitCalibration {
                qubit_id: idx as u32,
                t1_us: 0.0,
                t2_us: 0.0,
                readout_error: 0.0,
                gate_error: 0.0,
                cx_error: 0.0,
                frequency_ghz: 0.0,
            };
            for prop in qubit_props.as_array().ok_or("qubit props not array")? {
                let name = prop["name"].as_str().unwrap_or("");
                let val = prop["value"].as_f64().unwrap_or(0.0);
                match name {
                    "T1" => cal.t1_us = val * 1e6, // IBM gives T1 in seconds
                    "T2" => cal.t2_us = val * 1e6,
                    "readout_error" => cal.readout_error = val,
                    "gate_error" => cal.gate_error = val,
                    "frequency" => cal.frequency_ghz = val / 1e9,
                    _ => {}
                }
            }
            qubits.insert(idx as u32, cal);
        }

        // Coupling map + CX errors from gates array
        let mut coupling_map = Vec::new();
        for gate in v["gates"].as_array().unwrap_or(&vec![]) {
            if gate["gate"].as_str() != Some("cx") {
                continue;
            }
            let empty = vec![];
            let qs = gate["qubits"].as_array().unwrap_or(&empty);
            if qs.len() < 2 {
                continue;
            }
            let a = qs[0].as_u64().unwrap_or(0) as u32;
            let b = qs[1].as_u64().unwrap_or(0) as u32;
            coupling_map.push((a, b));
            let cx_err = gate["parameters"]
                .as_array()
                .and_then(|ps| ps.iter().find(|p| p["name"] == "gate_error"))
                .and_then(|p| p["value"].as_f64())
                .unwrap_or(0.01);
            // Assign CX error to the control qubit's cx_error field
            if let Some(cal) = qubits.get_mut(&a) {
                cal.cx_error = cal.cx_error.max(cx_err);
            }
        }

        Ok(NoiseTopology {
            backend_name,
            qubits,
            crosstalk: CrosstalkMatrix::default(),
            coupling_map,
            measured_at,
        })
    }

    fn from_native_json(v: &serde_json::Value) -> Result<Self, String> {
        let backend_name = v["backend_name"]
            .as_str()
            .unwrap_or("unknown")
            .to_string();
        let measured_at = v["measured_at"].as_str().unwrap_or("").to_string();

        // Parse qubits object: "0": {...}, "1": {...}
        let mut qubits = HashMap::new();
        if let Some(obj) = v["qubits"].as_object() {
            for (key, val) in obj {
                let idx: u32 = key.parse().map_err(|_| format!("qubit key not u32: {key}"))?;
                let cal = QubitCalibration {
                    qubit_id: idx,
                    t1_us: val["t1_us"].as_f64().unwrap_or(100.0),
                    t2_us: val["t2_us"].as_f64().unwrap_or(80.0),
                    readout_error: val["readout_error"].as_f64().unwrap_or(0.01),
                    gate_error: val["gate_error"].as_f64().unwrap_or(0.001),
                    cx_error: val["cx_error"].as_f64().unwrap_or(0.01),
                    frequency_ghz: val["frequency_ghz"].as_f64().unwrap_or(5.0),
                };
                qubits.insert(idx, cal);
            }
        }

        // Coupling map: [[0,1],[1,2],...]
        let mut coupling_map = Vec::new();
        if let Some(arr) = v["coupling_map"].as_array() {
            for pair in arr {
                let p = pair.as_array().ok_or("coupling pair not array")?;
                if p.len() < 2 { continue; }
                coupling_map.push((
                    p[0].as_u64().unwrap_or(0) as u32,
                    p[1].as_u64().unwrap_or(0) as u32,
                ));
            }
        }

        // Crosstalk: "0-1": 0.001
        let mut crosstalk = CrosstalkMatrix::default();
        if let Some(obj) = v["crosstalk"].as_object() {
            for (key, val) in obj {
                let strength = val.as_f64().unwrap_or(0.0);
                if let Some((a_s, b_s)) = key.split_once('-') {
                    if let (Ok(a), Ok(b)) = (a_s.parse::<u32>(), b_s.parse::<u32>()) {
                        crosstalk.set(a, b, strength);
                    }
                }
            }
        }

        Ok(NoiseTopology {
            backend_name,
            qubits,
            crosstalk,
            coupling_map,
            measured_at,
        })
    }

    /// Build a mock NoiseTopology for testing without real hardware.
    pub fn mock(num_qubits: u32, linear_coupling: bool) -> Self {
        let mut qubits = HashMap::new();
        for i in 0..num_qubits {
            qubits.insert(
                i,
                QubitCalibration {
                    qubit_id: i,
                    t1_us: 100.0,
                    t2_us: 80.0,
                    readout_error: 0.01,
                    gate_error: 0.001,
                    cx_error: 0.005,
                    frequency_ghz: 5.0 + 0.1 * i as f64,
                },
            );
        }
        let coupling_map = if linear_coupling {
            (0..num_qubits.saturating_sub(1)).map(|i| (i, i + 1)).collect()
        } else {
            Vec::new()
        };
        NoiseTopology {
            backend_name: "mock".to_string(),
            qubits,
            crosstalk: CrosstalkMatrix::default(),
            coupling_map,
            measured_at: "2025-01-01T00:00:00Z".to_string(),
        }
    }

    // -----------------------------------------------------------------------
    // Analysis
    // -----------------------------------------------------------------------

    /// Return qubit indices whose aggregate error exceeds `threshold`.
    pub fn hot_qubits(&self, threshold: f64) -> HashSet<u32> {
        self.qubits
            .iter()
            .filter(|(_, cal)| cal.aggregate_error() > threshold)
            .map(|(id, _)| *id)
            .collect()
    }

    /// Aggregate error of a qubit (0.0 if unknown qubit).
    pub fn qubit_error(&self, qubit: u32) -> f64 {
        self.qubits
            .get(&qubit)
            .map(|c| c.aggregate_error())
            .unwrap_or(0.0)
    }

    /// Effective edge weight for routing: combines CX error + crosstalk.
    /// Lower is better.
    pub fn edge_weight(&self, a: u32, b: u32) -> f64 {
        let cx_err = self
            .qubits
            .get(&a)
            .map(|c| c.cx_error)
            .unwrap_or(0.01)
            .max(
                self.qubits
                    .get(&b)
                    .map(|c| c.cx_error)
                    .unwrap_or(0.01),
            );
        cx_err + self.crosstalk.get(a, b)
    }

    /// Build a `qomni_cost::Topology` from this NoiseTopology.
    pub fn to_topology(&self) -> Topology {
        let max_q = self
            .coupling_map
            .iter()
            .flat_map(|(a, b)| [*a, *b])
            .max()
            .unwrap_or(0);
        let n = (max_q + 1).max(self.qubits.len() as u32);
        Topology::new(n, &self.coupling_map)
    }

    /// Noise-weighted shortest path from `src` to `dst`, avoiding `blocked`.
    ///
    /// Uses Dijkstra on the coupling graph with edge weights from
    /// `edge_weight()`.  Returns the path (including `src` and `dst`), or
    /// `None` if no path exists.
    pub fn best_path(
        &self,
        src: u32,
        dst: u32,
        blocked: &HashSet<u32>,
    ) -> Option<Vec<u32>> {
        if src == dst {
            return Some(vec![src]);
        }
        if blocked.contains(&src) || blocked.contains(&dst) {
            return None;
        }

        // Build adjacency from coupling_map (undirected).
        let mut adj: HashMap<u32, Vec<u32>> = HashMap::new();
        for (a, b) in &self.coupling_map {
            adj.entry(*a).or_default().push(*b);
            adj.entry(*b).or_default().push(*a);
        }

        // Dijkstra with f64 weights (stored as ordered bits for the heap).
        #[derive(PartialEq)]
        struct State { cost: f64, node: u32, }
        impl Eq for State {}
        impl PartialOrd for State {
            fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> { Some(self.cmp(other)) }
        }
        impl Ord for State {
            fn cmp(&self, other: &Self) -> std::cmp::Ordering {
                // min-heap via negated comparison
                other.cost.partial_cmp(&self.cost)
                    .unwrap_or(std::cmp::Ordering::Equal)
                    .then(self.node.cmp(&other.node))
            }
        }

        let mut dist: HashMap<u32, f64> = HashMap::new();
        let mut prev: HashMap<u32, u32> = HashMap::new();
        let mut heap = BinaryHeap::new();

        dist.insert(src, 0.0);
        heap.push(State { cost: 0.0, node: src });

        while let Some(State { cost, node }) = heap.pop() {
            if (cost - dist.get(&node).copied().unwrap_or(f64::MAX)).abs() > 1e-12 {
                continue; // stale entry
            }
            if node == dst {
                // Reconstruct path
                let mut path = vec![dst];
                let mut cur = dst;
                while let Some(&p) = prev.get(&cur) {
                    path.push(p);
                    cur = p;
                }
                path.reverse();
                return Some(path);
            }
            for &next in adj.get(&node).unwrap_or(&vec![]) {
                if blocked.contains(&next) {
                    continue;
                }
                let w = self.edge_weight(node, next);
                let new_cost = cost + w;
                if new_cost < dist.get(&next).copied().unwrap_or(f64::MAX) {
                    dist.insert(next, new_cost);
                    prev.insert(next, node);
                    heap.push(State { cost: new_cost, node: next });
                }
            }
        }
        None // no path
    }

    // -----------------------------------------------------------------------
    // Dynamic rerouting
    // -----------------------------------------------------------------------

    /// Reroute a circuit away from hot qubits.
    ///
    /// For every two-qubit gate whose operands include a hot qubit, this
    /// method attempts to find a relabelling (logical → physical qubit mapping)
    /// that avoids hot qubits while remaining consistent for the rest of the
    /// circuit.  Gates on hot qubits that *cannot* be remapped are flagged in
    /// the returned `RerouteReport` so the caller can decide (e.g. via Z3) how
    /// to handle them.
    ///
    /// # Algorithm
    ///
    /// 1. Identify hot qubits above `error_threshold`.
    /// 2. For each hot qubit `h`, find the coolest neighbour `c` that is not
    ///    hot and not already mapped.
    /// 3. Build a permutation table `hot → cool` and apply it to every gate.
    /// 4. Re-emit QASM with the permuted mapping.
    ///
    /// This is a greedy single-pass approach; the MCTS module can call this
    /// repeatedly with different thresholds to explore the space.
    pub fn dynamic_reroute(
        &self,
        ir: &Ir,
        error_threshold: f64,
    ) -> RerouteResult {
        let hot = self.hot_qubits(error_threshold);
        if hot.is_empty() {
            return RerouteResult {
                qasm: emit_qasm(ir, &HashMap::new()),
                mapping: HashMap::new(),
                remapped_gates: 0,
                unmappable_gates: 0,
                hot_qubits_found: 0,
            };
        }

        // Build adjacency from coupling_map (undirected)
        let mut adj: HashMap<u32, Vec<u32>> = HashMap::new();
        for (a, b) in &self.coupling_map {
            adj.entry(*a).or_default().push(*b);
            adj.entry(*b).or_default().push(*a);
        }

        // Greedy substitution: for each hot qubit, pick the best-error cool neighbour.
        let mut mapping: HashMap<u32, u32> = HashMap::new(); // hot → cool replacement
        let mut claimed: HashSet<u32> = hot.clone();          // prevents double-mapping

        for &h in &hot {
            let best_neighbour = adj
                .get(&h)
                .iter()
                .flat_map(|v| v.iter())
                .filter(|&&n| !claimed.contains(&n))
                .min_by(|&&a, &&b| {
                    self.qubit_error(a)
                        .partial_cmp(&self.qubit_error(b))
                        .unwrap_or(std::cmp::Ordering::Equal)
                })
                .copied();

            if let Some(cool) = best_neighbour {
                mapping.insert(h, cool);
                claimed.insert(cool);
            }
        }

        // Count remapped vs unmappable gates
        let mut remapped = 0u32;
        let mut unmappable = 0u32;
        for g in &ir.gates {
            let qubits: Vec<u32> =
                g.controls.iter().chain(g.qubits.iter()).copied().collect();
            if qubits.iter().any(|q| hot.contains(q)) {
                if qubits.iter().all(|q| !hot.contains(q) || mapping.contains_key(q)) {
                    remapped += 1;
                } else {
                    unmappable += 1;
                }
            }
        }

        let qasm = emit_qasm(ir, &mapping);

        RerouteResult {
            qasm,
            mapping,
            remapped_gates: remapped,
            unmappable_gates: unmappable,
            hot_qubits_found: hot.len() as u32,
        }
    }
}

/// Result of a dynamic rerouting pass.
#[derive(Debug, Clone)]
pub struct RerouteResult {
    /// Rerouted QASM with hot qubits substituted.
    pub qasm: String,
    /// Qubit remapping applied: hot_qubit → replacement_qubit.
    pub mapping: HashMap<u32, u32>,
    /// Number of gates successfully remapped.
    pub remapped_gates: u32,
    /// Number of gates on hot qubits that could not be remapped.
    pub unmappable_gates: u32,
    /// Number of hot qubits detected.
    pub hot_qubits_found: u32,
}

impl RerouteResult {
    /// True if every hot-qubit gate was successfully remapped.
    pub fn is_fully_rerouted(&self) -> bool {
        self.unmappable_gates == 0
    }
}

// ---------------------------------------------------------------------------
// QASM emission with qubit permutation
// ---------------------------------------------------------------------------

fn apply_mapping(q: u32, mapping: &HashMap<u32, u32>) -> u32 {
    mapping.get(&q).copied().unwrap_or(q)
}

fn emit_qasm(ir: &Ir, mapping: &HashMap<u32, u32>) -> String {
    let mut out = String::new();
    out.push_str("OPENQASM 2.0;\ninclude \"qelib1.inc\";\n");
    out.push_str(&format!("qreg q[{}];\n", ir.num_qubits));
    if ir.num_clbits > 0 {
        out.push_str(&format!("creg c[{}];\n", ir.num_clbits));
    }
    for g in &ir.gates {
        emit_gate(&mut out, g, mapping);
    }
    out
}

fn emit_gate(out: &mut String, g: &Gate, mapping: &HashMap<u32, u32>) {
    if g.name == "measure" {
        if let (Some(q), Some(c)) = (g.qubits.first(), g.clbits.first()) {
            out.push_str(&format!(
                "measure q[{}] -> c[{}];\n",
                apply_mapping(*q, mapping),
                c
            ));
        }
        return;
    }
    if g.name == "reset" || g.name == "barrier" {
        let wires: Vec<String> = g
            .controls
            .iter()
            .chain(g.qubits.iter())
            .map(|&q| format!("q[{}]", apply_mapping(q, mapping)))
            .collect();
        out.push_str(&format!("{} {};\n", g.name, wires.join(",")));
        return;
    }
    let wires: Vec<String> = g
        .controls
        .iter()
        .chain(g.qubits.iter())
        .map(|&q| format!("q[{}]", apply_mapping(q, mapping)))
        .collect();
    if g.params.is_empty() {
        out.push_str(&format!("{} {};\n", g.name, wires.join(",")));
    } else {
        let ps: Vec<String> = g.params.iter().map(|v| format!("{v}")).collect();
        out.push_str(&format!("{}({}) {};\n", g.name, ps.join(","), wires.join(",")));
    }
}

// ---------------------------------------------------------------------------
// Z3-integration shim: noise-aware constraint vector
// ---------------------------------------------------------------------------

/// Noise vector consumed by the Python Z3 engine (`z3_engine.py`).
///
/// Serialised as JSON and passed back across the FFI boundary so Z3 can add
/// noise-aware constraints without accessing the Rust structs directly.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NoiseConstraintVector {
    /// Qubit ids that exceed the hot threshold (must not be used as CX control/target).
    pub forbidden_qubits: Vec<u32>,
    /// Edge pairs whose crosstalk exceeds the given threshold.
    pub high_crosstalk_edges: Vec<(u32, u32)>,
    /// Per-qubit error weight for the objective (higher weight → Z3 penalises
    /// placing gates on that qubit).
    pub qubit_weights: Vec<(u32, f64)>,
    /// Maximum logical depth allowed given T1 constraints (in surface-code cycles).
    pub max_depth_cycles: Option<u64>,
}

impl NoiseConstraintVector {
    /// Build the constraint vector from a NoiseTopology.
    pub fn from_topology(
        topo: &NoiseTopology,
        hot_threshold: f64,
        crosstalk_threshold: f64,
        gate_time_ns: f64,
    ) -> Self {
        let forbidden_qubits: Vec<u32> = topo.hot_qubits(hot_threshold).into_iter().collect();

        let high_crosstalk_edges: Vec<(u32, u32)> = topo
            .coupling_map
            .iter()
            .filter(|(a, b)| topo.crosstalk.get(*a, *b) > crosstalk_threshold)
            .copied()
            .collect();

        let qubit_weights: Vec<(u32, f64)> = topo
            .qubits
            .iter()
            .map(|(&id, cal)| (id, cal.aggregate_error()))
            .collect();

        // Max depth: constrained by shortest T1 (best qubit's T1 sets the budget).
        let min_t1_us = topo
            .qubits
            .values()
            .map(|c| c.t1_us)
            .min_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal))
            .unwrap_or(100.0);
        let max_depth_cycles = if gate_time_ns > 0.0 {
            Some(((min_t1_us * 1000.0) / gate_time_ns) as u64) // T1 in ns / gate_ns
        } else {
            None
        };

        Self {
            forbidden_qubits,
            high_crosstalk_edges,
            qubit_weights,
            max_depth_cycles,
        }
    }

    pub fn to_json(&self) -> String {
        serde_json::to_string(self).unwrap_or_else(|_| "{}".to_string())
    }
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn small_ir() -> Ir {
        Ir::parse(
            "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[4];\n\
             h q[0]; cx q[0],q[1]; cx q[1],q[2]; cx q[2],q[3];",
            "test",
        )
        .expect("parse")
    }

    // ---- NoiseTopology construction ----

    #[test]
    fn mock_topology_has_correct_qubits() {
        let topo = NoiseTopology::mock(4, true);
        assert_eq!(topo.qubits.len(), 4);
        assert_eq!(topo.coupling_map.len(), 3);
    }

    #[test]
    fn parse_native_json() {
        let json = r#"{
            "backend_name": "test_qpu",
            "measured_at": "2025-01-01T00:00:00Z",
            "coupling_map": [[0,1],[1,2]],
            "qubits": {
                "0": {"qubit_id":0,"t1_us":100,"t2_us":80,
                      "readout_error":0.01,"gate_error":0.001,
                      "cx_error":0.005,"frequency_ghz":5.0},
                "1": {"qubit_id":1,"t1_us":50,"t2_us":30,
                      "readout_error":0.05,"gate_error":0.02,
                      "cx_error":0.03,"frequency_ghz":5.1}
            },
            "crosstalk": {"0-1": 0.002}
        }"#;
        let topo = NoiseTopology::from_json(json).expect("parse");
        assert_eq!(topo.backend_name, "test_qpu");
        assert_eq!(topo.qubits.len(), 2);
        assert_eq!(topo.coupling_map.len(), 2);
        assert!((topo.crosstalk.get(0, 1) - 0.002).abs() < 1e-9);
    }

    // ---- hot qubit detection ----

    #[test]
    fn hot_qubit_detected_above_threshold() {
        let mut topo = NoiseTopology::mock(4, true);
        // Make qubit 2 very noisy
        if let Some(cal) = topo.qubits.get_mut(&2) {
            cal.gate_error = 0.5;
            cal.cx_error = 0.5;
        }
        let hot = topo.hot_qubits(0.1);
        assert!(hot.contains(&2), "qubit 2 should be hot");
        assert!(!hot.contains(&0), "qubit 0 should be cool");
    }

    // ---- best_path ----

    #[test]
    fn best_path_finds_route_on_linear() {
        let topo = NoiseTopology::mock(4, true);
        let path = topo.best_path(0, 3, &HashSet::new());
        assert!(path.is_some());
        assert_eq!(path.unwrap().first().copied(), Some(0));
    }

    #[test]
    fn best_path_avoids_blocked_qubit() {
        let topo = NoiseTopology::mock(4, true);
        let mut blocked = HashSet::new();
        blocked.insert(1); // block middle qubit on linear 0-1-2-3
        blocked.insert(2);
        let path = topo.best_path(0, 3, &blocked);
        assert!(path.is_none(), "no path when 1 and 2 are blocked on 0-1-2-3");
    }

    #[test]
    fn best_path_returns_single_node_for_same_src_dst() {
        let topo = NoiseTopology::mock(4, true);
        let path = topo.best_path(1, 1, &HashSet::new());
        assert_eq!(path, Some(vec![1]));
    }

    // ---- dynamic_reroute ----

    #[test]
    fn reroute_without_hot_qubits_is_identity() {
        let topo = NoiseTopology::mock(4, true);
        let ir = small_ir();
        let result = topo.dynamic_reroute(&ir, 0.9); // nothing is hot at 0.9
        assert_eq!(result.hot_qubits_found, 0);
        assert_eq!(result.remapped_gates, 0);
        assert!(result.qasm.contains("cx q[0],q[1]") || result.qasm.contains("cx q[0],q[1]"));
    }

    #[test]
    fn reroute_remaps_hot_qubit() {
        let mut topo = NoiseTopology::mock(5, true); // 0-1-2-3-4
        // Make qubit 1 very hot
        if let Some(cal) = topo.qubits.get_mut(&1) {
            cal.gate_error = 1.0;
            cal.cx_error = 1.0;
        }
        let ir = small_ir(); // uses q[0..3]
        let result = topo.dynamic_reroute(&ir, 0.3);
        assert!(result.hot_qubits_found >= 1, "qubit 1 should be hot");
        // The rerouted QASM should differ from the original
        assert!(!result.mapping.is_empty());
    }

    #[test]
    fn reroute_result_is_valid_qasm() {
        let mut topo = NoiseTopology::mock(5, true);
        if let Some(cal) = topo.qubits.get_mut(&2) {
            cal.gate_error = 1.0;
        }
        let ir = small_ir();
        let result = topo.dynamic_reroute(&ir, 0.3);
        assert!(result.qasm.contains("OPENQASM 2.0"));
        assert!(result.qasm.contains("qreg"));
    }

    // ---- NoiseConstraintVector ----

    #[test]
    fn constraint_vector_from_noisy_topology() {
        let mut topo = NoiseTopology::mock(4, true);
        if let Some(cal) = topo.qubits.get_mut(&3) {
            cal.gate_error = 0.5;
        }
        topo.crosstalk.set(0, 1, 0.1);
        let cv = NoiseConstraintVector::from_topology(&topo, 0.1, 0.05, 50.0);
        assert!(cv.forbidden_qubits.contains(&3));
        assert!(cv.high_crosstalk_edges.iter().any(|(a, b)| (*a, *b) == (0, 1) || (*a, *b) == (1, 0)));
        let json = cv.to_json();
        assert!(json.contains("forbidden_qubits"));
    }

    // ---- to_topology ----

    #[test]
    fn converts_to_cost_topology() {
        let topo = NoiseTopology::mock(4, true);
        let ct = topo.to_topology();
        // Distance 0→3 on linear 0-1-2-3 should be 3
        assert_eq!(ct.distance(0, 3), Some(3));
    }
}
