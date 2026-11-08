//! qomni-cost - multi-objective cost model and structural hashing.
//!
//! Every number here is a property of the circuit, not an estimate from a
//! simulation: gate counts, Clifford+T cost, layer depth, non-local two-qubit
//! gates against a real coupling graph, and the shortest-path routing distance
//! over that graph (the tie-break the v0.3 blueprint asks for).
//!
//! The formulas mirror `qomni/candidate_manager.py` and `qomni/ir.py`
//! exactly; `tests/test_v03.py` cross-checks both cores on the corpus.

use std::collections::{HashSet, VecDeque};

use qomni_parser::{Gate, Ir};

/// Undirected coupling graph plus all-pairs shortest paths.
#[derive(Clone, Debug, Default)]
pub struct Topology {
    edges: HashSet<(u32, u32)>,
    dist: Vec<Vec<u32>>,
}

impl Topology {
    pub fn new(num_qubits: u32, edges: &[(u32, u32)]) -> Self {
        let n = num_qubits as usize;
        let mut set = HashSet::with_capacity(edges.len() * 2);
        let mut dist = vec![vec![u32::MAX; n]; n];
        for i in 0..n {
            dist[i][i] = 0;
        }
        for (a, b) in edges {
            let (a, b) = (*a, *b);
            set.insert((a.min(b), a.max(b)));
            let (x, y) = (a as usize, b as usize);
            if x < n && y < n {
                dist[x][y] = 1;
                dist[y][x] = 1;
            }
        }
        if !edges.is_empty() {
            for start in 0..n {
                // Seed with the direct neighbours, then relax outward. Seeding
                // with `start` alone would never enqueue them (their distance
                // is already 1, not MAX) and every path longer than one hop
                // would look unreachable.
                let mut queue: VecDeque<usize> = (0..n)
                    .filter(|next| *next != start && dist[start][*next] == 1)
                    .collect();
                while let Some(node) = queue.pop_front() {
                    let d = dist[start][node];
                    for next in 0..n {
                        if dist[node][next] == 1 && dist[start][next] > d + 1 {
                            dist[start][next] = d + 1;
                            queue.push_back(next);
                        }
                    }
                }
            }
        }
        Self { edges: set, dist }
    }

    pub fn is_empty(&self) -> bool {
        self.edges.is_empty()
    }

    pub fn has_edge(&self, a: u32, b: u32) -> bool {
        self.edges.contains(&(a.min(b), a.max(b)))
    }

    /// Shortest-path length, 0 when the pair is the same qubit, and `None`
    /// when the graph does not connect them.
    pub fn distance(&self, a: u32, b: u32) -> Option<u32> {
        if a == b {
            return Some(0);
        }
        let row = self.dist.get(a as usize)?;
        let d = *row.get(b as usize)?;
        if d == u32::MAX { None } else { Some(d) }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Features {
    pub gates: u32,
    pub single_qubit: u32,
    pub two_qubit: u32,
    pub t_count: u32,
    pub swaps: u32,
    pub measurements: u32,
    pub depth: u32,
    pub nonlocal: u32,
    pub routing: u32,
}

/// T-cost of a rotation: Clifford 0, odd multiple of pi/4 1, else 2.
pub fn clifford_t_cost(theta: f64) -> u32 {
    let q = std::f64::consts::FRAC_PI_2;
    let r = theta.rem_euclid(q);
    let r = if r > q / 2.0 { q - r } else { r };
    if r < 1e-9 {
        0
    } else if (r - std::f64::consts::FRAC_PI_4).abs() < 1e-9 {
        1
    } else {
        2
    }
}

fn gate_wire_count(g: &Gate) -> usize {
    g.controls.len() + g.qubits.len()
}

pub fn features(ir: &Ir, topology: Option<&Topology>) -> Features {
    let mut f = Features::default();
    let n = ir.num_qubits.max(1) as usize;
    let mut avail = vec![0u32; n];

    for g in &ir.gates {
        if g.is_measure() {
            f.measurements += 1;
        }
        let wires = gate_wire_count(g);
        match wires {
            1 => f.single_qubit += 1,
            2 => f.two_qubit += 1,
            _ => {}
        }
        if g.name == "swap" {
            f.swaps += 1;
        }
        match g.name.as_str() {
            "t" | "tdg" => f.t_count += 1,
            "ccx" | "ccz" => f.t_count += 7,
            "u1" | "rz" | "rx" | "ry" => {
                f.t_count += clifford_t_cost(g.param("theta").unwrap_or(0.0));
            }
            "u" | "u2" | "u3" => f.t_count += 2,
            _ => {}
        }

        if g.name == "barrier" {
            continue; // transparent for depth, as in the Python IR
        }
        let live: Vec<u32> = g
            .controls
            .iter()
            .chain(g.qubits.iter())
            .copied()
            .filter(|w| (*w as usize) < n)
            .collect();
        if live.is_empty() {
            continue;
        }
        let start = live.iter().map(|w| avail[*w as usize]).max().unwrap_or(0);
        for w in &live {
            avail[*w as usize] = start + 1;
        }
        f.depth = f.depth.max(start + 1);
    }

    f.gates = ir.gates.len() as u32;

    if let Some(topo) = topology {
        if !topo.is_empty() {
            for g in &ir.gates {
                if gate_wire_count(g) != 2 {
                    continue;
                }
                let a = g.controls.first().copied().unwrap_or(g.qubits[0]);
                let b = if g.controls.is_empty() { g.qubits[1] } else { g.qubits[0] };
                if !topo.has_edge(a, b) {
                    f.nonlocal += 1;
                }
                if let Some(d) = topo.distance(a, b) {
                    // Extra hops beyond the single hop is exactly the minimum
                    // number of SWAPs a router would insert for this gate.
                    f.routing += d.saturating_sub(1);
                }
            }
        }
    }

    f
}

/// Weighted objective, identical to the Python `WEIGHTS` table.
pub fn weights(objective: &str) -> (f64, f64, f64, f64) {
    match objective {
        "gate" => (1.0, 0.05, 0.02, 0.3),
        "tcount" => (0.05, 1.0, 0.02, 0.3),
        "depth" => (0.05, 0.1, 1.0, 0.5),
        _ => (1.0, 1.0, 0.25, 1.0), // balanced
    }
}

pub fn weighted_cost(f: &Features, objective: &str) -> f64 {
    let (w1, w2, w3, w4) = weights(objective);
    // `swaps` in the objective is explicit SWAPs plus unrouted two-qubit gates,
    // exactly like the Python scorer.
    let swaps = f.swaps + f.nonlocal;
    w1 * f.gates as f64
        + w2 * f.t_count as f64
        + w3 * f.depth as f64
        + w4 * swaps as f64
}

/// Structural hash: FNV-1a over a canonical gate sequence.
pub fn structural_hash(ir: &Ir) -> u64 {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    let mut feed = |bytes: &[u8]| {
        for b in bytes {
            h ^= *b as u64;
            h = h.wrapping_mul(0x0000_0100_0000_01b3);
        }
    };
    feed(format!("{}/{}", ir.num_qubits, ir.num_clbits).as_bytes());
    for g in &ir.gates {
        feed(b"|");
        feed(g.name.as_bytes());
        for v in &g.controls {
            feed(format!("c{v},").as_bytes());
        }
        for v in &g.qubits {
            feed(format!("q{v},").as_bytes());
        }
        for v in &g.clbits {
            feed(format!("b{v},").as_bytes());
        }
        for p in &g.params {
            feed(format!("{p:.9},").as_bytes());
        }
    }
    h
}

/// Everything the scheduler needs to rank one candidate.
#[derive(Clone, Copy, Debug)]
pub struct Score {
    pub features: Features,
    pub cost: f64,
    pub hash: u64,
}

pub fn score(ir: &Ir, objective: &str, topology: Option<&Topology>) -> Score {
    let f = features(ir, topology);
    Score { features: f, cost: weighted_cost(&f, objective), hash: structural_hash(ir) }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ir(src: &str) -> Ir {
        Ir::parse(src, "t").expect("parse")
    }

    #[test]
    fn counts_match_hand_computation() {
        let ir = ir(
            "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[3]; creg c[3];\n\
             h q[0]; t q[0]; t q[1]; t q[1]; cx q[0],q[1]; ccx q[0],q[1],q[2];\n\
             measure q[0]->c[0];",
        );
        let f = features(&ir, None);
        assert_eq!(f.gates, 7);
        assert_eq!(f.measurements, 1);
        // t + t + t = 3, t;t is still counted per gate here, ccx = 7
        assert_eq!(f.t_count, 3 + 7);
        assert_eq!(f.two_qubit, 1); // only `cx` has exactly two wires
        assert_eq!(f.depth, 5); // h/t layers, cx, ccx, measure
    }

    #[test]
    fn routing_uses_shortest_paths() {
        let ir = ir("OPENQASM 2.0; qreg q[3]; cx q[0],q[2];");
        let linear = Topology::new(3, &[(0, 1), (1, 2)]);
        let direct = Topology::new(3, &[(0, 2)]);
        let a = features(&ir, Some(&linear));
        let b = features(&ir, Some(&direct));
        assert_eq!(a.nonlocal, 1);
        assert_eq!(a.routing, 1); // one SWAP: q0-q1-q2 path
        assert_eq!(b.nonlocal, 0);
        assert_eq!(b.routing, 0); // adjacent under the direct coupling
    }

    #[test]
    fn hashing_ignores_nothing_it_should_ignore() {
        let a = ir("OPENQASM 2.0; qreg q[2]; h q[0]; cx q[0],q[1];");
        let b = ir("OPENQASM 2.0; qreg q[2]; h q[0]; cx q[0],q[1];");
        let c = ir("OPENQASM 2.0; qreg q[2]; h q[0]; cx q[1],q[0];");
        assert_eq!(structural_hash(&a), structural_hash(&b));
        assert_ne!(structural_hash(&a), structural_hash(&c));
    }

    #[test]
    fn clifford_pricing() {
        assert_eq!(clifford_t_cost(0.0), 0);
        assert_eq!(clifford_t_cost(std::f64::consts::FRAC_PI_2), 0);
        assert_eq!(clifford_t_cost(std::f64::consts::FRAC_PI_4), 1);
        assert_eq!(clifford_t_cost(0.37), 2);
    }
}
