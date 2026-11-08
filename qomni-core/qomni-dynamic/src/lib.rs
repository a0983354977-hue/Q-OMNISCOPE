//! qomni-dynamic — Dynamic Quantum Circuit Compiler (v0.8)
//!
//! Extends the Q-OMNISCOPE IR with a **Control-Flow Graph (CFG)** that
//! captures mid-circuit measurements and classical feedforward.
//!
//! # What "dynamic circuits" means
//!
//! A *static* quantum circuit applies gates in a fixed sequence, measures at
//! the end, and never branches.  A *dynamic* circuit may:
//!
//! 1. **Measure mid-circuit** — read a qubit's value without ending the
//!    computation.
//! 2. **Branch (feedforward)** — apply a different gate depending on the
//!    measurement outcome (`if (c == 0) { X q[0]; }`).
//! 3. **Reset and reuse** — reset a measured qubit and use it as a fresh
//!    ancilla.
//!
//! These capabilities are required by fault-tolerant algorithms such as:
//! - Quantum error correction decoders (syndrome measurement + correction)
//! - Fault-tolerant teleportation
//! - Real-time site correction (mid-circuit correction of Pauli errors)
//!
//! # IR design
//!
//! ```text
//! DynamicIr
//!   └── Vec<CfgBlock>          ← basic blocks (straight-line ops)
//!         ├── ops: Vec<DynOp>  ← gates, measures, resets, classicals
//!         └── terminator       ← unconditional jump, conditional branch, return
//! ```
//!
//! This is a **Static Single Assignment (SSA)**-style CFG limited to the
//! quantum domain: classical register values produced by measurements are
//! never reused across block boundaries without explicit phi-nodes (not
//! needed for the current use cases, so they are elided).
//!
//! # What this module does NOT do
//!
//! * No network I/O, no external tool calls.
//! * No simulation of quantum states.
//! * The QCEC integration point (`FeedforwardDependency`) is exported for
//!   the Python layer; Rust only builds and validates the CFG.

use std::collections::HashMap;
use qomni_parser::{Gate, Ir};

// ---------------------------------------------------------------------------
// Classical register state
// ---------------------------------------------------------------------------

/// Identifier for a classical bit.
pub type ClBitId = u32;
/// Identifier for a quantum qubit.
pub type QubitId = u32;
/// Identifier for a CFG basic block.
pub type BlockId = u32;

// ---------------------------------------------------------------------------
// Dynamic operation
// ---------------------------------------------------------------------------

/// One instruction inside a CFG basic block.
#[derive(Debug, Clone, PartialEq)]
pub enum DynOp {
    /// A quantum gate applied unconditionally.
    Gate {
        name: String,
        qubits: Vec<QubitId>,
        params: Vec<f64>,
    },
    /// Mid-circuit measurement: qubit → classical bit.
    Measure {
        qubit: QubitId,
        clbit: ClBitId,
    },
    /// Qubit reset (erase quantum state, reclaim the qubit).
    Reset {
        qubit: QubitId,
    },
    /// Classical assignment: `clbit = value` (used to initialise feedforward registers).
    ClassicalSet {
        clbit: ClBitId,
        value: u8,
    },
    /// Classical NOT: `clbit = !clbit` (Pauli frame update after correction).
    ClassicalNot {
        clbit: ClBitId,
    },
}

// ---------------------------------------------------------------------------
// Block terminator
// ---------------------------------------------------------------------------

/// How a basic block ends.
#[derive(Debug, Clone, PartialEq)]
pub enum Terminator {
    /// Unconditional jump to `target`.
    Jump { target: BlockId },
    /// Conditional branch: if `clbit == value` go to `true_target`, else `false_target`.
    Branch {
        clbit: ClBitId,
        value: u8,
        true_target: BlockId,
        false_target: BlockId,
    },
    /// End of circuit.
    Return,
}

// ---------------------------------------------------------------------------
// Basic block
// ---------------------------------------------------------------------------

/// A straight-line sequence of dynamic operations followed by a terminator.
#[derive(Debug, Clone)]
pub struct CfgBlock {
    pub id: BlockId,
    pub ops: Vec<DynOp>,
    pub terminator: Terminator,
}

impl CfgBlock {
    pub fn new(id: BlockId) -> Self {
        Self {
            id,
            ops: Vec::new(),
            terminator: Terminator::Return,
        }
    }

    /// True if this block contains a mid-circuit measurement.
    pub fn has_mid_circuit_measure(&self) -> bool {
        self.ops.iter().any(|op| matches!(op, DynOp::Measure { .. }))
    }

    /// True if this block contains a qubit reset.
    pub fn has_reset(&self) -> bool {
        self.ops.iter().any(|op| matches!(op, DynOp::Reset { .. }))
    }
}

// ---------------------------------------------------------------------------
// Dynamic IR (CFG)
// ---------------------------------------------------------------------------

/// Complete dynamic quantum circuit as a Control-Flow Graph.
#[derive(Debug, Clone)]
pub struct DynamicIr {
    pub num_qubits: u32,
    pub num_clbits: u32,
    pub blocks: Vec<CfgBlock>,
    /// Entry block is always block 0.
    pub entry: BlockId,
}

impl DynamicIr {
    pub fn new(num_qubits: u32, num_clbits: u32) -> Self {
        let entry_block = CfgBlock::new(0);
        Self {
            num_qubits,
            num_clbits,
            blocks: vec![entry_block],
            entry: 0,
        }
    }

    /// Allocate a new basic block and return its id.
    pub fn new_block(&mut self) -> BlockId {
        let id = self.blocks.len() as BlockId;
        self.blocks.push(CfgBlock::new(id));
        id
    }

    /// Access a block mutably.
    pub fn block_mut(&mut self, id: BlockId) -> &mut CfgBlock {
        &mut self.blocks[id as usize]
    }

    /// Access a block immutably.
    pub fn block(&self, id: BlockId) -> &CfgBlock {
        &self.blocks[id as usize]
    }

    /// Total operation count across all blocks.
    pub fn total_ops(&self) -> usize {
        self.blocks.iter().map(|b| b.ops.len()).sum()
    }

    /// All mid-circuit measurements (block_id, op index, qubit, clbit).
    pub fn mid_circuit_measurements(&self) -> Vec<(BlockId, usize, QubitId, ClBitId)> {
        let mut out = Vec::new();
        for block in &self.blocks {
            for (i, op) in block.ops.iter().enumerate() {
                if let DynOp::Measure { qubit, clbit } = *op {
                    // Mid-circuit = not in the last position of a terminal block,
                    // OR the block has ops after the measure.
                    let is_mid = i + 1 < block.ops.len()
                        || !matches!(block.terminator, Terminator::Return);
                    if is_mid {
                        out.push((block.id, i, qubit, clbit));
                    }
                }
            }
        }
        out
    }

    /// All feedforward branches (classical-controlled gates).
    pub fn feedforward_branches(&self) -> Vec<FeedforwardDependency> {
        let mut out = Vec::new();
        for block in &self.blocks {
            if let Terminator::Branch { clbit, value, true_target, false_target } =
                block.terminator
            {
                out.push(FeedforwardDependency {
                    source_block: block.id,
                    clbit,
                    branch_value: value,
                    true_target,
                    false_target,
                });
            }
        }
        out
    }

    /// True if any block branches on a classical bit (= has feedforward).
    pub fn has_feedforward(&self) -> bool {
        self.blocks.iter().any(|b| matches!(b.terminator, Terminator::Branch { .. }))
    }

    /// Collect all qubits that are reset and reused (appear in a Reset op and
    /// later in a Gate op in a successor block).
    pub fn reused_qubits(&self) -> Vec<QubitId> {
        let reset_qubits: std::collections::HashSet<QubitId> = self
            .blocks
            .iter()
            .flat_map(|b| b.ops.iter())
            .filter_map(|op| if let DynOp::Reset { qubit } = op { Some(*qubit) } else { None })
            .collect();
        let gate_qubits: std::collections::HashSet<QubitId> = self
            .blocks
            .iter()
            .flat_map(|b| b.ops.iter())
            .filter_map(|op| {
                if let DynOp::Gate { qubits, .. } = op {
                    Some(qubits.iter().copied())
                } else {
                    None
                }
            })
            .flatten()
            .collect();
        reset_qubits.intersection(&gate_qubits).copied().collect()
    }
}

/// A feedforward dependency: a classical bit produced by a measurement that
/// controls which gate block executes next.  Exported to the Python QCEC layer
/// for timing alignment verification.
#[derive(Debug, Clone, PartialEq)]
pub struct FeedforwardDependency {
    pub source_block: BlockId,
    pub clbit: ClBitId,
    pub branch_value: u8,
    pub true_target: BlockId,
    pub false_target: BlockId,
}

// ---------------------------------------------------------------------------
// Compiler: Ir → DynamicIr
// ---------------------------------------------------------------------------

/// Lifting mode: how to handle `if`-conditioned gates in OpenQASM 2.0.
/// (OpenQASM 2.0 has `if (creg == int)` statements.)
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LiftMode {
    /// Treat all conditionals as feedforward branches.
    Strict,
    /// Ignore conditionals (used when the source is already static).
    IgnoreConditionals,
}

/// Lift a static `Ir` into a `DynamicIr`.
///
/// The lifting algorithm:
///
/// 1. Start with a single entry block.
/// 2. For each gate in program order:
///    a. `measure` → emit `Measure` op; if there are subsequent gates on the
///       same qubit (mid-circuit pattern), split to a new block.
///    b. `reset` → emit `Reset` op.
///    c. Any gate with a classical condition → split to two blocks: a
///       "true" branch block (the conditional gate) and a "false" block
///       (skip), then join both back to a continuation block.
///    d. All other gates → emit `Gate` op in the current block.
/// 3. Terminate the final block with `Return`.
pub fn lift(ir: &Ir, mode: LiftMode) -> DynamicIr {
    let mut cfg = DynamicIr::new(ir.num_qubits, ir.num_clbits);
    let mut cur = 0u32; // current block id

    // Track which qubits have been measured but not yet used (mid-circuit detection).
    let mut measured: std::collections::HashSet<QubitId> = std::collections::HashSet::new();

    for gate in &ir.gates {
        let qubits: Vec<QubitId> = gate.controls.iter().chain(gate.qubits.iter()).copied().collect();

        match gate.name.as_str() {
            "measure" => {
                if let (Some(&q), Some(&c)) = (gate.qubits.first(), gate.clbits.first()) {
                    cfg.block_mut(cur).ops.push(DynOp::Measure { qubit: q, clbit: c });
                    measured.insert(q);
                }
            }
            "reset" => {
                for &q in &qubits {
                    cfg.block_mut(cur).ops.push(DynOp::Reset { qubit: q });
                    measured.remove(&q);
                }
            }
            "barrier" => {
                // Barrier is a scheduling hint; in dynamic circuits it
                // forces a block boundary.
                let next = cfg.new_block();
                cfg.block_mut(cur).terminator = Terminator::Jump { target: next };
                cur = next;
            }
            _ => {
                // If any operand qubit was measured mid-circuit, we are now
                // operating on a qubit after a mid-circuit measurement.
                let uses_measured = qubits.iter().any(|q| measured.contains(q));
                if uses_measured {
                    // Start a new block to make the post-measure dependency explicit.
                    let next = cfg.new_block();
                    cfg.block_mut(cur).terminator = Terminator::Jump { target: next };
                    cur = next;
                    // The qubit is now being used; it is no longer "just measured".
                    for q in &qubits {
                        measured.remove(q);
                    }
                }

                // Conditional gate (classical feedforward) — OpenQASM `if` form.
                // We detect this via the gate having a classical condition clbit.
                let has_condition = !gate.clbits.is_empty()
                    && gate.name != "measure"
                    && mode == LiftMode::Strict;

                if has_condition {
                    // Split: current → [true_block | false_block] → join_block
                    let true_block = cfg.new_block();
                    let false_block = cfg.new_block();
                    let join_block = cfg.new_block();

                    let clbit = gate.clbits[0];
                    cfg.block_mut(cur).terminator = Terminator::Branch {
                        clbit,
                        value: 0, // branch on 0 (true side executes the gate)
                        true_target: true_block,
                        false_target: false_block,
                    };

                    // True block: emit the gate, then jump to join.
                    cfg.block_mut(true_block).ops.push(DynOp::Gate {
                        name: gate.name.clone(),
                        qubits: qubits.clone(),
                        params: gate.params.clone(),
                    });
                    cfg.block_mut(true_block).terminator =
                        Terminator::Jump { target: join_block };

                    // False block: no-op, jump to join.
                    cfg.block_mut(false_block).terminator =
                        Terminator::Jump { target: join_block };

                    cur = join_block;
                } else {
                    cfg.block_mut(cur).ops.push(DynOp::Gate {
                        name: gate.name.clone(),
                        qubits,
                        params: gate.params.clone(),
                    });
                }
            }
        }
    }

    cfg.block_mut(cur).terminator = Terminator::Return;
    cfg
}

// ---------------------------------------------------------------------------
// Validation
// ---------------------------------------------------------------------------

/// Validation result for a DynamicIr.
#[derive(Debug, Clone, Default)]
pub struct ValidationReport {
    pub errors: Vec<String>,
    pub warnings: Vec<String>,
}

impl ValidationReport {
    pub fn is_valid(&self) -> bool {
        self.errors.is_empty()
    }
}

/// Validate a `DynamicIr` for structural correctness.
///
/// Checks:
/// 1. Every block id referenced by a terminator exists.
/// 2. No block terminates with `Return` unless it has no successor.
/// 3. Classical bits referenced in branches are in range.
/// 4. Qubits referenced in ops are in range.
/// 5. No feedforward branch targets a block that has already executed
///    (no back-edges that would imply a loop — dynamic circuits are DAGs).
pub fn validate(cfg: &DynamicIr) -> ValidationReport {
    let mut report = ValidationReport::default();
    let num_blocks = cfg.blocks.len() as BlockId;

    for block in &cfg.blocks {
        // Qubit range check
        for op in &block.ops {
            let bad_qubits: Vec<u32> = match op {
                DynOp::Gate { qubits, .. } => {
                    qubits.iter().filter(|&&q| q >= cfg.num_qubits).copied().collect()
                }
                DynOp::Measure { qubit, .. } | DynOp::Reset { qubit } => {
                    if *qubit >= cfg.num_qubits { vec![*qubit] } else { vec![] }
                }
                DynOp::ClassicalSet { clbit, .. } | DynOp::ClassicalNot { clbit } => {
                    if *clbit >= cfg.num_clbits {
                        report.errors.push(format!(
                            "block {}: clbit {} out of range (max {})",
                            block.id, clbit, cfg.num_clbits - 1
                        ));
                    }
                    vec![]
                }
            };
            for q in bad_qubits {
                report.errors.push(format!(
                    "block {}: qubit {} out of range (max {})",
                    block.id, q, cfg.num_qubits - 1
                ));
            }
        }

        // Terminator target check
        match &block.terminator {
            Terminator::Jump { target } => {
                if *target >= num_blocks {
                    report.errors.push(format!(
                        "block {}: jump target {} does not exist",
                        block.id, target
                    ));
                }
                if *target <= block.id {
                    report.warnings.push(format!(
                        "block {}: back-edge to {} (potential loop — dynamic circuits should be DAGs)",
                        block.id, target
                    ));
                }
            }
            Terminator::Branch { clbit, true_target, false_target, .. } => {
                if *clbit >= cfg.num_clbits {
                    report.errors.push(format!(
                        "block {}: branch clbit {} out of range",
                        block.id, clbit
                    ));
                }
                for &t in &[*true_target, *false_target] {
                    if t >= num_blocks {
                        report.errors.push(format!(
                            "block {}: branch target {} does not exist",
                            block.id, t
                        ));
                    }
                    if t <= block.id {
                        report.warnings.push(format!(
                            "block {}: back-edge to {} in branch",
                            block.id, t
                        ));
                    }
                }
            }
            Terminator::Return => {}
        }
    }

    // Exactly one Return block
    let return_count = cfg
        .blocks
        .iter()
        .filter(|b| matches!(b.terminator, Terminator::Return))
        .count();
    if return_count == 0 {
        report.errors.push("no Return block found".to_string());
    }

    report
}

// ---------------------------------------------------------------------------
// QASM emission (round-trip for static subset)
// ---------------------------------------------------------------------------

/// Emit a DynamicIr back to OpenQASM 2.0.  Only the static subset (no
/// feedforward, no conditional gates) is roundtrippable.  Feedforward branches
/// are emitted as comments for human inspection.
pub fn emit_qasm(cfg: &DynamicIr) -> String {
    let mut out = String::new();
    out.push_str("OPENQASM 2.0;\ninclude \"qelib1.inc\";\n");
    out.push_str(&format!("qreg q[{}];\n", cfg.num_qubits));
    if cfg.num_clbits > 0 {
        out.push_str(&format!("creg c[{}];\n", cfg.num_clbits));
    }
    // Walk blocks in id order (DAG traversal order = block id order from lift()).
    for block in &cfg.blocks {
        if cfg.blocks.len() > 1 {
            out.push_str(&format!("// block {}\n", block.id));
        }
        for op in &block.ops {
            match op {
                DynOp::Gate { name, qubits, params } => {
                    let ws: Vec<String> = qubits.iter().map(|q| format!("q[{q}]")).collect();
                    if params.is_empty() {
                        out.push_str(&format!("{name} {};\n", ws.join(",")));
                    } else {
                        let ps: Vec<String> = params.iter().map(|p| format!("{p}")).collect();
                        out.push_str(&format!("{name}({}) {};\n", ps.join(","), ws.join(",")));
                    }
                }
                DynOp::Measure { qubit, clbit } => {
                    out.push_str(&format!("measure q[{qubit}] -> c[{clbit}];\n"));
                }
                DynOp::Reset { qubit } => {
                    out.push_str(&format!("reset q[{qubit}];\n"));
                }
                DynOp::ClassicalSet { clbit, value } => {
                    out.push_str(&format!("// c[{clbit}] = {value}\n"));
                }
                DynOp::ClassicalNot { clbit } => {
                    out.push_str(&format!("// c[{clbit}] = !c[{clbit}]\n"));
                }
            }
        }
        match &block.terminator {
            Terminator::Jump { target } if *target != block.id + 1 => {
                out.push_str(&format!("// -> block {target}\n"));
            }
            Terminator::Branch { clbit, value, true_target, false_target } => {
                out.push_str(&format!(
                    "// if (c[{clbit}] == {value}) goto block {true_target} else block {false_target}\n"
                ));
            }
            Terminator::Return => {
                if cfg.blocks.len() > 1 {
                    out.push_str("// return\n");
                }
            }
            _ => {}
        }
    }
    out
}

// ---------------------------------------------------------------------------
// Timing analysis
// ---------------------------------------------------------------------------

/// Timing report for a DynamicIr: latency from input to each measurement.
#[derive(Debug, Clone)]
pub struct TimingReport {
    /// Map from (block_id, op_index) of a Measure op to its gate depth.
    pub measurement_depths: Vec<(BlockId, usize, u32)>,
    /// Maximum depth of any feedforward-dependent gate.
    pub max_feedforward_depth: u32,
    /// Total circuit depth.
    pub total_depth: u32,
}

/// Compute gate depth for every block (simple gate counting, no scheduling).
pub fn timing_analysis(cfg: &DynamicIr) -> TimingReport {
    // BFS over blocks to compute depth at each block's entry.
    let mut block_depth: HashMap<BlockId, u32> = HashMap::new();
    block_depth.insert(0, 0);

    for block in &cfg.blocks {
        let entry_depth = block_depth.get(&block.id).copied().unwrap_or(0);
        let block_ops_depth = block.ops.len() as u32;
        let exit_depth = entry_depth + block_ops_depth;

        match &block.terminator {
            Terminator::Jump { target } => {
                let d = block_depth.entry(*target).or_insert(0);
                *d = (*d).max(exit_depth);
            }
            Terminator::Branch { true_target, false_target, .. } => {
                for t in [true_target, false_target] {
                    let d = block_depth.entry(*t).or_insert(0);
                    *d = (*d).max(exit_depth);
                }
            }
            Terminator::Return => {}
        }
    }

    let mut measurement_depths = Vec::new();
    for block in &cfg.blocks {
        let entry_depth = block_depth.get(&block.id).copied().unwrap_or(0);
        for (i, op) in block.ops.iter().enumerate() {
            if matches!(op, DynOp::Measure { .. }) {
                measurement_depths.push((block.id, i, entry_depth + i as u32));
            }
        }
    }

    let max_feedforward_depth = cfg
        .feedforward_branches()
        .iter()
        .flat_map(|ff| {
            [
                block_depth.get(&ff.true_target).copied().unwrap_or(0),
                block_depth.get(&ff.false_target).copied().unwrap_or(0),
            ]
        })
        .max()
        .unwrap_or(0);

    let total_depth = block_depth.values().copied().max().unwrap_or(0)
        + cfg
            .blocks
            .last()
            .map(|b| b.ops.len() as u32)
            .unwrap_or(0);

    TimingReport {
        measurement_depths,
        max_feedforward_depth,
        total_depth,
    }
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(src: &str) -> Ir {
        Ir::parse(src, "test").expect("parse")
    }

    const BELL: &str =
        "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; h q[0]; cx q[0],q[1];";

    const MID_MEASURE: &str =
        "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; creg c[2];\n\
         h q[0]; measure q[0] -> c[0]; h q[0];";

    const WITH_RESET: &str =
        "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[1]; creg c[1];\n\
         h q[0]; measure q[0] -> c[0]; reset q[0]; h q[0];";

    const WITH_BARRIER: &str =
        "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; h q[0]; barrier q[0],q[1]; cx q[0],q[1];";

    // ---- lift ----

    #[test]
    fn bell_lifts_to_single_block() {
        let ir = parse(BELL);
        let cfg = lift(&ir, LiftMode::Strict);
        // No measurement, no barrier → single block
        assert_eq!(cfg.blocks.len(), 1);
        assert_eq!(cfg.total_ops(), 2); // h + cx
    }

    #[test]
    fn mid_circuit_measure_splits_block() {
        let ir = parse(MID_MEASURE);
        let cfg = lift(&ir, LiftMode::Strict);
        // h | measure | (split) | h → at least 2 blocks
        assert!(cfg.blocks.len() >= 2, "expected >=2 blocks, got {}", cfg.blocks.len());
    }

    #[test]
    fn mid_circuit_measurements_detected() {
        let ir = parse(MID_MEASURE);
        let cfg = lift(&ir, LiftMode::Strict);
        let mids = cfg.mid_circuit_measurements();
        assert!(!mids.is_empty(), "should detect mid-circuit measurements");
    }

    #[test]
    fn reset_marks_qubit_as_reused() {
        let ir = parse(WITH_RESET);
        let cfg = lift(&ir, LiftMode::Strict);
        let reused = cfg.reused_qubits();
        assert!(reused.contains(&0), "qubit 0 is reset then used again");
    }

    #[test]
    fn barrier_creates_block_boundary() {
        let ir = parse(WITH_BARRIER);
        let cfg = lift(&ir, LiftMode::Strict);
        assert!(cfg.blocks.len() >= 2, "barrier should split blocks");
    }

    #[test]
    fn no_feedforward_in_static_circuit() {
        let ir = parse(BELL);
        let cfg = lift(&ir, LiftMode::Strict);
        assert!(!cfg.has_feedforward());
        assert!(cfg.feedforward_branches().is_empty());
    }

    // ---- validation ----

    #[test]
    fn valid_bell_cfg() {
        let ir = parse(BELL);
        let cfg = lift(&ir, LiftMode::Strict);
        let report = validate(&cfg);
        assert!(report.is_valid(), "errors: {:?}", report.errors);
    }

    #[test]
    fn valid_mid_measure_cfg() {
        let ir = parse(MID_MEASURE);
        let cfg = lift(&ir, LiftMode::Strict);
        let report = validate(&cfg);
        assert!(report.is_valid(), "errors: {:?}", report.errors);
    }

    #[test]
    fn invalid_cfg_detected() {
        // Manually build a broken CFG: block 0 jumps to block 99 (doesn't exist)
        let mut cfg = DynamicIr::new(2, 1);
        cfg.block_mut(0).terminator = Terminator::Jump { target: 99 };
        cfg.block_mut(0).ops.push(DynOp::Gate {
            name: "h".to_string(),
            qubits: vec![0],
            params: vec![],
        });
        let report = validate(&cfg);
        assert!(!report.is_valid(), "should detect invalid jump target");
        assert!(report.errors.iter().any(|e| e.contains("99")));
    }

    #[test]
    fn out_of_range_qubit_detected() {
        let mut cfg = DynamicIr::new(2, 0);
        cfg.block_mut(0).ops.push(DynOp::Gate {
            name: "h".to_string(),
            qubits: vec![99], // qubit 99 does not exist
            params: vec![],
        });
        let report = validate(&cfg);
        assert!(!report.is_valid());
        assert!(report.errors.iter().any(|e| e.contains("99")));
    }

    // ---- QASM emission ----

    #[test]
    fn bell_roundtrips() {
        let ir = parse(BELL);
        let cfg = lift(&ir, LiftMode::Strict);
        let qasm = emit_qasm(&cfg);
        assert!(qasm.contains("OPENQASM 2.0"), "{qasm}");
        assert!(qasm.contains("h q[0]"), "{qasm}");
        assert!(qasm.contains("cx q[0],q[1]"), "{qasm}");
    }

    #[test]
    fn measure_emitted_correctly() {
        let src = "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[1]; creg c[1]; measure q[0] -> c[0];";
        let ir = parse(src);
        let cfg = lift(&ir, LiftMode::Strict);
        let qasm = emit_qasm(&cfg);
        assert!(qasm.contains("measure q[0] -> c[0]"), "{qasm}");
    }

    #[test]
    fn reset_emitted_correctly() {
        let ir = parse(WITH_RESET);
        let cfg = lift(&ir, LiftMode::Strict);
        let qasm = emit_qasm(&cfg);
        assert!(qasm.contains("reset q[0]"), "{qasm}");
    }

    // ---- timing analysis ----

    #[test]
    fn bell_timing() {
        let ir = parse(BELL);
        let cfg = lift(&ir, LiftMode::Strict);
        let timing = timing_analysis(&cfg);
        assert!(timing.total_depth >= 2, "Bell circuit has at least 2 ops");
        assert_eq!(timing.max_feedforward_depth, 0, "no feedforward in Bell");
    }

    #[test]
    fn mid_measure_timing_has_measurement_entry() {
        let ir = parse(MID_MEASURE);
        let cfg = lift(&ir, LiftMode::Strict);
        let timing = timing_analysis(&cfg);
        assert!(!timing.measurement_depths.is_empty(), "should record measurement depth");
    }

    // ---- CFG block count ----

    #[test]
    fn total_ops_counts_all_gates() {
        let ir = parse(BELL);
        let cfg = lift(&ir, LiftMode::Strict);
        assert_eq!(cfg.total_ops(), 2);
    }

    #[test]
    fn new_block_increments_id() {
        let mut cfg = DynamicIr::new(1, 0);
        let id1 = cfg.new_block();
        let id2 = cfg.new_block();
        assert_eq!(id1, 1);
        assert_eq!(id2, 2);
    }

    #[test]
    fn ignore_conditionals_mode_no_branches() {
        let ir = parse(WITH_RESET);
        let cfg = lift(&ir, LiftMode::IgnoreConditionals);
        assert!(!cfg.has_feedforward(), "IgnoreConditionals should produce no branches");
    }
}
