//! qomni-core CLI - direct access to the Rust core.
//!
//! Commands:
//!   qomni-core version
//!   qomni-core features <file.qasm> [--objective X] [--edges 0-1,1-2]
//!   qomni-core rank [--objective X] [--edges ...] [--threads N] <files...>
//!   qomni-core bench <file.qasm> [--repeat N]
//!   qomni-core selftest
//!
//! Every number `bench` prints is measured here, not modelled.

use std::process::ExitCode;
use std::time::Instant;

use qomni_core::{handle_request, VERSION};
use qomni_cost::{features, Topology};
use qomni_parser::Ir;
use qomni_scheduler::{rank, Candidate};

fn parse_edges(text: &str) -> Vec<(u32, u32)> {
    text.split(',')
        .filter_map(|token| {
            let (a, b) = token.trim().split_once('-')?;
            Some((a.trim().parse().ok()?, b.trim().parse().ok()?))
        })
        .collect()
}

fn parse_flags(args: &[String]) -> (Vec<String>, Vec<(String, String)>) {
    let mut positional = Vec::new();
    let mut flags = Vec::new();
    let mut i = 0;
    while i < args.len() {
        let arg = &args[i];
        if let Some(name) = arg.strip_prefix("--") {
            let value = args.get(i + 1).cloned().unwrap_or_default();
            flags.push((name.to_string(), value));
            i += 2;
        } else {
            positional.push(arg.clone());
            i += 1;
        }
    }
    (positional, flags)
}

fn flag<'a>(flags: &'a [(String, String)], name: &str) -> Option<&'a str> {
    flags.iter().find(|(k, _)| k == name).map(|(_, v)| v.as_str())
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty() {
        eprintln!("{VERSION}");
        eprintln!("usage: qomni-core <version|features|rank|bench|selftest> ...");
        return ExitCode::from(2);
    }
    let (positional, flags) = parse_flags(&args[1..]);
    match args[0].as_str() {
        "version" => {
            println!("{}", handle_request("op=version\n"));
            ExitCode::SUCCESS
        }
        "features" => match positional.first() {
            None => {
                eprintln!("features needs a .qasm file");
                ExitCode::from(2)
            }
            Some(path) => run_features(path, &flags),
        },
        "rank" => run_rank(&positional, &flags),
        "bench" => match positional.first() {
            None => {
                eprintln!("bench needs a .qasm file");
                ExitCode::from(2)
            }
            Some(path) => run_bench(path, &flags),
        },
        "selftest" => run_selftest(),
        other => {
            eprintln!("unknown command '{other}'");
            ExitCode::from(2)
        }
    }
}

fn run_features(path: &str, flags: &[(String, String)]) -> ExitCode {
    let objective = flag(flags, "objective").unwrap_or("balanced");
    let edges = flag(flags, "edges").map(parse_edges).unwrap_or_default();
    match Ir::from_file(path) {
        Ok(ir) => {
            let topo = Topology::new(ir.num_qubits, &edges);
            let f = features(&ir, Some(&topo));
            let cost = qomni_cost::weighted_cost(&f, objective);
            println!(
                "{{\"core\":\"{}\",\"file\":\"{}\",\"qubits\":{},\"clbits\":{},\
                 \"objective\":\"{}\",\"cost\":{:.6},\"gates\":{},\"t_count\":{},\
                 \"depth\":{},\"two_qubit\":{},\"swaps\":{},\"nonlocal\":{},\"routing\":{},\
                 \"measurements\":{}}}",
                VERSION, path, ir.num_qubits, ir.num_clbits, objective, cost, f.gates,
                f.t_count, f.depth, f.two_qubit, f.swaps, f.nonlocal, f.routing, f.measurements
            );
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("{path}: {e}");
            ExitCode::from(1)
        }
    }
}

fn run_rank(paths: &[String], flags: &[(String, String)]) -> ExitCode {
    if paths.is_empty() {
        eprintln!("rank needs at least one .qasm file");
        return ExitCode::from(2);
    }
    let objective = flag(flags, "objective").unwrap_or("balanced");
    let edges = flag(flags, "edges").map(parse_edges).unwrap_or_default();
    let threads: usize = flag(flags, "threads").and_then(|v| v.parse().ok()).unwrap_or(0);

    let mut candidates = Vec::new();
    for path in paths {
        match std::fs::read_to_string(path) {
            Ok(source) => candidates.push(Candidate { label: path.clone(), source }),
            Err(e) => {
                eprintln!("{path}: {e}");
                return ExitCode::from(1);
            }
        }
    }
    let qubits = candidates
        .iter()
        .filter_map(|c| Ir::parse(&c.source, &c.label).ok())
        .map(|ir| ir.num_qubits)
        .max()
        .unwrap_or(2);
    let topo = Topology::new(qubits, &edges);
    let ranked = rank(&candidates, objective, &topo, threads);
    let items: Vec<String> = ranked
        .iter()
        .map(|r| match &r.error {
            Some(err) => format!(
                "{{\"label\":\"{}\",\"error\":\"{}\"}}",
                r.label.replace('\\', "\\\\").replace('"', "\\\""),
                err.replace('\\', "\\\\").replace('"', "\\\"")
            ),
            None => format!(
                "{{\"label\":\"{}\",\"cost\":{:.6},\"gates\":{},\"t_count\":{},\"depth\":{},\
                 \"routing\":{},\"nonlocal\":{}}}",
                r.label.replace('\\', "\\\\").replace('"', "\\\""),
                r.cost, r.features.gates, r.features.t_count, r.features.depth,
                r.features.routing, r.features.nonlocal
            ),
        })
        .collect();
    println!(
        "{{\"core\":\"{}\",\"op\":\"rank\",\"objective\":\"{}\",\"candidates\":[{}]}}",
        VERSION, objective, items.join(",")
    );
    ExitCode::SUCCESS
}

fn run_bench(path: &str, flags: &[(String, String)]) -> ExitCode {
    let repeats: usize = flag(flags, "repeat").and_then(|v| v.parse().ok()).unwrap_or(20);
    let source = match std::fs::read_to_string(path) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("{path}: {e}");
            return ExitCode::from(1);
        }
    };
    let ir = match Ir::parse(&source, path) {
        Ok(ir) => ir,
        Err(e) => {
            eprintln!("{path}: {e}");
            return ExitCode::from(1);
        }
    };
    let gates = ir.gates.len();
    let bytes = source.len();
    let cores = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1);

    println!("{VERSION}");
    println!("file            {path}");
    println!("gates           {gates}");
    println!("source bytes    {bytes}");
    println!("cores           {cores}");

    let start = Instant::now();
    for _ in 0..repeats {
        let _ = Ir::parse(&source, path).expect("parse");
    }
    let parse_ms = start.elapsed().as_secs_f64() * 1000.0 / repeats as f64;
    println!("parse           {parse_ms:8.3} ms/run   {:8.1} gates/ms",
             gates as f64 / parse_ms.max(1e-9));

    let topo = Topology::new(ir.num_qubits, &[]);
    let start = Instant::now();
    for _ in 0..repeats {
        let parsed = Ir::parse(&source, path).expect("parse");
        let _ = features(&parsed, Some(&topo));
    }
    let score_ms = start.elapsed().as_secs_f64() * 1000.0 / repeats as f64;
    println!("parse+cost      {score_ms:8.3} ms/run   {:8.1} gates/ms",
             gates as f64 / score_ms.max(1e-9));

    // Parallel ranking scaling: the pool is `copies` copies of this circuit.
    let copies = 32usize;
    let pool: Vec<Candidate> = (0..copies)
        .map(|i| Candidate { label: format!("copy{i:02}"), source: source.clone() })
        .collect();
    println!("rank pool       {copies} candidates");
    let mut baseline = 0.0;
    for threads in [1usize, 2, 4, 8, cores] {
        if threads > cores {
            continue;
        }
        let start = Instant::now();
        let ranked = rank(&pool, "balanced", &topo, threads);
        let ms = start.elapsed().as_secs_f64() * 1000.0;
        if threads == 1 {
            baseline = ms;
        }
        let speedup = if ms > 0.0 { baseline / ms } else { 0.0 };
        println!(
            "threads {threads:<3}     {ms:8.3} ms      speedup {speedup:5.2}x   unique {}",
            ranked.iter().filter(|r| r.error.is_none()).count()
        );
    }
    ExitCode::SUCCESS
}

fn run_selftest() -> ExitCode {
    let src = "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[3]; creg c[3];\n\
               h q[0]; t q[0]; t q[1]; t q[1]; cx q[0],q[1]; ccx q[0],q[1],q[2];\n\
               measure q[0]->c[0];";
    let ir = match Ir::parse(src, "selftest") {
        Ok(ir) => ir,
        Err(e) => {
            eprintln!("selftest: parse failed: {e}");
            return ExitCode::from(1);
        }
    };
    let f = features(&ir, None);
    // Hand-derived from the circuit above: 7 statements, three `t` plus one
    // `ccx` (T-cost 7), five layers deep (h, t, cx, ccx, measure) and a single
    // two-wire gate (`cx`; `ccx` has three wires and is costed as T).
    let checks = [
        ("gates", f.gates, 7u32),
        ("t_count", f.t_count, 3 + 7),
        ("depth", f.depth, 5),
        ("two_qubit", f.two_qubit, 1),
        ("measurements", f.measurements, 1),
    ];
    let mut failed = 0;
    for (name, got, want) in checks {
        if got != want {
            eprintln!("selftest: {name} = {got}, expected {want}");
            failed += 1;
        }
    }
    if failed > 0 {
        return ExitCode::from(1);
    }
    println!("{VERSION} selftest: ok ({} gates, T={}, depth={})",
             f.gates, f.t_count, f.depth);
    ExitCode::SUCCESS
}
