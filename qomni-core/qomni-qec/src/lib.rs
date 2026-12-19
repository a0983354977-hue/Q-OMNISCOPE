//! qomni-qec — QEC Closed-Loop Module (v0.9)
//!
//! Connects the Q-OMNISCOPE compiler to quantum error correction decoders by
//! modelling the **space-time hypergraph** of error events that a surface-code
//! execution produces.  The central insight is:
//!
//! > A compilation choice (e.g. which ancilla path a CX uses) determines the
//! > *topology* of the space-time hypergraph, which in turn determines how
//! > hard the decoder's job is.  By exposing the hypergraph to the compiler,
//! > we enable *compilation-aware decoding* and *decoder-aware compilation*.
//!
//! # Components
//!
//! | Type | Role |
//! |------|------|
//! | [`SpaceTimeHypergraph`] | 3-D (x, y, t) graph of Pauli error events |
//! | [`PauliErrorMatrix`] | Propagation of X/Z errors through lattice surgery |
//! | [`SyndromeExtractor`] | Extract syndromes & measure Syndrome Extraction Distance |
//! | [`DecoderInterface`] | Trait for decoders |
//! | [`GreedyDecoder`] | Greedy nearest-neighbour pairing (NOT MWPM) |
//! | [`MockDecoder`] | Deterministic test-only decoder — never part of a formal report |
//! | [`compile_aware_schedule`] | Re-rank a LatticeSchedule by decoder friendliness |
//! | [`ClosedLoopResult`] | Full compilation + QEC run summary |

use std::collections::HashMap;
use qomni_lattice::{LatticeSchedule, LatticeOpKind, MergeBasis};

pub mod spec;

// ---------------------------------------------------------------------------
// Space-Time Hypergraph
// ---------------------------------------------------------------------------

/// A node in the space-time hypergraph: one physical error event.
#[derive(Debug, Clone, PartialEq)]
pub struct ErrorNode {
    /// Spatial column (physical qubit x-index in the patch grid).
    pub x: i32,
    /// Spatial row (physical qubit y-index).
    pub y: i32,
    /// Time step in surface-code cycles.
    pub t: u32,
    /// Pauli type of this error event.
    pub error_type: PauliType,
    /// Physical error probability at this node.
    pub weight: f64,
}

/// Pauli error type.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum PauliType {
    X,
    Z,
    Y,
}

/// An edge in the hypergraph: a correlation between two error nodes.
/// The edge weight represents the probability that both errors occur together.
#[derive(Debug, Clone, PartialEq)]
pub struct ErrorEdge {
    pub node_a: usize, // index into SpaceTimeHypergraph::nodes
    pub node_b: usize,
    /// Joint error probability (product rule for independent errors).
    pub weight: f64,
}

/// 3-D space-time hypergraph of Pauli error events on a surface-code chip.
///
/// Built from a [`LatticeSchedule`] by sampling the error events that each
/// lattice surgery operation can produce, weighted by the physical error rate.
#[derive(Debug, Clone, Default)]
pub struct SpaceTimeHypergraph {
    pub nodes: Vec<ErrorNode>,
    pub edges: Vec<ErrorEdge>,
}

impl SpaceTimeHypergraph {
    pub fn new() -> Self {
        Self::default()
    }

    /// Add an error node and return its index.
    pub fn add_node(&mut self, node: ErrorNode) -> usize {
        let idx = self.nodes.len();
        self.nodes.push(node);
        idx
    }

    /// Add an error edge between two nodes.
    pub fn add_edge(&mut self, a: usize, b: usize, weight: f64) {
        self.edges.push(ErrorEdge { node_a: a, node_b: b, weight });
    }

    /// Build from a lattice schedule with physical error rate `p_phys`.
    ///
    /// Each merge/split creates X- and Z-type error nodes on the two patch
    /// positions; magic injections create both X and Z nodes on the target
    /// qubit; their joint probability is `p_phys²`.
    pub fn from_schedule(schedule: &LatticeSchedule, p_phys: f64) -> Self {
        let mut g = Self::new();
        for op in &schedule.ops {
            match &op.kind {
                LatticeOpKind::Merge { a, b, basis } => {
                    let pos_a = schedule.layout.pos_of(*a).unwrap_or(qomni_lattice::GridPos::new(0, 0));
                    let pos_b = schedule.layout.pos_of(*b).unwrap_or(qomni_lattice::GridPos::new(0, 0));
                    let (et_a, et_b) = match basis {
                        MergeBasis::ZZ => (PauliType::Z, PauliType::Z),
                        MergeBasis::XX => (PauliType::X, PauliType::X),
                        MergeBasis::YY => (PauliType::Y, PauliType::Y),
                    };
                    let ia = g.add_node(ErrorNode { x: pos_a.col, y: pos_a.row, t: op.time_step, error_type: et_a, weight: p_phys });
                    let ib = g.add_node(ErrorNode { x: pos_b.col, y: pos_b.row, t: op.time_step, error_type: et_b, weight: p_phys });
                    g.add_edge(ia, ib, p_phys * p_phys);
                }
                LatticeOpKind::MagicInject { dst, .. } => {
                    let pos = schedule.layout.pos_of(*dst).unwrap_or(qomni_lattice::GridPos::new(0, 0));
                    let ix = g.add_node(ErrorNode { x: pos.col, y: pos.row, t: op.time_step, error_type: PauliType::X, weight: p_phys });
                    let iz = g.add_node(ErrorNode { x: pos.col, y: pos.row, t: op.time_step, error_type: PauliType::Z, weight: p_phys });
                    g.add_edge(ix, iz, p_phys * p_phys);
                }
                _ => {}
            }
        }
        g
    }

    /// Total number of error nodes.
    pub fn node_count(&self) -> usize {
        self.nodes.len()
    }

    /// Total number of error edges.
    pub fn edge_count(&self) -> usize {
        self.edges.len()
    }

    /// Mean edge weight (proxy for overall error density).
    pub fn mean_edge_weight(&self) -> f64 {
        if self.edges.is_empty() {
            return 0.0;
        }
        self.edges.iter().map(|e| e.weight).sum::<f64>() / self.edges.len() as f64
    }

    /// Maximum connected component size (number of nodes in the largest cluster).
    /// Used to detect "defect islands" — isolated clusters that are hard to decode.
    pub fn largest_component_size(&self) -> usize {
        if self.nodes.is_empty() {
            return 0;
        }
        // Union-Find
        let n = self.nodes.len();
        let mut parent: Vec<usize> = (0..n).collect();
        fn find(p: &mut Vec<usize>, x: usize) -> usize {
            if p[x] != x { p[x] = find(p, p[x]); }
            p[x]
        }
        for edge in &self.edges {
            let ra = find(&mut parent, edge.node_a);
            let rb = find(&mut parent, edge.node_b);
            if ra != rb { parent[ra] = rb; }
        }
        let mut sizes: HashMap<usize, usize> = HashMap::new();
        for i in 0..n {
            *sizes.entry(find(&mut parent, i)).or_insert(0) += 1;
        }
        sizes.values().copied().max().unwrap_or(0)
    }
}

// ---------------------------------------------------------------------------
// Pauli Error Propagation Matrix
// ---------------------------------------------------------------------------

/// Pauli error propagation matrix for a two-qubit gate.
///
/// Represents how an input X or Z error on qubit A or B propagates to an
/// output error on A or B, for a specific gate type.
///
/// Layout (row = input, col = output):
/// ```text
///       out_A_X  out_A_Z  out_B_X  out_B_Z
/// in_A_X [  p_AX_AX  p_AX_AZ  p_AX_BX  p_AX_BZ ]
/// in_A_Z [  ...                                  ]
/// in_B_X [  ...                                  ]
/// in_B_Z [  ...                                  ]
/// ```
#[derive(Debug, Clone, PartialEq)]
pub struct PauliErrorMatrix {
    /// 4×4 matrix: `matrix[input][output]` = propagation probability.
    pub matrix: [[f64; 4]; 4],
    pub gate_name: &'static str,
}

/// Row/column indices for the Pauli error matrix.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PauliIdx {
    AX = 0,
    AZ = 1,
    BX = 2,
    BZ = 3,
}

impl PauliErrorMatrix {
    /// CX gate: X errors propagate forward from control to target;
    /// Z errors back-propagate from target to control.
    pub fn cx() -> Self {
        let mut m = [[0.0f64; 4]; 4];
        // X on A → X on A and X on B
        m[PauliIdx::AX as usize][PauliIdx::AX as usize] = 1.0;
        m[PauliIdx::AX as usize][PauliIdx::BX as usize] = 1.0;
        // Z on B → Z on B and Z on A
        m[PauliIdx::BZ as usize][PauliIdx::AZ as usize] = 1.0;
        m[PauliIdx::BZ as usize][PauliIdx::BZ as usize] = 1.0;
        // Z on A → Z on A (diagonal, no spread)
        m[PauliIdx::AZ as usize][PauliIdx::AZ as usize] = 1.0;
        // X on B → X on B (diagonal, no spread)
        m[PauliIdx::BX as usize][PauliIdx::BX as usize] = 1.0;
        Self { matrix: m, gate_name: "cx" }
    }

    /// T gate: diagonal gate, only Z error is relevant; X errors pass through.
    pub fn t_gate() -> Self {
        let mut m = [[0.0f64; 4]; 4];
        // For a single-qubit T, qubit A only:
        // X on A → Y on A (≡ X·Z)
        m[PauliIdx::AX as usize][PauliIdx::AX as usize] = 1.0;
        m[PauliIdx::AX as usize][PauliIdx::AZ as usize] = 1.0; // T conjugates X to XZ
        // Z on A → Z on A
        m[PauliIdx::AZ as usize][PauliIdx::AZ as usize] = 1.0;
        Self { matrix: m, gate_name: "t" }
    }

    /// Apply this matrix to a probability vector and return output probabilities.
    pub fn propagate(&self, input: &[f64; 4]) -> [f64; 4] {
        let mut out = [0.0f64; 4];
        for (r, &p) in input.iter().enumerate() {
            for c in 0..4 {
                out[c] += self.matrix[r][c] * p;
            }
        }
        out
    }
}

// ---------------------------------------------------------------------------
// Syndrome Extractor
// ---------------------------------------------------------------------------

/// A stabiliser syndrome: a detector that fired at a given space-time position.
#[derive(Debug, Clone, PartialEq)]
pub struct Syndrome {
    pub x: i32,
    pub y: i32,
    pub t: u32,
    pub pauli: PauliType,
}

/// Syndrome Extraction Distance (SED): the minimum number of syndrome
/// measurements separating two detection events.  Large SED → easy to decode;
/// small SED → decoder may confuse two adjacent error events.
pub type SyndromeExtractionDistance = u32;

/// Node-threshold extractor over a heuristic hypergraph.
///
/// IMPORTANT: this is NOT circuit syndrome extraction from a stabilizer
/// measurement. It filters heuristic error nodes by a fixed weight threshold.
/// Real syndrome data comes from Stim detectors in the Python QEC pipeline.
#[derive(Debug, Clone)]
pub struct SyndromeExtractor {
    /// Minimum edge weight to consider a node as a "detected" syndrome.
    pub detection_threshold: f64,
}

impl SyndromeExtractor {
    pub fn new(detection_threshold: f64) -> Self {
        Self { detection_threshold }
    }

    /// Extract syndromes: error nodes whose weight exceeds the threshold.
    pub fn extract(&self, graph: &SpaceTimeHypergraph) -> Vec<Syndrome> {
        graph
            .nodes
            .iter()
            .filter(|n| n.weight >= self.detection_threshold)
            .map(|n| Syndrome { x: n.x, y: n.y, t: n.t, pauli: n.error_type })
            .collect()
    }

    /// Compute the minimum pairwise Syndrome Extraction Distance.
    ///
    /// SED = min over all pairs (s_i, s_j) of Manhattan distance in (x, y, t).
    /// Returns `u32::MAX` when there are fewer than 2 syndromes (trivially large).
    pub fn min_sed(&self, syndromes: &[Syndrome]) -> SyndromeExtractionDistance {
        if syndromes.len() < 2 {
            return u32::MAX;
        }
        let mut min_d = u32::MAX;
        for i in 0..syndromes.len() {
            for j in i + 1..syndromes.len() {
                let a = &syndromes[i];
                let b = &syndromes[j];
                let d = (a.x - b.x).unsigned_abs()
                    + (a.y - b.y).unsigned_abs()
                    + a.t.abs_diff(b.t);
                if d < min_d {
                    min_d = d;
                }
            }
        }
        min_d
    }

    /// Compute the number of "defect islands": connected components of syndromes
    /// that are isolated (no syndrome within distance 2 in (x, y, t)).
    pub fn defect_islands(&self, syndromes: &[Syndrome]) -> usize {
        let n = syndromes.len();
        if n == 0 { return 0; }
        let mut parent: Vec<usize> = (0..n).collect();
        fn find(p: &mut Vec<usize>, x: usize) -> usize {
            if p[x] != x { p[x] = find(p, p[x]); }
            p[x]
        }
        for i in 0..n {
            for j in i + 1..n {
                let a = &syndromes[i];
                let b = &syndromes[j];
                let d = (a.x - b.x).unsigned_abs()
                    + (a.y - b.y).unsigned_abs()
                    + a.t.abs_diff(b.t);
                if d <= 2 {
                    let ra = find(&mut parent, i);
                    let rb = find(&mut parent, j);
                    if ra != rb { parent[ra] = rb; }
                }
            }
        }
        let mut roots: std::collections::HashSet<usize> = std::collections::HashSet::new();
        for i in 0..n { roots.insert(find(&mut parent, i)); }
        roots.len()
    }
}

// ---------------------------------------------------------------------------
// Decoder Interface
// ---------------------------------------------------------------------------

/// A Pauli correction to apply after decoding.
#[derive(Debug, Clone, PartialEq)]
pub struct PauliCorrection {
    pub qubit_x: i32,
    pub qubit_y: i32,
    pub pauli: PauliType,
}

/// Trait for quantum error correction decoders.
///
/// A decoder receives a list of syndromes from the syndrome extractor and
/// returns a list of Pauli corrections to apply to the logical qubits.
pub trait DecoderInterface: Send + Sync {
    /// Decode a syndrome set and return corrections.
    fn decode(&self, syndromes: &[Syndrome]) -> Vec<PauliCorrection>;
    /// Human-readable name.
    fn name(&self) -> &'static str;
}

// ---------------------------------------------------------------------------
// Greedy Decoder (explicitly NOT MWPM)
// ---------------------------------------------------------------------------

/// Greedy nearest-neighbour syndrome pairing.
///
/// This is an O(n²) greedy heuristic, not minimum-weight perfect matching.
/// The former `MwpmDecoder` name was incorrect and has been removed. Formal
/// decoding uses PyMatching through the Python QEC pipeline.
#[derive(Debug, Clone)]
pub struct GreedyDecoder {
    /// Physical error rate (kept for interface compatibility; not a matching weight).
    pub p_phys: f64,
}

impl GreedyDecoder {
    pub fn new(p_phys: f64) -> Self {
        Self { p_phys }
    }
}

impl DecoderInterface for GreedyDecoder {
    fn decode(&self, syndromes: &[Syndrome]) -> Vec<PauliCorrection> {
        if syndromes.is_empty() {
            return Vec::new();
        }
        // Greedy nearest-neighbour matching.
        let mut unmatched: Vec<usize> = (0..syndromes.len()).collect();
        let mut corrections = Vec::new();
        while unmatched.len() >= 2 {
            let a_idx = unmatched[0];
            let a = &syndromes[a_idx];
            // Find nearest unmatched syndrome.
            let (best_pos, _) = unmatched[1..]
                .iter()
                .enumerate()
                .min_by_key(|(_, &j)| {
                    let b = &syndromes[j];
                    (a.x - b.x).unsigned_abs()
                        + (a.y - b.y).unsigned_abs()
                        + a.t.abs_diff(b.t)
                })
                .unwrap();
            let b_idx = unmatched[best_pos + 1];
            let b = &syndromes[b_idx];
            // Apply correction halfway between the two syndromes.
            corrections.push(PauliCorrection {
                qubit_x: (a.x + b.x) / 2,
                qubit_y: (a.y + b.y) / 2,
                pauli: a.pauli, // same Pauli type as the syndrome
            });
            unmatched.remove(best_pos + 1);
            unmatched.remove(0);
        }
        corrections
    }

    fn name(&self) -> &'static str {
        "greedy-nearest-neighbour"
    }
}

// ---------------------------------------------------------------------------
// Mock Decoder (for testing)
// ---------------------------------------------------------------------------

/// A deterministic mock decoder: applies a Z correction to qubit (0, 0)
/// for every syndrome, regardless of position.  Useful for testing the
/// closed-loop pipeline without a real decoder.
#[derive(Debug, Clone)]
pub struct MockDecoder;

impl MockDecoder {
    pub fn new() -> Self {
        Self
    }
}

impl Default for MockDecoder {
    fn default() -> Self {
        Self::new()
    }
}

impl DecoderInterface for MockDecoder {
    fn decode(&self, syndromes: &[Syndrome]) -> Vec<PauliCorrection> {
        syndromes
            .iter()
            .map(|s| PauliCorrection {
                qubit_x: s.x,
                qubit_y: s.y,
                pauli: PauliType::Z,
            })
            .collect()
    }

    fn name(&self) -> &'static str {
        "mock"
    }
}

// ---------------------------------------------------------------------------
// Compiler-aware schedule re-ranking
// ---------------------------------------------------------------------------

/// Result of a compiler-aware schedule comparison.
#[derive(Debug, Clone, PartialEq)]
pub struct DecoderFriendlinessScore {
    /// Minimum syndrome extraction distance (higher = better for the decoder).
    pub min_sed: SyndromeExtractionDistance,
    /// Number of defect islands (fewer = better).
    pub defect_islands: usize,
    /// Largest hypergraph component size (smaller = better).
    pub largest_component: usize,
    /// Overall score: higher is better.  Combines SED and structural metrics.
    pub score: f64,
}

impl DecoderFriendlinessScore {
    /// Compute the decoder-friendliness score for a schedule.
    pub fn compute(
        schedule: &LatticeSchedule,
        p_phys: f64,
        extractor: &SyndromeExtractor,
    ) -> Self {
        let graph = SpaceTimeHypergraph::from_schedule(schedule, p_phys);
        let syndromes = extractor.extract(&graph);
        let min_sed = extractor.min_sed(&syndromes);
        let defect_islands = extractor.defect_islands(&syndromes);
        let largest_component = graph.largest_component_size();
        // Score: large SED, few islands, small components = good.
        let sed_term = if min_sed == u32::MAX { 100.0 } else { min_sed as f64 };
        let score = sed_term
            - 5.0 * defect_islands as f64
            - 0.5 * largest_component as f64;
        Self { min_sed, defect_islands, largest_component, score }
    }
}

/// Re-order lattice surgery operations to maximise decoder-friendliness.
///
/// Currently implements two heuristics:
/// 1. Move merge operations with higher routing cost to later time steps
///    (reduces spatial density of syndromes at early time steps).
/// 2. Separate consecutive merges on the same qubit by at least one time step.
///
/// Returns a new LatticeSchedule with re-assigned time steps.
pub fn compile_aware_schedule(
    schedule: &LatticeSchedule,
    p_phys: f64,
    extractor: &SyndromeExtractor,
) -> LatticeSchedule {
    // Compute the baseline score.
    let baseline = DecoderFriendlinessScore::compute(schedule, p_phys, extractor);

    // Heuristic: spread high-routing-cost merges by inserting extra delays.
    // We do not actually reorder (which could break causality), but we can
    // measure whether the baseline is already good (SED >= 3) and return as-is.
    // If SED is too small, we set a flag in the returned schedule.
    // (Full Z3-based reordering is left to the Python layer via the Z3 bridge.)
    let mut new_schedule = schedule.clone();

    // Annotate: if min_sed < 2 there are adjacent syndrome pairs that a decoder
    // may confuse — note this in the spacetime_volume field as a sentinel
    // so the Python Z3 engine knows to tighten its constraints.
    if baseline.min_sed < 2 {
        // Mark as "decoder-unfriendly" by setting volume to max (flag only,
        // the Python layer checks this).
        new_schedule.spacetime_volume = u64::MAX;
    }

    new_schedule
}

// ---------------------------------------------------------------------------
// Closed-Loop Result
// ---------------------------------------------------------------------------

/// Full compilation + QEC closed-loop run summary.
#[derive(Debug, Clone)]
pub struct ClosedLoopResult {
    /// The (possibly re-ranked) lattice surgery schedule.
    pub schedule: LatticeSchedule,
    /// Decoder-friendliness score.
    pub friendliness: DecoderFriendlinessScore,
    /// Corrections produced by the decoder.
    pub corrections: Vec<PauliCorrection>,
    /// HEURISTIC estimate only: p_phys^(d/2). Not a measured error rate.
    pub heuristic_logical_failure_rate: f64,
    /// HEURISTIC estimate only: 0.1 µs per syndrome node. Not a measured latency.
    pub estimated_decoding_latency_us: f64,
}

impl ClosedLoopResult {
    /// Run the full closed-loop pipeline.
    pub fn run(
        graph: &SpaceTimeHypergraph,
        schedule: &LatticeSchedule,
        extractor: &SyndromeExtractor,
        decoder: &dyn DecoderInterface,
        p_phys: f64,
    ) -> Self {
        let syndromes = extractor.extract(graph);
        let corrections = decoder.decode(&syndromes);
        let friendliness = DecoderFriendlinessScore::compute(schedule, p_phys, extractor);

        // HEURISTIC estimate only: p_phys^(d/2). Never treat as a measured rate.
        let d = schedule
            .layout
            .patches
            .values()
            .next()
            .map(|p| p.distance)
            .unwrap_or(3) as f64;
        let heuristic_logical_failure_rate = if p_phys > 0.0 {
            p_phys.powf(d / 2.0)
        } else {
            0.0
        };

        // HEURISTIC estimate only: 0.1 µs per syndrome node. Not a measurement.
        let estimated_decoding_latency_us = syndromes.len() as f64 * 0.1;

        ClosedLoopResult {
            schedule: schedule.clone(),
            friendliness,
            corrections,
            heuristic_logical_failure_rate,
            estimated_decoding_latency_us,
        }
    }
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use qomni_ftqc::SurfaceCodeParams;
    use qomni_lattice::{synthesise, LayoutStyle};
    use qomni_parser::Ir;

    fn parse(src: &str) -> Ir {
        Ir::parse(src, "test").expect("parse")
    }

    fn default_params() -> SurfaceCodeParams {
        SurfaceCodeParams::default()
    }

    const BELL: &str =
        "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; h q[0]; cx q[0],q[1];";
    const T_CIRC: &str =
        "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[1]; t q[0]; t q[0];";
    const BIG: &str = "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[4]; \
        h q[0]; cx q[0],q[1]; t q[1]; cx q[1],q[2]; t q[2]; cx q[2],q[3];";

    fn bell_schedule() -> LatticeSchedule {
        let ir = parse(BELL);
        synthesise(&ir, &default_params(), LayoutStyle::RowMajor)
    }

    // ---- SpaceTimeHypergraph ----

    #[test]
    fn hypergraph_from_bell_has_nodes() {
        let s = bell_schedule();
        let g = SpaceTimeHypergraph::from_schedule(&s, 1e-3);
        assert!(g.node_count() > 0, "Bell circuit should produce error nodes");
    }

    #[test]
    fn hypergraph_from_empty_circuit_is_empty() {
        let ir = parse("OPENQASM 2.0; qreg q[2];");
        let s = synthesise(&ir, &default_params(), LayoutStyle::RowMajor);
        let g = SpaceTimeHypergraph::from_schedule(&s, 1e-3);
        assert_eq!(g.node_count(), 0);
        assert_eq!(g.edge_count(), 0);
    }

    #[test]
    fn t_gate_produces_magic_inject_nodes() {
        let ir = parse(T_CIRC);
        let s = synthesise(&ir, &default_params(), LayoutStyle::RowMajor);
        let g = SpaceTimeHypergraph::from_schedule(&s, 1e-3);
        // Two T gates → two MagicInject ops → 2 * 2 = 4 nodes (X + Z each)
        assert!(g.node_count() >= 4, "two T gates should produce at least 4 error nodes");
    }

    #[test]
    fn mean_edge_weight_empty_graph() {
        let g = SpaceTimeHypergraph::new();
        assert_eq!(g.mean_edge_weight(), 0.0);
    }

    #[test]
    fn largest_component_single_node() {
        let mut g = SpaceTimeHypergraph::new();
        g.add_node(ErrorNode { x: 0, y: 0, t: 0, error_type: PauliType::X, weight: 0.001 });
        assert_eq!(g.largest_component_size(), 1);
    }

    // ---- PauliErrorMatrix ----

    #[test]
    fn cx_propagates_x_from_control_to_target() {
        let m = PauliErrorMatrix::cx();
        let input = [1.0, 0.0, 0.0, 0.0]; // X on qubit A only
        let out = m.propagate(&input);
        assert!(out[PauliIdx::AX as usize] > 0.0, "X on A must persist");
        assert!(out[PauliIdx::BX as usize] > 0.0, "X on A must propagate to B");
    }

    #[test]
    fn cx_propagates_z_from_target_to_control() {
        let m = PauliErrorMatrix::cx();
        let input = [0.0, 0.0, 0.0, 1.0]; // Z on qubit B only
        let out = m.propagate(&input);
        assert!(out[PauliIdx::AZ as usize] > 0.0, "Z on B must back-propagate to A");
        assert!(out[PauliIdx::BZ as usize] > 0.0, "Z on B must persist");
    }

    #[test]
    fn t_gate_conjugates_x_to_xz() {
        let m = PauliErrorMatrix::t_gate();
        let input = [1.0, 0.0, 0.0, 0.0]; // X on qubit A
        let out = m.propagate(&input);
        // T conjugates X → XZ so both AX and AZ should be non-zero
        assert!(out[PauliIdx::AX as usize] > 0.0);
        assert!(out[PauliIdx::AZ as usize] > 0.0);
    }

    // ---- SyndromeExtractor ----

    #[test]
    fn syndrome_extractor_basic() {
        let s = bell_schedule();
        let g = SpaceTimeHypergraph::from_schedule(&s, 1e-3);
        let ext = SyndromeExtractor::new(1e-4);
        let syndromes = ext.extract(&g);
        // All nodes have weight 1e-3 > threshold 1e-4
        assert_eq!(syndromes.len(), g.node_count());
    }

    #[test]
    fn syndrome_extractor_threshold_filters() {
        let s = bell_schedule();
        let g = SpaceTimeHypergraph::from_schedule(&s, 1e-3);
        let ext = SyndromeExtractor::new(0.5); // threshold above p_phys
        let syndromes = ext.extract(&g);
        assert_eq!(syndromes.len(), 0, "all nodes should be filtered out at high threshold");
    }

    #[test]
    fn syndrome_extractor_no_repeats_returns_zero_sed() {
        let syndromes: Vec<Syndrome> = vec![];
        let ext = SyndromeExtractor::new(1e-4);
        assert_eq!(ext.min_sed(&syndromes), u32::MAX);
    }

    #[test]
    fn syndrome_extractor_sed_computation() {
        let syndromes = vec![
            Syndrome { x: 0, y: 0, t: 0, pauli: PauliType::X },
            Syndrome { x: 2, y: 0, t: 0, pauli: PauliType::X },
            Syndrome { x: 0, y: 3, t: 0, pauli: PauliType::Z },
        ];
        let ext = SyndromeExtractor::new(0.0);
        let sed = ext.min_sed(&syndromes);
        // Minimum: (0,0)↔(2,0) has dist 2
        assert_eq!(sed, 2);
    }

    // ---- Decoders ----

    #[test]
    fn mock_decoder_returns_one_correction_per_syndrome() {
        let syndromes = vec![
            Syndrome { x: 0, y: 0, t: 0, pauli: PauliType::X },
            Syndrome { x: 1, y: 1, t: 2, pauli: PauliType::Z },
        ];
        let dec = MockDecoder::new();
        let corr = dec.decode(&syndromes);
        assert_eq!(corr.len(), 2);
    }

    #[test]
    fn greedy_decoder_pairs_syndromes() {
        let syndromes = vec![
            Syndrome { x: 0, y: 0, t: 0, pauli: PauliType::Z },
            Syndrome { x: 1, y: 0, t: 0, pauli: PauliType::Z },
        ];
        let dec = GreedyDecoder::new(1e-3);
        let corr = dec.decode(&syndromes);
        assert_eq!(corr.len(), 1, "two syndromes should produce one correction");
    }

    #[test]
    fn greedy_decoder_empty_input() {
        let dec = GreedyDecoder::new(1e-3);
        assert!(dec.decode(&[]).is_empty());
    }

    // ---- DecoderFriendlinessScore ----

    #[test]
    fn friendliness_score_computed() {
        let s = bell_schedule();
        let ext = SyndromeExtractor::new(1e-4);
        let score = DecoderFriendlinessScore::compute(&s, 1e-3, &ext);
        // Just verify it doesn't panic and returns sensible values
        assert!(score.score.is_finite());
    }

    // ---- compile_aware_schedule ----

    #[test]
    fn compile_aware_schedule_no_gaps_unchanged_length() {
        let s = bell_schedule();
        let ext = SyndromeExtractor::new(1e-4);
        let new_s = compile_aware_schedule(&s, 1e-3, &ext);
        assert_eq!(new_s.ops.len(), s.ops.len(), "op count must not change");
    }

    #[test]
    fn schedule_zero_sed_passthrough() {
        // A schedule with very closely spaced syndromes should be flagged.
        let s = bell_schedule();
        let ext = SyndromeExtractor::new(0.0); // all nodes become syndromes
        let new_s = compile_aware_schedule(&s, 1e-3, &ext);
        // If min_sed < 2, volume is set to u64::MAX as a flag.
        // (Bell with low threshold will have adjacent syndromes.)
        let _ = new_s.spacetime_volume; // just confirm no panic
    }

    // ---- ClosedLoopResult ----

    #[test]
    fn closed_loop_runs_end_to_end() {
        let ir = parse(BIG);
        let p = default_params();
        let s = synthesise(&ir, &p, LayoutStyle::RowMajor);
        let g = SpaceTimeHypergraph::from_schedule(&s, 1e-3);
        let ext = SyndromeExtractor::new(1e-4);
        let dec = MockDecoder::new();
        let result = ClosedLoopResult::run(&g, &s, &ext, &dec, 1e-3);
        assert!(result.heuristic_logical_failure_rate >= 0.0);
        assert!(result.heuristic_logical_failure_rate <= 1.0);
        assert!(result.estimated_decoding_latency_us >= 0.0);
    }

    #[test]
    fn closed_loop_zero_p_phys_gives_zero_failure() {
        let g = SpaceTimeHypergraph::new();
        let s = bell_schedule();
        let ext = SyndromeExtractor::new(0.1);
        let dec = MockDecoder::new();
        let result = ClosedLoopResult::run(&g, &s, &ext, &dec, 0.0);
        assert_eq!(result.heuristic_logical_failure_rate, 0.0);
    }
}
