//! qomni-scheduler - parallel candidate evaluation, dedup and ranking.
//!
//! Candidates arrive as real QASM text; each worker thread parses and scores
//! its own slice with no shared mutable state, so the parallel path produces
//! exactly the same answer as the serial one (verified by a unit test).
//! Ranking is `(weighted cost, routing distance, gates, T-count, depth, label)`,
//! which is where the v0.3 routing tie-break lives: equal-cost candidates are
//! separated by the estimated SWAP distance over the target coupling graph,
//! not by thread scheduling luck.

use std::collections::HashMap;
use std::cmp::Ordering;

use qomni_cost::{features, score, weighted_cost, Features, Score, Topology};
use qomni_parser::{Ir, ParseError};

#[derive(Clone, Debug)]
pub struct Candidate {
    pub label: String,
    pub source: String,
}

#[derive(Clone, Debug)]
pub struct Ranked {
    pub label: String,
    pub index: usize,
    pub features: Features,
    pub cost: f64,
    pub hash: u64,
    pub error: Option<String>,
}

pub fn parse_and_score(source: &str, objective: &str, topology: &Topology)
    -> Result<(Ir, Score), ParseError> {
    let ir = Ir::parse(source, "candidate")?;
    let s = score(&ir, objective, Some(topology));
    Ok((ir, s))
}

fn evaluate(cand: &Candidate, index: usize, objective: &str, topology: &Topology) -> Ranked {
    match parse_and_score(&cand.source, objective, topology) {
        Ok((_, s)) => Ranked {
            label: cand.label.clone(),
            index,
            features: s.features,
            cost: s.cost,
            hash: s.hash,
            error: None,
        },
        Err(e) => Ranked {
            label: cand.label.clone(),
            index,
            features: Features::default(),
            cost: f64::INFINITY,
            hash: 0,
            error: Some(e.to_string()),
        },
    }
}

fn resolve_threads(requested: usize, jobs: usize) -> usize {
    if requested > 0 {
        return requested.min(jobs.max(1));
    }
    let auto = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1);
    auto.min(jobs.max(1))
}

/// Parse + score every candidate in parallel, dedup structurally, then rank.
pub fn rank(candidates: &[Candidate], objective: &str, topology: &Topology,
            threads: usize) -> Vec<Ranked> {
    let workers = resolve_threads(threads, candidates.len());

    let scored: Vec<Ranked> = if workers <= 1 || candidates.len() < 2 {
        candidates
            .iter()
            .enumerate()
            .map(|(i, c)| evaluate(c, i, objective, topology))
            .collect()
    } else {
        let chunk = candidates.len().div_ceil(workers);
        std::thread::scope(|scope| {
            let handles: Vec<_> = candidates
                .chunks(chunk)
                .enumerate()
                .map(|(chunk_index, slice)| {
                    let base = chunk_index * chunk;
                    scope.spawn(move || {
                        slice
                            .iter()
                            .enumerate()
                            .map(|(i, c)| evaluate(c, base + i, objective, topology))
                            .collect::<Vec<Ranked>>()
                    })
                })
                .collect();
            let mut all = Vec::with_capacity(candidates.len());
            for handle in handles {
                all.extend(handle.join().expect("worker panicked"));
            }
            all
        })
    };

    // Structural dedup: identical circuits collapse to the cheaper proposal.
    let mut by_hash: HashMap<u64, Ranked> = HashMap::new();
    let mut failed: Vec<Ranked> = Vec::new();
    for item in scored {
        if item.error.is_some() {
            failed.push(item);
            continue;
        }
        match by_hash.get(&item.hash) {
            Some(existing) if existing.cost <= item.cost => {}
            _ => {
                by_hash.insert(item.hash, item);
            }
        }
    }

    let mut ranked: Vec<Ranked> = by_hash.into_values().collect();
    ranked.sort_by(|a, b| compare(a, b));
    // Failed parses are reported last so the caller can surface them.
    failed.sort_by(|a, b| a.label.cmp(&b.label));
    ranked.extend(failed);
    ranked
}

fn compare(a: &Ranked, b: &Ranked) -> Ordering {
    a.cost
        .partial_cmp(&b.cost)
        .unwrap_or(Ordering::Equal)
        .then(a.features.routing.cmp(&b.features.routing))
        .then(a.features.gates.cmp(&b.features.gates))
        .then(a.features.t_count.cmp(&b.features.t_count))
        .then(a.features.depth.cmp(&b.features.depth))
        .then(a.label.cmp(&b.label))
}

/// Single-candidate helper for the CLI and benchmarks.
pub fn score_one(source: &str, objective: &str, topology: &Topology) -> Result<Score, ParseError> {
    parse_and_score(source, objective, topology).map(|(_, s)| s)
}

pub fn feature_report(ir: &Ir, objective: &str, topology: &Topology) -> (Features, f64) {
    let f = features(ir, Some(topology));
    (f, weighted_cost(&f, objective))
}

#[cfg(test)]
mod tests {
    use super::*;

    const A: &str = "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; h q[0]; cx q[0],q[1];";
    const B: &str = "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; h q[0]; \
                     cx q[0],q[1]; cx q[0],q[1]; cx q[0],q[1];";
    // one gate fewer than A, so it really is the cheaper candidate
    const C: &str = "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; h q[0];";

    fn cand(label: &str, src: &str) -> Candidate {
        Candidate { label: label.to_string(), source: src.to_string() }
    }

    #[test]
    fn prefers_cheaper_and_dedups() {
        let topo = Topology::new(2, &[(0, 1)]);
        let pool = vec![cand("big", B), cand("small", A), cand("same", A), cand("tiny", C)];
        let ranked = rank(&pool, "gate", &topo, 1);
        assert_eq!(ranked[0].label, "tiny");
        let labels: Vec<&str> = ranked.iter().map(|r| r.label.as_str()).collect();
        assert_eq!(labels.iter().filter(|l| **l == "small" || **l == "same").count(), 1);
    }

    #[test]
    fn parallel_matches_serial() {
        let topo = Topology::new(4, &[(0, 1), (1, 2), (2, 3)]);
        let pool: Vec<Candidate> = (0..64)
            .map(|i| {
                let extra = "h q[0]; ".repeat(i % 7);
                cand(&format!("c{i}"), &format!(
                    "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[4]; {extra}cx q[0],q[1];"))
            })
            .collect();
        let serial = rank(&pool, "balanced", &topo, 1);
        let parallel = rank(&pool, "balanced", &topo, 8);
        assert_eq!(serial.len(), parallel.len());
        for (a, b) in serial.iter().zip(parallel.iter()) {
            assert_eq!(a.label, b.label);
            assert_eq!(a.features, b.features);
            assert!((a.cost - b.cost).abs() < 1e-12);
        }
    }

    #[test]
    fn routing_breaks_equal_cost_ties() {
        // Two structurally different candidates with equal gate counts but
        // different routing distance on a linear chain 0-1-2.
        let topo = Topology::new(3, &[(0, 1), (1, 2)]);
        let far = cand("far", "OPENQASM 2.0; qreg q[3]; cx q[0],q[2];");
        let near = cand("near", "OPENQASM 2.0; qreg q[3]; cx q[0],q[1];");
        let ranked = rank(&[far, near], "gate", &topo, 1);
        assert_eq!(ranked[0].label, "near");
        assert!(ranked[1].features.routing > ranked[0].features.routing);
    }

    #[test]
    fn parse_errors_are_reported_not_hidden() {
        let topo = Topology::new(2, &[(0, 1)]);
        let bad = cand("bad", "OPENQASM 2.0; qreg q[1]; nope q[0];");
        let ranked = rank(&[bad, cand("ok", A)], "gate", &topo, 1);
        assert_eq!(ranked[0].label, "ok");
        assert!(ranked[1].error.is_some());
    }
}
