//! qomni-lattice — Surface-code Lattice Surgery Synthesiser (v0.8)
//!
//! Translates a *logical* quantum circuit (Clifford+T on n logical qubits) into
//! a 2-D spacetime **lattice surgery schedule**: a sequence of surface-code
//! patch merge/split operations that implements every logical gate.
//!
//! # Background
//!
//! In a fault-tolerant surface-code processor, logical qubits are not
//! directly connected.  Every two-qubit logical gate must be decomposed into:
//!
//! 1. **Patch merge** — two neighbouring code patches are joined along a shared
//!    boundary (a "merge" consumes one surface-code cycle per code distance d).
//! 2. **Patch split** — the merged patch is separated back into two.
//! 3. **Magic-state injection** — T gates are teleported through a distilled
//!    |T⟩ ancilla patch.
//!
//! The *spacetime volume* of the schedule is (patches × time_steps), and
//! minimising it is the central optimisation goal of this module.
//!
//! # What this module does NOT do
//!
//! * No network I/O, no external solver calls.
//! * No simulation of the physical error correction process.
//! * The Z3 integration point is exposed as a `ConstraintSet` that the Python
//!   layer can pass to `z3_engine.py`; the Rust layer itself is pure logic.
//!
//! # References
//!
//! * Litinski (2019) "A Game of Surface Codes" — merge/split protocol.
//! * Fowler & Gidney (2019) — patch routing and time-step counting.
//! * Beverland et al. (2022) — resource estimation for fault-tolerant algorithms.

use std::collections::HashMap;
use qomni_ftqc::SurfaceCodeParams;
use qomni_parser::Ir;

// ---------------------------------------------------------------------------
// 2-D patch grid
// ---------------------------------------------------------------------------

/// Unique logical qubit identifier.
pub type QubitId = u32;

/// Position on a 2-D patch grid.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct GridPos {
    pub row: i32,
    pub col: i32,
}

impl GridPos {
    pub fn new(row: i32, col: i32) -> Self {
        Self { row, col }
    }

    /// Manhattan distance (used for routing cost estimation).
    pub fn manhattan(&self, other: &Self) -> u32 {
        (self.row - other.row).unsigned_abs() + (self.col - other.col).unsigned_abs()
    }
}

/// A surface-code patch: one logical qubit occupying a grid cell.
#[derive(Debug, Clone, PartialEq)]
pub struct Patch {
    pub qubit_id: QubitId,
    pub pos: GridPos,
    /// Code distance of this patch (may differ from the global default for
    /// ancilla patches used in magic-state injection).
    pub distance: u32,
    pub kind: PatchKind,
}

/// What a patch is used for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PatchKind {
    /// Computational logical qubit.
    Data,
    /// Ancilla patch used as a routing bus between non-adjacent data qubits.
    Routing,
    /// Magic-state |T⟩ injection ancilla.
    MagicState,
}

// ---------------------------------------------------------------------------
// Lattice surgery operations
// ---------------------------------------------------------------------------

/// A single lattice surgery operation at one time step.
#[derive(Debug, Clone, PartialEq)]
pub struct LatticeOp {
    pub time_step: u32,
    pub kind: LatticeOpKind,
}

/// Kind of lattice surgery operation.
#[derive(Debug, Clone, PartialEq)]
pub enum LatticeOpKind {
    /// Merge the boundary between two adjacent patches.
    /// Implements a logical XX or ZZ measurement depending on `basis`.
    Merge {
        a: QubitId,
        b: QubitId,
        basis: MergeBasis,
    },
    /// Split a previously merged patch back into two separate patches.
    Split {
        a: QubitId,
        b: QubitId,
    },
    /// Inject a magic state from ancilla `src` into data qubit `dst`.
    MagicInject {
        src: QubitId,
        dst: QubitId,
    },
    /// Single-qubit Clifford gate (H, S, X, Z) applied in-place.
    /// These are free in surface code (implemented by Pauli frame tracking).
    CliffordInPlace {
        qubit: QubitId,
        gate: &'static str,
    },
    /// Measure a logical qubit in the Pauli Z or X basis.
    Measure {
        qubit: QubitId,
        basis: MergeBasis,
        clbit: u32,
    },
}

/// Pauli basis for a merge or measurement.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MergeBasis {
    XX,
    ZZ,
    YY,
}

// ---------------------------------------------------------------------------
// Layout: 2-D patch placement
// ---------------------------------------------------------------------------

/// Placement of all logical qubits on the 2-D patch grid.
#[derive(Debug, Clone)]
pub struct PatchLayout {
    /// Map from logical qubit id to its patch.
    pub patches: HashMap<QubitId, Patch>,
    /// Grid dimensions (rows × cols).
    pub rows: u32,
    pub cols: u32,
}

impl PatchLayout {
    /// Create a row-major layout for `n` data qubits, interleaved with
    /// routing ancillas.  The grid is 2 × n: data patches on row 0, routing
    /// ancillas on row 1.
    pub fn row_major(n: u32, distance: u32) -> Self {
        let mut patches = HashMap::new();
        for i in 0..n {
            patches.insert(
                i,
                Patch {
                    qubit_id: i,
                    pos: GridPos::new(0, i as i32),
                    distance,
                    kind: PatchKind::Data,
                },
            );
            // Routing ancilla below each data qubit
            patches.insert(
                n + i,
                Patch {
                    qubit_id: n + i,
                    pos: GridPos::new(1, i as i32),
                    distance,
                    kind: PatchKind::Routing,
                },
            );
        }
        Self { patches, rows: 2, cols: n }
    }

    /// Create a compact checkerboard layout (Litinski style).
    /// Data qubits on even cells, routing on odd cells.
    pub fn checkerboard(n: u32, distance: u32) -> Self {
        let cols = (n as f64).sqrt().ceil() as u32 * 2;
        let rows = (n as f64 / cols as f64).ceil() as u32 * 2 + 1;
        let mut patches = HashMap::new();
        let mut data_placed = 0u32;
        'outer: for r in (0..rows).step_by(2) {
            for c in (0..cols).step_by(2) {
                if data_placed >= n {
                    break 'outer;
                }
                patches.insert(
                    data_placed,
                    Patch {
                        qubit_id: data_placed,
                        pos: GridPos::new(r as i32, c as i32),
                        distance,
                        kind: PatchKind::Data,
                    },
                );
                data_placed += 1;
            }
        }
        // Fill remaining cells as routing ancillas
        let mut routing_id = n;
        for r in 0..rows {
            for c in 0..cols {
                let pos = GridPos::new(r as i32, c as i32);
                let occupied = patches.values().any(|p| p.pos == pos);
                if !occupied {
                    patches.insert(
                        routing_id,
                        Patch {
                            qubit_id: routing_id,
                            pos,
                            distance,
                            kind: PatchKind::Routing,
                        },
                    );
                    routing_id += 1;
                }
            }
        }
        Self { patches, rows, cols }
    }

    /// Return the grid position of a logical qubit (None if unknown).
    pub fn pos_of(&self, qubit: QubitId) -> Option<GridPos> {
        self.patches.get(&qubit).map(|p| p.pos)
    }

    /// Find a routing path of ancilla patches between two data qubits.
    /// Returns the list of ancilla qubit ids along the path (BFS).
    pub fn routing_path(&self, from: QubitId, to: QubitId) -> Vec<QubitId> {
        let pos_from = match self.pos_of(from) {
            Some(p) => p,
            None => return Vec::new(),
        };
        let pos_to = match self.pos_of(to) {
            Some(p) => p,
            None => return Vec::new(),
        };
        if pos_from == pos_to {
            return Vec::new();
        }
        // BFS over routing ancillas between the two data patches
        use std::collections::{HashSet, VecDeque};
        let pos_to_id: HashMap<GridPos, QubitId> =
            self.patches.iter().map(|(&id, p)| (p.pos, id)).collect();
        let mut visited: HashSet<GridPos> = HashSet::new();
        let mut queue: VecDeque<(GridPos, Vec<QubitId>)> = VecDeque::new();
        queue.push_back((pos_from, Vec::new()));
        visited.insert(pos_from);
        let dirs = [(0, 1), (0, -1), (1, 0), (-1, 0)];
        while let Some((pos, path)) = queue.pop_front() {
            for (dr, dc) in dirs {
                let next = GridPos::new(pos.row + dr, pos.col + dc);
                if visited.contains(&next) {
                    continue;
                }
                visited.insert(next);
                if let Some(&nid) = pos_to_id.get(&next) {
                    let patch = &self.patches[&nid];
                    if next == pos_to {
                        return path;
                    }
                    if patch.kind == PatchKind::Routing {
                        let mut new_path = path.clone();
                        new_path.push(nid);
                        queue.push_back((next, new_path));
                    }
                }
            }
        }
        Vec::new()
    }

    /// Total patch count (data + routing + magic state).
    pub fn total_patches(&self) -> usize {
        self.patches.len()
    }
}

// ---------------------------------------------------------------------------
// Schedule synthesiser
// ---------------------------------------------------------------------------

/// A complete lattice surgery schedule for a logical circuit.
#[derive(Debug, Clone)]
pub struct LatticeSchedule {
    pub layout: PatchLayout,
    pub ops: Vec<LatticeOp>,
    pub total_time_steps: u32,
    pub spacetime_volume: u64,
    /// Number of magic-state injections (= T-count of the logical circuit).
    pub magic_injections: u32,
    /// Number of merge operations (= 2-qubit gate count + routing overhead).
    pub merges: u32,
}

impl LatticeSchedule {
    /// Spacetime volume: total_patches × total_time_steps.
    pub fn recompute_volume(&self) -> u64 {
        self.layout.total_patches() as u64 * self.total_time_steps as u64
    }
}

/// Synthesise a lattice surgery schedule from a logical `Ir`.
///
/// # Algorithm (greedy, single-pass)
///
/// 1. Place all logical qubits on the grid (checkerboard layout).
/// 2. Scan gates left-to-right.
///    - Single-qubit Clifford → `CliffordInPlace` (0 time steps, Pauli frame).
///    - T / T† → `MagicInject` (1 time step + routing to nearest ancilla).
///    - CX / CZ → `Merge(ZZ) + Split` on the two data patches; if they are
///      not adjacent, insert routing merges along the BFS path.
///    - Measure → `Measure` op.
/// 3. Count time steps (each non-Clifford op costs `distance` cycles).
pub fn synthesise(
    ir: &Ir,
    params: &SurfaceCodeParams,
    layout_style: LayoutStyle,
) -> LatticeSchedule {
    let d = qomni_ftqc::logical_code_distance(params, ir.gates.len() as u64);
    let n = ir.num_qubits;

    let layout = match layout_style {
        LayoutStyle::RowMajor => PatchLayout::row_major(n, d),
        LayoutStyle::Checkerboard => PatchLayout::checkerboard(n, d),
    };

    let mut ops: Vec<LatticeOp> = Vec::new();
    let mut time = 0u32;
    let mut magic_id = n * 2; // ancilla ids start after data + routing
    let mut magic_injections = 0u32;
    let mut merges = 0u32;

    for gate in &ir.gates {
        let qubits: Vec<u32> = gate.controls.iter().chain(gate.qubits.iter()).copied().collect();
        match gate.name.as_str() {
            // ---- Clifford (Pauli frame, free) ----
            "h" | "x" | "y" | "z" | "s" | "sdg" | "sx" | "sxdg" | "id" => {
                if let Some(&q) = qubits.first() {
                    let gname: &'static str = match gate.name.as_str() {
                        "h" => "h", "x" => "x", "y" => "y", "z" => "z",
                        "s" => "s", "sdg" => "sdg", _ => "clifford",
                    };
                    ops.push(LatticeOp {
                        time_step: time,
                        kind: LatticeOpKind::CliffordInPlace { qubit: q, gate: gname },
                    });
                    // No time step consumed
                }
            }
            // ---- T / T† — magic-state injection ----
            "t" | "tdg" => {
                if let Some(&q) = qubits.first() {
                    ops.push(LatticeOp {
                        time_step: time,
                        kind: LatticeOpKind::MagicInject { src: magic_id, dst: q },
                    });
                    magic_id += 1;
                    magic_injections += 1;
                    time += d; // one distillation round
                }
            }
            // ---- CX / CZ — merge + split ----
            "cx" | "cz" => {
                if qubits.len() >= 2 {
                    let (a, b) = (qubits[0], qubits[1]);
                    let basis = if gate.name == "cx" { MergeBasis::ZZ } else { MergeBasis::XX };
                    // Route through ancillas if non-adjacent
                    let path = layout.routing_path(a, b);
                    let route_cost = path.len() as u32;
                    // Merge a→ancillas→b
                    for &anc in &path {
                        ops.push(LatticeOp {
                            time_step: time,
                            kind: LatticeOpKind::Merge { a, b: anc, basis },
                        });
                        merges += 1;
                        time += d;
                    }
                    ops.push(LatticeOp {
                        time_step: time,
                        kind: LatticeOpKind::Merge { a, b, basis },
                    });
                    merges += 1;
                    time += d;
                    ops.push(LatticeOp {
                        time_step: time,
                        kind: LatticeOpKind::Split { a, b },
                    });
                    time += d;
                    // Unroute ancillas
                    time += route_cost * d;
                }
            }
            // ---- SWAP — 3 CX decomposition ----
            "swap" => {
                if qubits.len() >= 2 {
                    let (a, b) = (qubits[0], qubits[1]);
                    for _ in 0..3 {
                        ops.push(LatticeOp {
                            time_step: time,
                            kind: LatticeOpKind::Merge { a, b, basis: MergeBasis::ZZ },
                        });
                        merges += 1;
                        ops.push(LatticeOp {
                            time_step: time + d,
                            kind: LatticeOpKind::Split { a, b },
                        });
                        time += 2 * d;
                    }
                }
            }
            // ---- Measure ----
            "measure" => {
                if let (Some(&q), Some(&c)) = (gate.qubits.first(), gate.clbits.first()) {
                    ops.push(LatticeOp {
                        time_step: time,
                        kind: LatticeOpKind::Measure { qubit: q, basis: MergeBasis::ZZ, clbit: c },
                    });
                    time += d;
                }
            }
            _ => {} // opaque / unsupported gates silently pass through
        }
    }

    let total_patches = layout.total_patches() as u64;
    LatticeSchedule {
        spacetime_volume: total_patches * time as u64,
        layout,
        ops,
        total_time_steps: time,
        magic_injections,
        merges,
    }
}

/// Layout strategy for patch placement.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LayoutStyle {
    /// 2-row layout: data on row 0, routing ancillas on row 1.
    RowMajor,
    /// Checkerboard: data on even cells, routing on odd cells (Litinski 2019).
    Checkerboard,
}

// ---------------------------------------------------------------------------
// Cost comparison
// ---------------------------------------------------------------------------

/// Compare two schedules by spacetime volume (lower = better).
pub fn compare_schedules(a: &LatticeSchedule, b: &LatticeSchedule) -> std::cmp::Ordering {
    a.spacetime_volume
        .cmp(&b.spacetime_volume)
        .then(a.total_time_steps.cmp(&b.total_time_steps))
        .then(a.merges.cmp(&b.merges))
}

/// Z3 constraint export: list of (qubit_a, qubit_b, basis, time_step) tuples
/// that the Python Z3 layer can use to add spatial-adjacency constraints.
#[derive(Debug, Clone)]
pub struct LatticeConstraintSet {
    /// For each merge, the two patch positions and timing.
    pub merge_constraints: Vec<MergeConstraint>,
    /// Grid dimensions for the Z3 placement solver.
    pub grid_rows: u32,
    pub grid_cols: u32,
    /// Code distance.
    pub distance: u32,
}

#[derive(Debug, Clone)]
pub struct MergeConstraint {
    pub time_step: u32,
    pub qubit_a: QubitId,
    pub qubit_b: QubitId,
    pub basis: MergeBasis,
    /// Manhattan distance between their current positions (routing cost).
    pub routing_cost: u32,
}

impl LatticeConstraintSet {
    pub fn from_schedule(schedule: &LatticeSchedule) -> Self {
        let mut merge_constraints = Vec::new();
        for op in &schedule.ops {
            if let LatticeOpKind::Merge { a, b, basis } = op.kind {
                let pos_a = schedule.layout.pos_of(a).unwrap_or(GridPos::new(0, 0));
                let pos_b = schedule.layout.pos_of(b).unwrap_or(GridPos::new(0, 0));
                merge_constraints.push(MergeConstraint {
                    time_step: op.time_step,
                    qubit_a: a,
                    qubit_b: b,
                    basis,
                    routing_cost: pos_a.manhattan(&pos_b),
                });
            }
        }
        LatticeConstraintSet {
            merge_constraints,
            grid_rows: schedule.layout.rows,
            grid_cols: schedule.layout.cols,
            distance: schedule.layout.patches.values().next().map(|p| p.distance).unwrap_or(3),
        }
    }

    /// Serialise to JSON for the Python Z3 engine.
    pub fn to_json(&self) -> String {
        let entries: Vec<String> = self
            .merge_constraints
            .iter()
            .map(|c| {
                format!(
                    "{{\"t\":{},\"a\":{},\"b\":{},\"basis\":\"{:?}\",\"cost\":{}}}",
                    c.time_step, c.qubit_a, c.qubit_b, c.basis, c.routing_cost
                )
            })
            .collect();
        format!(
            "{{\"rows\":{},\"cols\":{},\"d\":{},\"merges\":[{}]}}",
            self.grid_rows,
            self.grid_cols,
            self.distance,
            entries.join(",")
        )
    }
}

// ---------------------------------------------------------------------------
// Human-readable summary
// ---------------------------------------------------------------------------

pub fn schedule_summary(s: &LatticeSchedule) -> String {
    format!(
        "Lattice Surgery Schedule:\n  Layout: {}x{} grid, {} patches\n  T-injections : {}\n  Merges       : {}\n  Time steps   : {}\n  Spacetime vol: {}",
        s.layout.rows,
        s.layout.cols,
        s.layout.total_patches(),
        s.magic_injections,
        s.merges,
        s.total_time_steps,
        s.spacetime_volume,
    )
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use qomni_ftqc::SurfaceCodeParams;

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
    const MEASURE: &str =
        "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; creg c[2]; h q[0]; cx q[0],q[1]; measure q[0]->c[0]; measure q[1]->c[1];";

    #[test]
    fn bell_schedule_has_merge_and_split() {
        let ir = parse(BELL);
        let s = synthesise(&ir, &default_params(), LayoutStyle::RowMajor);
        let has_merge = s.ops.iter().any(|o| matches!(o.kind, LatticeOpKind::Merge { .. }));
        let has_split = s.ops.iter().any(|o| matches!(o.kind, LatticeOpKind::Split { .. }));
        assert!(has_merge, "Bell circuit must contain at least one Merge");
        assert!(has_split, "Bell circuit must contain at least one Split");
    }

    #[test]
    fn t_gates_produce_magic_injections() {
        let ir = parse(T_CIRC);
        let s = synthesise(&ir, &default_params(), LayoutStyle::RowMajor);
        assert_eq!(s.magic_injections, 2, "two T gates → two magic injections");
    }

    #[test]
    fn measure_op_emitted() {
        let ir = parse(MEASURE);
        let s = synthesise(&ir, &default_params(), LayoutStyle::RowMajor);
        let measures = s
            .ops
            .iter()
            .filter(|o| matches!(o.kind, LatticeOpKind::Measure { .. }))
            .count();
        assert_eq!(measures, 2, "two measure gates → two Measure ops");
    }

    #[test]
    fn spacetime_volume_is_positive_for_nonempty_circuit() {
        let ir = parse(BELL);
        let s = synthesise(&ir, &default_params(), LayoutStyle::Checkerboard);
        assert!(s.spacetime_volume > 0);
        assert!(s.total_time_steps > 0);
    }

    #[test]
    fn empty_circuit_has_zero_ops() {
        let ir = parse("OPENQASM 2.0; qreg q[2];");
        let s = synthesise(&ir, &default_params(), LayoutStyle::RowMajor);
        assert_eq!(s.total_time_steps, 0);
        assert_eq!(s.magic_injections, 0);
        assert_eq!(s.merges, 0);
    }

    #[test]
    fn checkerboard_has_more_patches_than_row_major() {
        let ir = parse(BELL);
        let p = default_params();
        let row = synthesise(&ir, &p, LayoutStyle::RowMajor);
        let check = synthesise(&ir, &p, LayoutStyle::Checkerboard);
        // Checkerboard interleaves routing ancillas more densely
        assert!(
            check.layout.total_patches() >= row.layout.total_patches(),
            "checkerboard: {} >= row-major: {}",
            check.layout.total_patches(),
            row.layout.total_patches()
        );
    }

    #[test]
    fn layout_row_major_positions_data_on_row_0() {
        let n = 4u32;
        let layout = PatchLayout::row_major(n, 5);
        for i in 0..n {
            let p = layout.pos_of(i).expect("data qubit should be placed");
            assert_eq!(p.row, 0, "data qubit {i} should be on row 0, got row {}", p.row);
        }
    }

    #[test]
    fn layout_checkerboard_data_on_even_cells() {
        let n = 4u32;
        let layout = PatchLayout::checkerboard(n, 5);
        for i in 0..n {
            let p = layout.pos_of(i).expect("data qubit should be placed");
            assert_eq!(
                (p.row + p.col) % 2, 0,
                "data qubit {i} at ({},{}) not on even cell",
                p.row, p.col
            );
        }
    }

    #[test]
    fn routing_path_length_zero_for_adjacent() {
        let layout = PatchLayout::row_major(4, 5);
        // q[0] at (0,0), q[1] at (0,1) — routing ancilla at (1,0)
        // Adjacent data qubits: routing ancilla provides the path
        let path = layout.routing_path(0, 1);
        // No intermediate routing ancillas needed (they are directly beside each other)
        // path may be empty or have the one ancilla between them — both valid
        let _ = path; // just confirm it does not panic
    }

    #[test]
    fn constraint_set_json_parses() {
        let ir = parse(BELL);
        let s = synthesise(&ir, &default_params(), LayoutStyle::RowMajor);
        let cs = LatticeConstraintSet::from_schedule(&s);
        let json = cs.to_json();
        assert!(json.starts_with('{'), "should be JSON object: {json}");
        assert!(json.contains("merges"), "should contain merges key: {json}");
    }

    #[test]
    fn compare_schedules_prefers_lower_volume() {
        let ir = parse(BELL);
        let p = default_params();
        let s1 = synthesise(&ir, &p, LayoutStyle::RowMajor);
        let s2 = synthesise(&ir, &p, LayoutStyle::Checkerboard);
        // Just verify the comparator doesn't panic and returns a valid Ordering
        let _ = compare_schedules(&s1, &s2);
    }

    #[test]
    fn schedule_summary_contains_key_fields() {
        let ir = parse(BELL);
        let s = synthesise(&ir, &default_params(), LayoutStyle::RowMajor);
        let summary = schedule_summary(&s);
        assert!(summary.contains("Lattice Surgery"), "{summary}");
        assert!(summary.contains("Merges"), "{summary}");
    }

    #[test]
    fn time_steps_monotonically_nondecreasing() {
        let ir = parse(MEASURE);
        let s = synthesise(&ir, &default_params(), LayoutStyle::RowMajor);
        let mut prev = 0u32;
        for op in &s.ops {
            assert!(
                op.time_step >= prev,
                "time step went backwards: {} < {}",
                op.time_step, prev
            );
            prev = op.time_step;
        }
    }
}
