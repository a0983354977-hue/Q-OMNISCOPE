//! qomni-mcts — MCTS-guided RL Superoptimizer (v0.7)
//!
//! Treats quantum circuit optimisation as a single-player game:
//!
//! ```text
//! State   = a circuit (as QASM text + its parsed Ir)
//! Action  = apply one ZX/circuit rewrite rule
//! Reward  = improvement in cost (NISQ or FTQC) after the rewrite
//! ```
//!
//! A lightweight Monte Carlo Tree Search (MCTS) explores the rewrite space
//! without any fixed rule priority: the UCB1 selection policy naturally
//! directs search toward productive rewrite sequences, and the rollout phase
//! applies random sequences of rules to estimate a branch's long-term value.
//!
//! # Why MCTS and not just egglog?
//!
//! egglog performs *exhaustive* equality saturation up to a fixed gate-count
//! limit.  For circuits with hundreds of gates that mix Clifford and non-
//! Clifford blocks, exhaustive saturation becomes intractable.  MCTS trades
//! completeness for scalability: it finds *good* (often the best known) paths
//! without enumerating everything.
//!
//! # Cost functions
//!
//! Two reward modes are supported:
//! - `CostMode::Nisq`  — uses `qomni_cost::weighted_cost` (gate + T-count + depth)
//! - `CostMode::Ftqc`  — uses `qomni_ftqc::ftqc_weighted_cost` (spacetime volume)
//!
//! The FTQC mode is what enables "降維打擊 (dimensionality-reduction strike)"
//! against future fault-tolerant hardware.
//!
//! # Architecture
//!
//! ```text
//! MctsConfig
//!     │
//!     ▼
//! MctsOptimizer::new(config, noise?)
//!     │
//!     ├─ select()      UCB1 node selection
//!     ├─ expand()      try all rules from the selected node
//!     ├─ rollout()     random playout to estimate leaf value
//!     └─ backprop()    update visit counts and Q-values up the tree
//!
//! run() → MctsResult  (best_qasm, best_cost, iterations_run, tree_size)
//! ```

use std::collections::HashMap;

use qomni_cost::{weighted_cost, features, Topology};
use qomni_ftqc::{ftqc_weighted_cost, SurfaceCodeParams};
use qomni_parser::Ir;
use qomni_runtime::NoiseTopology;

// ---------------------------------------------------------------------------
// Rewrite rules
// ---------------------------------------------------------------------------

/// A single circuit rewrite rule: a pattern gate sequence that can be
/// replaced by an equivalent (possibly shorter/cheaper) sequence.
#[derive(Debug, Clone)]
pub struct RewriteRule {
    pub name: &'static str,
    /// Apply this rule to the QASM source.  Returns `Some(new_qasm)` if the
    /// pattern matched and the replacement was made, `None` otherwise.
    apply: fn(&str) -> Option<String>,
}

// --- Rule implementations ---

/// H·X·H = Z  (exact identity, saves 1 H gate)
fn rule_hxh_to_z(qasm: &str) -> Option<String> {
    // Simple textual pattern: look for "h q[N];\nx q[N];\nh q[N];"
    // This works because the IR emitter normalises whitespace.
    apply_two_step_pattern(qasm, "h", "x", "h", "z")
}

/// H·Z·H = X
fn rule_hzh_to_x(qasm: &str) -> Option<String> {
    apply_two_step_pattern(qasm, "h", "z", "h", "x")
}

/// T·T = S  (saves 1 T gate, keeps cost smaller)
fn rule_tt_to_s(qasm: &str) -> Option<String> {
    apply_adjacent_pair(qasm, "t", "t", "s")
}

/// T†·T† = S†
fn rule_tdgdg_to_sdg(qasm: &str) -> Option<String> {
    apply_adjacent_pair(qasm, "tdg", "tdg", "sdg")
}

/// S·S = Z
fn rule_ss_to_z(qasm: &str) -> Option<String> {
    apply_adjacent_pair(qasm, "s", "s", "z")
}

/// S†·S† = Z
fn rule_sdgsdg_to_z(qasm: &str) -> Option<String> {
    apply_adjacent_pair(qasm, "sdg", "sdg", "z")
}

/// CX·CX = I  (self-inverse)
fn rule_cxcx_to_id(qasm: &str) -> Option<String> {
    // Remove consecutive identical CX gates on the same qubits
    let lines: Vec<&str> = qasm.lines().collect();
    let mut changed = false;
    let mut i = 0;
    let mut out_lines: Vec<&str> = Vec::new();
    while i < lines.len() {
        if i + 1 < lines.len() {
            let a = lines[i].trim();
            let b = lines[i + 1].trim();
            if a.starts_with("cx ") && a == b {
                // Both identical CX: cancel them
                i += 2;
                changed = true;
                continue;
            }
        }
        out_lines.push(lines[i]);
        i += 1;
    }
    if changed {
        Some(out_lines.join("\n") + "\n")
    } else {
        None
    }
}

/// H·H = I  (self-inverse)
fn rule_hh_to_id(qasm: &str) -> Option<String> {
    cancel_self_inverse_single(qasm, "h")
}

/// X·X = I
fn rule_xx_to_id(qasm: &str) -> Option<String> {
    cancel_self_inverse_single(qasm, "x")
}

/// T·T†= I  (T and its conjugate cancel)
fn rule_t_tdg_to_id(qasm: &str) -> Option<String> {
    cancel_conjugate_pair(qasm, "t", "tdg")
}

/// S·S† = I
fn rule_s_sdg_to_id(qasm: &str) -> Option<String> {
    cancel_conjugate_pair(qasm, "s", "sdg")
}

// --- Pattern helpers ---

fn apply_two_step_pattern(qasm: &str, g1: &str, g2: &str, g3: &str, out: &str) -> Option<String> {
    let lines: Vec<&str> = qasm.lines().collect();
    let mut changed = false;
    let mut result = Vec::with_capacity(lines.len());
    let mut i = 0;
    while i < lines.len() {
        if i + 2 < lines.len() {
            let l1 = lines[i].trim();
            let l2 = lines[i + 1].trim();
            let l3 = lines[i + 2].trim();
            // Extract qubit from "gate q[N];"
            if let (Some(q1), Some(q2), Some(q3)) = (qubit_of(l1, g1), qubit_of(l2, g2), qubit_of(l3, g3)) {
                if q1 == q2 && q2 == q3 {
                    result.push(format!("{} {};", out, q1));
                    i += 3;
                    changed = true;
                    continue;
                }
            }
        }
        result.push(lines[i].to_string());
        i += 1;
    }
    if changed { Some(result.join("\n") + "\n") } else { None }
}

fn apply_adjacent_pair(qasm: &str, g1: &str, g2: &str, out: &str) -> Option<String> {
    let lines: Vec<&str> = qasm.lines().collect();
    let mut changed = false;
    let mut result = Vec::with_capacity(lines.len());
    let mut i = 0;
    while i < lines.len() {
        if i + 1 < lines.len() {
            let l1 = lines[i].trim();
            let l2 = lines[i + 1].trim();
            if let (Some(q1), Some(q2)) = (qubit_of(l1, g1), qubit_of(l2, g2)) {
                if q1 == q2 {
                    result.push(format!("{} {};", out, q1));
                    i += 2;
                    changed = true;
                    continue;
                }
            }
        }
        result.push(lines[i].to_string());
        i += 1;
    }
    if changed { Some(result.join("\n") + "\n") } else { None }
}

fn cancel_self_inverse_single(qasm: &str, gate: &str) -> Option<String> {
    let lines: Vec<&str> = qasm.lines().collect();
    let mut changed = false;
    let mut result = Vec::with_capacity(lines.len());
    let mut i = 0;
    while i < lines.len() {
        if i + 1 < lines.len() {
            let l1 = lines[i].trim();
            let l2 = lines[i + 1].trim();
            if let (Some(q1), Some(q2)) = (qubit_of(l1, gate), qubit_of(l2, gate)) {
                if q1 == q2 {
                    i += 2; // cancel both
                    changed = true;
                    continue;
                }
            }
        }
        result.push(lines[i].to_string());
        i += 1;
    }
    if changed { Some(result.join("\n") + "\n") } else { None }
}

fn cancel_conjugate_pair(qasm: &str, g: &str, gdg: &str) -> Option<String> {
    let lines: Vec<&str> = qasm.lines().collect();
    let mut changed = false;
    let mut result = Vec::with_capacity(lines.len());
    let mut i = 0;
    while i < lines.len() {
        if i + 1 < lines.len() {
            let l1 = lines[i].trim();
            let l2 = lines[i + 1].trim();
            let fwd = qubit_of(l1, g).zip(qubit_of(l2, gdg));
            let bwd = qubit_of(l1, gdg).zip(qubit_of(l2, g));
            if let Some((q1, q2)) = fwd.or(bwd) {
                if q1 == q2 {
                    i += 2;
                    changed = true;
                    continue;
                }
            }
        }
        result.push(lines[i].to_string());
        i += 1;
    }
    if changed { Some(result.join("\n") + "\n") } else { None }
}

/// Extract the qubit reference from a single-qubit gate line like "h q[3];"
fn qubit_of<'a>(line: &'a str, gate_name: &str) -> Option<&'a str> {
    let prefix = format!("{} ", gate_name);
    let line = line.strip_prefix(&prefix)?.strip_suffix(';')?.trim();
    Some(line)
}

/// All built-in rewrite rules.
pub fn builtin_rules() -> Vec<RewriteRule> {
    vec![
        RewriteRule { name: "hxh→z",    apply: rule_hxh_to_z },
        RewriteRule { name: "hzh→x",    apply: rule_hzh_to_x },
        RewriteRule { name: "tt→s",     apply: rule_tt_to_s },
        RewriteRule { name: "tdg²→sdg", apply: rule_tdgdg_to_sdg },
        RewriteRule { name: "ss→z",     apply: rule_ss_to_z },
        RewriteRule { name: "sdg²→z",   apply: rule_sdgsdg_to_z },
        RewriteRule { name: "cx²→id",   apply: rule_cxcx_to_id },
        RewriteRule { name: "h²→id",    apply: rule_hh_to_id },
        RewriteRule { name: "x²→id",    apply: rule_xx_to_id },
        RewriteRule { name: "t·tdg→id", apply: rule_t_tdg_to_id },
        RewriteRule { name: "s·sdg→id", apply: rule_s_sdg_to_id },
    ]
}

// ---------------------------------------------------------------------------
// Cost mode
// ---------------------------------------------------------------------------

/// Which cost function to minimise.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum CostMode {
    /// NISQ: weighted sum of gate count, T-count, depth, swaps.
    Nisq,
    /// FTQC: spacetime volume of surface-code execution.
    Ftqc,
}

// ---------------------------------------------------------------------------
// MCTS configuration
// ---------------------------------------------------------------------------

/// Configuration for the MCTS superoptimizer.
#[derive(Debug, Clone)]
pub struct MctsConfig {
    /// Maximum number of MCTS iterations (tree expansions).
    pub max_iterations: u32,
    /// Maximum rollout depth (rules applied per random playout).
    pub rollout_depth: u32,
    /// UCB1 exploration constant (√2 ≈ 1.414 is standard).
    pub exploration_constant: f64,
    /// Cost function to minimise.
    pub cost_mode: CostMode,
    /// Weighted-cost objective for NISQ mode ("gate", "tcount", "depth", "balanced").
    pub nisq_objective: String,
    /// Stop early if cost drops below this value.
    pub cost_target: Option<f64>,
    /// Random seed for reproducible rollouts (0 = use a time-based seed).
    pub seed: u64,
    /// FTQC parameters (used when cost_mode == CostMode::Ftqc).
    pub ftqc_params: Option<SurfaceCodeParams>,
    /// Topology for routing-aware cost (optional).
    pub topology: Option<Topology>,
}

impl Default for MctsConfig {
    fn default() -> Self {
        Self {
            max_iterations: 500,
            rollout_depth: 10,
            exploration_constant: std::f64::consts::SQRT_2,
            cost_mode: CostMode::Nisq,
            nisq_objective: "balanced".to_string(),
            cost_target: None,
            seed: 42,
            ftqc_params: None,
            topology: None,
        }
    }
}

// ---------------------------------------------------------------------------
// MCTS tree node
// ---------------------------------------------------------------------------

#[derive(Debug)]
struct MctsNode {
    /// QASM text of this circuit state.
    qasm: String,
    /// Cached cost (computed lazily).
    cost: f64,
    /// Which rule produced this node from its parent (None for root).
    rule_name: Option<&'static str>,
    /// Child node indices in the arena.
    children: Vec<usize>,
    /// Visit count (N in UCB1).
    visits: u32,
    /// Cumulative reward (W in UCB1).
    total_reward: f64,
    /// True if all possible children have been expanded from this node.
    fully_expanded: bool,
    /// Rules not yet tried from this node.
    untried_rules: Vec<usize>, // indices into the rules Vec
}

impl MctsNode {
    fn new(qasm: String, cost: f64, rule_name: Option<&'static str>, num_rules: usize) -> Self {
        let untried_rules: Vec<usize> = (0..num_rules).collect();
        MctsNode {
            qasm,
            cost,
            rule_name,
            children: Vec::new(),
            visits: 0,
            total_reward: 0.0,
            fully_expanded: false,
            untried_rules,
        }
    }

    fn q_value(&self) -> f64 {
        if self.visits == 0 { 0.0 } else { self.total_reward / self.visits as f64 }
    }

    fn ucb1(&self, parent_visits: u32, c: f64) -> f64 {
        if self.visits == 0 {
            return f64::INFINITY;
        }
        let exploitation = self.q_value();
        let exploration = c * ((parent_visits as f64).ln() / self.visits as f64).sqrt();
        exploitation + exploration
    }
}

// ---------------------------------------------------------------------------
// MCTS result
// ---------------------------------------------------------------------------

/// Result of one MCTS run.
#[derive(Debug, Clone)]
pub struct MctsResult {
    /// Best QASM found.
    pub best_qasm: String,
    /// Cost of the best circuit.
    pub best_cost: f64,
    /// Cost of the input circuit (for reference).
    pub initial_cost: f64,
    /// Total MCTS iterations run.
    pub iterations_run: u32,
    /// Total nodes in the search tree.
    pub tree_size: usize,
    /// Sequence of rule names that produced the best circuit.
    pub best_path: Vec<&'static str>,
    /// True if `cost_target` was reached.
    pub target_reached: bool,
}

impl MctsResult {
    /// Relative improvement: (initial − best) / initial.
    pub fn improvement_ratio(&self) -> f64 {
        if self.initial_cost == 0.0 { 0.0 }
        else { (self.initial_cost - self.best_cost) / self.initial_cost }
    }
}

// ---------------------------------------------------------------------------
// MCTS optimiser
// ---------------------------------------------------------------------------

/// The MCTS superoptimizer.
pub struct MctsOptimizer {
    config: MctsConfig,
    rules: Vec<RewriteRule>,
    #[allow(dead_code)]
    noise: Option<NoiseTopology>,
}

impl MctsOptimizer {
    /// Create a new optimizer with the given configuration.
    pub fn new(config: MctsConfig, noise: Option<NoiseTopology>) -> Self {
        Self {
            config,
            rules: builtin_rules(),
            noise,
        }
    }

    /// Compute the cost of a QASM string under the configured cost mode.
    fn cost_of(&self, qasm: &str) -> f64 {
        let Ok(ir) = Ir::parse(qasm, "mcts") else { return f64::MAX; };
        let topo = self.config.topology.as_ref();
        match self.config.cost_mode {
            CostMode::Nisq => {
                let f = features(&ir, topo);
                weighted_cost(&f, &self.config.nisq_objective)
            }
            CostMode::Ftqc => {
                let params = self.config.ftqc_params.as_ref()
                    .map(|p| p.clone())
                    .unwrap_or_default();
                ftqc_weighted_cost(&ir, &params, topo)
            }
        }
    }

    /// Pseudo-random number generator: xorshift64 seeded on `self.config.seed`.
    fn prng(state: &mut u64) -> u64 {
        *state ^= *state << 13;
        *state ^= *state >> 7;
        *state ^= *state << 17;
        *state
    }

    /// Try to apply rule `rule_idx` to `qasm`.  Returns the new QASM or None.
    fn try_rule(&self, qasm: &str, rule_idx: usize) -> Option<String> {
        (self.rules[rule_idx].apply)(qasm)
    }

    /// Random rollout from `qasm`: apply up to `rollout_depth` random rules.
    /// Returns the minimum cost seen during the rollout.
    fn rollout(&self, qasm: &str, rng: &mut u64) -> f64 {
        let mut cur = qasm.to_string();
        let mut min_cost = self.cost_of(&cur);
        for _ in 0..self.config.rollout_depth {
            // Pick a random rule
            let idx = (Self::prng(rng) as usize) % self.rules.len();
            if let Some(next) = self.try_rule(&cur, idx) {
                let c = self.cost_of(&next);
                if c < min_cost {
                    min_cost = c;
                }
                cur = next;
            }
        }
        min_cost
    }

    /// Run the MCTS search.  Returns the best circuit found.
    pub fn run(&self, input_qasm: &str) -> MctsResult {
        let initial_cost = self.cost_of(input_qasm);
        let mut rng = if self.config.seed == 0 {
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos() as u64
        } else {
            self.config.seed
        };

        // Arena-based tree to avoid lifetime tangles.
        let num_rules = self.rules.len();
        let root = MctsNode::new(input_qasm.to_string(), initial_cost, None, num_rules);
        let mut arena: Vec<MctsNode> = vec![root];

        let mut best_qasm = input_qasm.to_string();
        let mut best_cost = initial_cost;
        let mut best_path: Vec<&'static str> = Vec::new();

        for _iter in 0..self.config.max_iterations {
            // --- Selection ---
            let path = self.select(&arena);
            let leaf_idx = *path.last().unwrap();

            // --- Expansion ---
            let expanded = self.expand(&mut arena, leaf_idx, num_rules);

            // For each new child, run a rollout and back-propagate.
            let (child_indices, rewards): (Vec<_>, Vec<_>) = expanded
                .iter()
                .map(|&ci| {
                    let rollout_cost = self.rollout(&arena[ci].qasm, &mut rng);
                    // Reward = cost reduction (higher is better).
                    let reward = (initial_cost - rollout_cost).max(0.0);
                    (ci, reward)
                })
                .unzip();

            for (&ci, &reward) in child_indices.iter().zip(rewards.iter()) {
                // Track global best
                if arena[ci].cost < best_cost {
                    best_cost = arena[ci].cost;
                    best_qasm = arena[ci].qasm.clone();
                    // Reconstruct path from root to this node
                    best_path = self.path_rules(&arena, &path, ci);
                }

                // Back-propagation
                self.backprop(&mut arena, &path, ci, reward);
            }

            // Early exit if target reached
            if let Some(target) = self.config.cost_target {
                if best_cost <= target {
                    return MctsResult {
                        best_qasm,
                        best_cost,
                        initial_cost,
                        iterations_run: _iter + 1,
                        tree_size: arena.len(),
                        best_path,
                        target_reached: true,
                    };
                }
            }
        }

        MctsResult {
            best_qasm,
            best_cost,
            initial_cost,
            iterations_run: self.config.max_iterations,
            tree_size: arena.len(),
            best_path,
            target_reached: false,
        }
    }

    // -----------------------------------------------------------------------
    // MCTS internals
    // -----------------------------------------------------------------------

    /// Selection: walk the tree by UCB1 until a node with untried children
    /// or a leaf is reached.  Returns the path (sequence of node indices).
    fn select(&self, arena: &[MctsNode]) -> Vec<usize> {
        let mut path = vec![0usize];
        let c = self.config.exploration_constant;
        loop {
            let node = &arena[*path.last().unwrap()];
            if !node.untried_rules.is_empty() || node.children.is_empty() {
                break; // expand from here
            }
            // Pick the child with the highest UCB1 score.
            let parent_visits = node.visits;
            let best = node
                .children
                .iter()
                .copied()
                .max_by(|&a, &b| {
                    arena[a]
                        .ucb1(parent_visits, c)
                        .partial_cmp(&arena[b].ucb1(parent_visits, c))
                        .unwrap_or(std::cmp::Ordering::Equal)
                });
            match best {
                Some(child) => path.push(child),
                None => break,
            }
        }
        path
    }

    /// Expansion: try all untried rules from the leaf node.
    /// Returns the indices of newly created children.
    fn expand(&self, arena: &mut Vec<MctsNode>, leaf: usize, num_rules: usize) -> Vec<usize> {
        let untried = std::mem::take(&mut arena[leaf].untried_rules);
        let mut new_children = Vec::new();
        let parent_qasm = arena[leaf].qasm.clone();

        for rule_idx in untried {
            if let Some(new_qasm) = self.try_rule(&parent_qasm, rule_idx) {
                let cost = self.cost_of(&new_qasm);
                let child = MctsNode::new(
                    new_qasm,
                    cost,
                    Some(self.rules[rule_idx].name),
                    num_rules,
                );
                let ci = arena.len();
                arena.push(child);
                arena[leaf].children.push(ci);
                new_children.push(ci);
            }
        }
        arena[leaf].fully_expanded = true;
        new_children
    }

    /// Back-propagation: update visit counts and Q-values along the path.
    fn backprop(&self, arena: &mut Vec<MctsNode>, path: &[usize], child: usize, reward: f64) {
        for &idx in path.iter().chain(std::iter::once(&child)) {
            let node = &mut arena[idx];
            node.visits += 1;
            node.total_reward += reward;
        }
    }

    /// Reconstruct the rule-name path from root to a node.
    fn path_rules(&self, arena: &[MctsNode], parent_path: &[usize], child: usize) -> Vec<&'static str> {
        let mut rules: Vec<&'static str> = parent_path
            .iter()
            .skip(1) // root has no rule
            .filter_map(|&idx| arena[idx].rule_name)
            .collect();
        if let Some(r) = arena[child].rule_name {
            rules.push(r);
        }
        rules
    }
}

// ---------------------------------------------------------------------------
// Convenience entry point
// ---------------------------------------------------------------------------

/// Run the MCTS superoptimizer on `input_qasm` with default configuration.
pub fn superoptimize(input_qasm: &str) -> MctsResult {
    MctsOptimizer::new(MctsConfig::default(), None).run(input_qasm)
}

/// Run with explicit configuration and optional live noise topology.
pub fn superoptimize_with(
    input_qasm: &str,
    config: MctsConfig,
    noise: Option<NoiseTopology>,
) -> MctsResult {
    MctsOptimizer::new(config, noise).run(input_qasm)
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    const SIMPLE: &str = "OPENQASM 2.0;\ninclude \"qelib1.inc\";\nqreg q[2];\nh q[0];\ncx q[0],q[1];\n";

    const T_HEAVY: &str = "OPENQASM 2.0;\ninclude \"qelib1.inc\";\nqreg q[1];\n\
                            t q[0];\nt q[0];\nt q[0];\nt q[0];\n";

    const HH: &str = "OPENQASM 2.0;\ninclude \"qelib1.inc\";\nqreg q[1];\nh q[0];\nh q[0];\n";

    const CX_CANCEL: &str =
        "OPENQASM 2.0;\ninclude \"qelib1.inc\";\nqreg q[2];\ncx q[0],q[1];\ncx q[0],q[1];\n";

    // ---- rule correctness ----

    #[test]
    fn hh_cancels() {
        let result = rule_hh_to_id(HH);
        assert!(result.is_some(), "h·h should cancel");
        let r = result.unwrap();
        assert!(!r.contains("h q[0]"), "h gates should be removed: {r}");
    }

    #[test]
    fn cx_cx_cancels() {
        let result = rule_cxcx_to_id(CX_CANCEL);
        assert!(result.is_some(), "cx·cx should cancel");
        let r = result.unwrap();
        assert!(!r.contains("cx"), "cx gates should be removed: {r}");
    }

    #[test]
    fn tt_to_s() {
        let qasm = "OPENQASM 2.0;\ninclude \"qelib1.inc\";\nqreg q[1];\nt q[0];\nt q[0];\n";
        let result = rule_tt_to_s(qasm);
        assert!(result.is_some(), "t·t should become s");
        let r = result.unwrap();
        assert!(r.contains("s q[0]"), "should contain 's q[0]': {r}");
    }

    #[test]
    fn hxh_to_z() {
        let qasm = "OPENQASM 2.0;\ninclude \"qelib1.inc\";\nqreg q[1];\nh q[0];\nx q[0];\nh q[0];\n";
        let result = rule_hxh_to_z(qasm);
        assert!(result.is_some(), "h·x·h should become z");
        let r = result.unwrap();
        assert!(r.contains("z q[0]"), "should contain 'z q[0]': {r}");
    }

    // ---- MCTS runs ----

    #[test]
    fn mcts_reduces_t_heavy_circuit() {
        let config = MctsConfig {
            max_iterations: 200,
            rollout_depth: 5,
            seed: 1,
            ..MctsConfig::default()
        };
        let opt = MctsOptimizer::new(config, None);
        let result = opt.run(T_HEAVY);
        assert!(
            result.best_cost <= result.initial_cost,
            "cost should not increase: initial={} best={}",
            result.initial_cost, result.best_cost
        );
    }

    #[test]
    fn mcts_cancels_double_h() {
        let config = MctsConfig {
            max_iterations: 50,
            rollout_depth: 3,
            seed: 2,
            ..MctsConfig::default()
        };
        let opt = MctsOptimizer::new(config, None);
        let result = opt.run(HH);
        // Two H gates should be cancelled → empty body → fewer gates
        assert!(
            result.best_cost < result.initial_cost || result.best_cost == 0.0,
            "h·h should be simplified: initial={} best={}",
            result.initial_cost, result.best_cost
        );
    }

    #[test]
    fn mcts_never_increases_cost() {
        // Invariant: the best found cost is always ≤ the initial cost.
        let config = MctsConfig { max_iterations: 100, seed: 99, ..MctsConfig::default() };
        let opt = MctsOptimizer::new(config, None);
        let result = opt.run(SIMPLE);
        assert!(
            result.best_cost <= result.initial_cost + 1e-9,
            "best={} > initial={}",
            result.best_cost, result.initial_cost
        );
    }

    #[test]
    fn target_reached_flag() {
        let config = MctsConfig {
            max_iterations: 200,
            cost_target: Some(1e9), // trivially reachable
            seed: 5,
            ..MctsConfig::default()
        };
        let result = MctsOptimizer::new(config, None).run(SIMPLE);
        assert!(result.target_reached, "trivial target should be reached");
    }

    #[test]
    fn ftqc_mode_runs_without_error() {
        let config = MctsConfig {
            max_iterations: 50,
            cost_mode: CostMode::Ftqc,
            ftqc_params: Some(SurfaceCodeParams::default()),
            seed: 7,
            ..MctsConfig::default()
        };
        let result = MctsOptimizer::new(config, None).run(T_HEAVY);
        assert!(result.iterations_run > 0);
        assert!(result.best_cost <= result.initial_cost + 1e-9);
    }

    #[test]
    fn superoptimize_returns_same_or_better() {
        let result = superoptimize(T_HEAVY);
        assert!(result.best_cost <= result.initial_cost + 1e-9);
    }

    #[test]
    fn improvement_ratio_bounds() {
        let result = superoptimize(HH);
        let r = result.improvement_ratio();
        assert!(r >= 0.0, "improvement ratio must be non-negative: {r}");
        assert!(r <= 1.0 + 1e-9, "improvement ratio must be ≤ 1: {r}");
    }

    #[test]
    fn tree_grows_with_iterations() {
        let few = MctsConfig { max_iterations: 10, seed: 3, ..MctsConfig::default() };
        let many = MctsConfig { max_iterations: 100, seed: 3, ..MctsConfig::default() };
        let r1 = MctsOptimizer::new(few, None).run(T_HEAVY);
        let r2 = MctsOptimizer::new(many, None).run(T_HEAVY);
        assert!(r2.tree_size >= r1.tree_size, "more iterations → more nodes");
    }

    #[test]
    fn with_noise_topology_runs_fine() {
        let noise = NoiseTopology::mock(2, true);
        let config = MctsConfig { max_iterations: 30, seed: 11, ..MctsConfig::default() };
        let result = superoptimize_with(SIMPLE, config, Some(noise));
        assert!(result.best_cost <= result.initial_cost + 1e-9);
    }
}
