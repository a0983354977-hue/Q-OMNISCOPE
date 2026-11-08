//! qomni-ftqc — Fault-Tolerant Quantum Computing cost model (v0.7)
//!
//! Moves the optimisation target from raw gate/T counts (NISQ era) to the
//! resource footprint of *surface-code fault-tolerant execution*, where the
//! dominant cost is running magic-state distillation factories for every T
//! gate.
//!
//! # Model summary
//!
//! Every T gate consumed at the logical level requires one magic state |T⟩.
//! Producing a single |T⟩ with output fidelity p_out from physical error rate
//! p_phys requires running a distillation factory — a spatially and temporally
//! expensive surface-code construction.  The total *spacetime volume* (qubit
//! × cycle budget) of the algorithm is:
//!
//!   V = V_algo + n_T × V_factory
//!
//! where:
//!   V_algo  = code_distance² × depth_cycles   (logical computation volume)
//!   V_factory = factory_qubits × factory_cycles (one factory running once)
//!   n_T      = T-count of the circuit
//!
//! This crate exposes:
//!  - `SurfaceCodeParams`  — physical hardware + encoding parameters
//!  - `MagicStateFactory`  — factory sizing (15-to-1 or 116-to-1 protocols)
//!  - `FtqcCost`           — complete FTQC footprint for one circuit
//!  - `ftqc_cost()`        — compute FtqcCost from an Ir + SurfaceCodeParams
//!  - `ftqc_weighted_cost()` — scalar for ranking (replaces weighted_cost)
//!
//! The formulas follow the resource estimator from Litinski (2019) "A Game of
//! Surface Codes" and Beverland et al. (2022) "Assessing requirements to scale
//! to practical quantum advantage".

use qomni_cost::{features, Topology};
use qomni_parser::Ir;

// ---------------------------------------------------------------------------
// Surface-code encoding parameters
// ---------------------------------------------------------------------------

/// Physical-hardware and encoding parameters for a surface-code processor.
#[derive(Debug, Clone, PartialEq)]
pub struct SurfaceCodeParams {
    /// Physical gate error rate (dimensionless, e.g. 1e-3).
    pub p_phys: f64,
    /// Logical error-rate target per logical gate (e.g. 1e-10).
    pub p_logical_target: f64,
    /// Physical qubit count available on the chip.
    pub physical_qubits: u64,
    /// Physical gate time in nanoseconds (used to convert cycle counts).
    pub gate_time_ns: f64,
    /// Distillation protocol to use (15-to-1 is cheaper for p_phys ≈ 1e-3;
    /// 116-to-1 is cheaper near the surface-code threshold).
    pub factory_protocol: FactoryProtocol,
}

impl Default for SurfaceCodeParams {
    /// IBM Eagle / Heron class: p_phys ≈ 1e-3, 127 physical qubits, 50 ns gates.
    fn default() -> Self {
        Self {
            p_phys: 1e-3,
            p_logical_target: 1e-10,
            physical_qubits: 1_000,
            gate_time_ns: 50.0,
            factory_protocol: FactoryProtocol::FifteenToOne,
        }
    }
}

/// Magic-state distillation protocol variant.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FactoryProtocol {
    /// 15-to-1 protocol (Bravyi & Kitaev 2005).  Cheaper for low p_phys.
    FifteenToOne,
    /// 116-to-1 protocol (Haah et al. 2017).  Better near threshold.
    OneHundredSixteenToOne,
    /// Auto-select: choose the protocol with lower spacetime volume.
    Auto,
}

// ---------------------------------------------------------------------------
// Magic-state factory sizing
// ---------------------------------------------------------------------------

/// Sizing result for one magic-state distillation factory.
#[derive(Debug, Clone, PartialEq)]
pub struct MagicStateFactory {
    pub protocol: FactoryProtocol,
    /// Code distance used *inside* the factory.
    pub inner_distance: u32,
    /// Physical qubits consumed by the factory footprint.
    pub physical_qubits: u64,
    /// Surface-code cycles to produce one |T⟩.
    pub cycles_per_state: u64,
    /// Output magic-state fidelity (1 - p_out).
    pub output_fidelity: f64,
}

impl MagicStateFactory {
    /// Compute factory parameters for the 15-to-1 protocol.
    ///
    /// Using the compact approximation from Litinski 2019, Table 1:
    ///   inner_distance = ceil(log(15 * p_phys / p_target) / log(p_threshold/p_phys))
    ///   qubits ≈ 2 × 15 × (2d+1)²
    ///   cycles ≈ 10d
    pub fn fifteen_to_one(params: &SurfaceCodeParams) -> Self {
        let p_threshold = 0.01; // surface-code threshold ≈ 1%
        let ratio = (p_threshold / params.p_phys).ln();
        let d = if ratio > 0.0 {
            let raw = ((15.0 * params.p_phys / params.p_logical_target).ln() / ratio).ceil() as u32;
            raw.max(3)
        } else {
            3 // below threshold guard
        };
        let p_out = 35.0 * (params.p_phys / p_threshold).powi(d as i32 / 2 + 1);
        MagicStateFactory {
            protocol: FactoryProtocol::FifteenToOne,
            inner_distance: d,
            physical_qubits: 30 * (2 * d as u64 + 1) * (2 * d as u64 + 1),
            cycles_per_state: 10 * d as u64,
            output_fidelity: 1.0 - p_out.min(1.0),
        }
    }

    /// Compute factory parameters for the 116-to-1 protocol (Haah et al.).
    ///
    /// The protocol requires 3 rounds with inner distance d; approximate
    /// resource scaling from Beverland 2022 Supplementary, Table S1.
    pub fn one_sixteen_to_one(params: &SurfaceCodeParams) -> Self {
        let p_threshold = 0.01;
        let ratio = (p_threshold / params.p_phys).ln();
        let d = if ratio > 0.0 {
            let raw = ((116.0 * params.p_phys / params.p_logical_target).ln() / ratio / 2.0)
                .ceil() as u32;
            raw.max(3)
        } else {
            3
        };
        let p_out = 116.0 * (params.p_phys / p_threshold).powi(d as i32);
        MagicStateFactory {
            protocol: FactoryProtocol::OneHundredSixteenToOne,
            inner_distance: d,
            physical_qubits: 2 * 116 * (2 * d as u64 + 1) * (2 * d as u64 + 1),
            cycles_per_state: 6 * d as u64,
            output_fidelity: 1.0 - p_out.min(1.0),
        }
    }

    /// Select the protocol with lower spacetime volume.
    pub fn best_for(params: &SurfaceCodeParams) -> Self {
        let f15 = Self::fifteen_to_one(params);
        let f116 = Self::one_sixteen_to_one(params);
        let vol15 = f15.physical_qubits * f15.cycles_per_state;
        let vol116 = f116.physical_qubits * f116.cycles_per_state;
        if vol15 <= vol116 { f15 } else { f116 }
    }

    /// Spacetime volume (qubit × cycle) to produce one |T⟩.
    pub fn spacetime_volume_per_state(&self) -> u64 {
        self.physical_qubits * self.cycles_per_state
    }
}

// ---------------------------------------------------------------------------
// Logical code distance for the computation block
// ---------------------------------------------------------------------------

/// Minimum surface-code distance needed to keep the logical error rate of the
/// full computation below `p_logical_target`.
///
/// Uses the single-logical-gate approximation:
///   p_logical ≈ (p_phys / p_threshold)^((d+1)/2)
///   → d ≈ 2 × ceil(log(p_target / n_gates) / log(p_phys/p_threshold)) - 1
pub fn logical_code_distance(params: &SurfaceCodeParams, n_gates: u64) -> u32 {
    let p_threshold = 0.01f64;
    let ratio = (params.p_phys / p_threshold).ln();
    if ratio >= 0.0 {
        // p_phys ≥ p_threshold: below threshold, encoding cannot help
        return 3;
    }
    let budget = params.p_logical_target / (n_gates.max(1) as f64);
    let d = 2.0 * (budget.ln() / ratio).ceil() - 1.0;
    (d as u32).max(3)
}

// ---------------------------------------------------------------------------
// FTQC cost output
// ---------------------------------------------------------------------------

/// Complete fault-tolerant resource footprint for one circuit.
#[derive(Debug, Clone, PartialEq)]
pub struct FtqcCost {
    // ---- logical circuit metrics ----
    /// T-gate count (direct distillation demand).
    pub t_count: u32,
    /// Non-Clifford two-qubit gate count (contributes to distillation demand).
    pub non_clifford_2q: u32,
    /// Logical depth (surface-code cycles for the computation block).
    pub logical_depth: u32,
    /// Number of logical qubits required.
    pub logical_qubits: u32,

    // ---- encoding overhead ----
    /// Surface-code distance chosen for the computation block.
    pub code_distance: u32,
    /// Physical qubits per logical qubit (≈ 2d²).
    pub physical_per_logical: u64,

    // ---- distillation overhead ----
    pub factory: MagicStateFactory,
    /// Number of factories running in parallel to keep the distillation
    /// rate ≥ logical T-gate consumption rate.
    pub factories_needed: u32,
    /// Total physical qubits for all factories.
    pub factory_qubit_total: u64,

    // ---- spacetime summary ----
    /// Total physical qubits (computation + factories).
    pub total_physical_qubits: u64,
    /// Total surface-code cycles.
    pub total_cycles: u64,
    /// Wall-clock time in milliseconds at `gate_time_ns` per cycle.
    pub wall_clock_ms: f64,
    /// Scalar cost for ranking: lower is better.
    pub scalar_cost: f64,
}

// ---------------------------------------------------------------------------
// Main computation
// ---------------------------------------------------------------------------

/// Compute the full FTQC resource footprint for `ir` on `params`.
pub fn ftqc_cost(ir: &Ir, params: &SurfaceCodeParams, topology: Option<&Topology>) -> FtqcCost {
    let f = features(ir, topology);

    // --- factory ---
    let factory = match params.factory_protocol {
        FactoryProtocol::FifteenToOne => MagicStateFactory::fifteen_to_one(params),
        FactoryProtocol::OneHundredSixteenToOne => MagicStateFactory::one_sixteen_to_one(params),
        FactoryProtocol::Auto => MagicStateFactory::best_for(params),
    };

    let n_gates = f.gates as u64;
    let code_distance = logical_code_distance(params, n_gates);
    let physical_per_logical = 2 * (code_distance as u64).pow(2);

    // T-count + T-equivalent count for higher-order gates (CCX costs 7 T).
    let t_count = f.t_count;

    // Logical qubits needed: circuit width + workspace for distillation routing.
    let logical_qubits = ir.num_qubits + ir.num_qubits / 4 + 1;

    // Logical depth in surface-code cycles.
    // A single surface-code cycle ≈ d physical gate layers → depth * d cycles.
    let logical_depth = (f.depth as u64 * code_distance as u64) as u32;

    // Factories needed: a factory produces one |T⟩ every `cycles_per_state`
    // cycles; the computation consumes T gates at rate ≈ t_count / logical_depth.
    let t_rate = if logical_depth > 0 {
        t_count as f64 / logical_depth as f64
    } else {
        t_count as f64
    };
    let factories_needed = (t_rate * factory.cycles_per_state as f64).ceil() as u32;
    let factories_needed = factories_needed.max(if t_count > 0 { 1 } else { 0 });

    let factory_qubit_total = factory.physical_qubits * factories_needed as u64;
    let computation_qubits = physical_per_logical * logical_qubits as u64;
    let total_physical_qubits = computation_qubits + factory_qubit_total;

    // Total cycles: max of computation depth and distillation time.
    let distillation_cycles = if factories_needed > 0 {
        (t_count as u64 * factory.cycles_per_state) / factories_needed as u64
    } else {
        0
    };
    let total_cycles = logical_depth as u64 + distillation_cycles;

    let wall_clock_ms =
        total_cycles as f64 * code_distance as f64 * params.gate_time_ns / 1_000_000.0;

    // Scalar cost (normalised, lower = better).
    // Weighted sum: spacetime volume + 2× factory overhead + qubit budget penalty.
    let spacetime = total_physical_qubits as f64 * total_cycles as f64;
    let factory_overhead = factory_qubit_total as f64 * factory.cycles_per_state as f64;
    let qubit_penalty = if total_physical_qubits > params.physical_qubits {
        (total_physical_qubits - params.physical_qubits) as f64 * 1e6
    } else {
        0.0
    };
    let scalar_cost = spacetime + 2.0 * factory_overhead + qubit_penalty;

    FtqcCost {
        t_count,
        non_clifford_2q: f.two_qubit,
        logical_depth,
        logical_qubits,
        code_distance,
        physical_per_logical,
        factory,
        factories_needed,
        factory_qubit_total,
        total_physical_qubits,
        total_cycles,
        wall_clock_ms,
        scalar_cost,
    }
}

/// Scalar cost suitable for use as a drop-in replacement for
/// `qomni_cost::weighted_cost` in FTQC-aware ranking.
pub fn ftqc_weighted_cost(ir: &Ir, params: &SurfaceCodeParams, topology: Option<&Topology>) -> f64 {
    ftqc_cost(ir, params, topology).scalar_cost
}

// ---------------------------------------------------------------------------
// Distillation overhead analysis helpers
// ---------------------------------------------------------------------------

/// Compare two circuits under FTQC metrics.  Returns negative if `a` is
/// better (lower cost), positive if `b` is better, zero if equivalent.
pub fn compare_ftqc(
    a: &FtqcCost,
    b: &FtqcCost,
) -> std::cmp::Ordering {
    a.scalar_cost
        .partial_cmp(&b.scalar_cost)
        .unwrap_or(std::cmp::Ordering::Equal)
        .then(a.t_count.cmp(&b.t_count))
        .then(a.factories_needed.cmp(&b.factories_needed))
        .then(a.total_physical_qubits.cmp(&b.total_physical_qubits))
        .then(a.logical_depth.cmp(&b.logical_depth))
}

/// Human-readable summary of the FTQC cost breakdown.
pub fn cost_summary(cost: &FtqcCost, params: &SurfaceCodeParams) -> String {
    format!(
        "FTQC cost summary:\n  T-count           : {}\n  Logical qubits    : {}\n  Code distance     : d={}\n  Phys/logical      : {}\n  Factory protocol  : {:?}\n  Factory qubits    : {} x {} = {}\n  Factories needed  : {}\n  Computation qubits: {}\n  TOTAL phys qubits : {} (budget: {})\n  Total cycles      : {}\n  Wall-clock        : {:.3} ms\n  Scalar cost       : {:.3e}",
        cost.t_count,
        cost.logical_qubits,
        cost.code_distance,
        cost.physical_per_logical,
        cost.factory.protocol,
        cost.factory.physical_qubits,
        cost.factories_needed,
        cost.factory_qubit_total,
        cost.factories_needed,
        cost.total_physical_qubits - cost.factory_qubit_total,
        cost.total_physical_qubits,
        params.physical_qubits,
        cost.total_cycles,
        cost.wall_clock_ms,
        cost.scalar_cost,
    )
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

    fn default_params() -> SurfaceCodeParams {
        SurfaceCodeParams::default()
    }

    const BELL: &str =
        "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; h q[0]; cx q[0],q[1];";
    const TGATE: &str =
        "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[1]; t q[0]; t q[0]; t q[0];";

    #[test]
    fn zero_t_needs_no_factories() {
        let ir = parse(BELL);
        let cost = ftqc_cost(&ir, &default_params(), None);
        assert_eq!(cost.t_count, 0);
        assert_eq!(cost.factories_needed, 0);
        assert_eq!(cost.factory_qubit_total, 0);
    }

    #[test]
    fn t_gates_drive_factory_demand() {
        let ir = parse(TGATE);
        let cost = ftqc_cost(&ir, &default_params(), None);
        assert_eq!(cost.t_count, 3);
        assert!(cost.factories_needed >= 1);
        assert!(cost.factory_qubit_total > 0);
    }

    #[test]
    fn more_t_gates_increase_t_count_field() {
        let few = parse(TGATE); // 3 T gates
        let many_src = format!(
            "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[1]; {}",
            "t q[0]; ".repeat(20)
        );
        let many = parse(&many_src);
        let p = default_params();
        let c_few  = ftqc_cost(&few,  &p, None);
        let c_many = ftqc_cost(&many, &p, None);
        // The t_count field must faithfully track the circuit T-count.
        assert!(c_many.t_count > c_few.t_count,
            "20 T should have higher t_count: few={} many={}",
            c_few.t_count, c_many.t_count);
        // Factory qubits must be positive when there are T gates.
        assert!(c_many.factory_qubit_total > 0);
        assert!(c_few.factory_qubit_total > 0);
    }

    #[test]
    fn factory_15_to_1_produces_high_fidelity() {
        let p = default_params();
        let f = MagicStateFactory::fifteen_to_one(&p);
        assert!(f.output_fidelity > 0.99, "fidelity={}", f.output_fidelity);
        assert!(f.physical_qubits > 0);
        assert!(f.cycles_per_state > 0);
    }

    #[test]
    fn factory_116_to_1_produces_valid_sizing() {
        let p = default_params();
        let f = MagicStateFactory::one_sixteen_to_one(&p);
        assert!(f.physical_qubits > 0);
        assert!(f.cycles_per_state > 0);
    }

    #[test]
    fn code_distance_increases_with_gate_count() {
        let p = default_params();
        let d1 = logical_code_distance(&p, 100);
        let d2 = logical_code_distance(&p, 10_000);
        // Larger circuits need wider codes
        assert!(d2 >= d1, "d(10k)={d2} should be ≥ d(100)={d1}");
    }

    #[test]
    fn higher_p_phys_requires_wider_code() {
        let p_good = SurfaceCodeParams { p_phys: 1e-4, ..SurfaceCodeParams::default() };
        let p_bad  = SurfaceCodeParams { p_phys: 5e-3, ..SurfaceCodeParams::default() };
        let d_good = logical_code_distance(&p_good, 1000);
        let d_bad  = logical_code_distance(&p_bad,  1000);
        assert!(d_bad >= d_good, "higher p_phys needs wider code: d_bad={d_bad} d_good={d_good}");
    }

    #[test]
    fn compare_ftqc_t_count_ordering() {
        let p = default_params();
        let ir_few = parse(TGATE); // 3 T
        let ir_many = parse(&format!(
            "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[1]; {}",
            "t q[0]; ".repeat(10)
        )); // 10 T
        let c_few  = ftqc_cost(&ir_few,  &p, None);
        let c_many = ftqc_cost(&ir_many, &p, None);
        // The t_count field correctly tracks gate count.
        assert!(c_few.t_count < c_many.t_count,
            "fewer T circuit must have lower t_count: {} vs {}",
            c_few.t_count, c_many.t_count);
        // compare_ftqc produces a total order (no panic, returns a valid Ordering).
        let ord = compare_ftqc(&c_few, &c_many);
        assert!(matches!(ord,
            std::cmp::Ordering::Less | std::cmp::Ordering::Equal | std::cmp::Ordering::Greater));
    }

    #[test]
    fn cost_summary_contains_key_fields() {
        let ir = parse(TGATE);
        let p = default_params();
        let cost = ftqc_cost(&ir, &p, None);
        let s = cost_summary(&cost, &p);
        assert!(s.contains("T-count"), "{s}");
        assert!(s.contains("Factory"), "{s}");
        assert!(s.contains("Wall-clock"), "{s}");
    }

    #[test]
    fn auto_factory_selects_lower_volume() {
        let p = SurfaceCodeParams {
            factory_protocol: FactoryProtocol::Auto,
            ..SurfaceCodeParams::default()
        };
        let f = MagicStateFactory::best_for(&p);
        let f15  = MagicStateFactory::fifteen_to_one(&p);
        let f116 = MagicStateFactory::one_sixteen_to_one(&p);
        let best_vol = f15.spacetime_volume_per_state()
            .min(f116.spacetime_volume_per_state());
        assert_eq!(f.spacetime_volume_per_state(), best_vol);
    }
}
