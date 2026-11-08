//! qomni-eqsat ??egglog equality-saturation engine for quantum circuits.
//!
//! Soundness contract: every rewrite is an exact matrix identity (up to
//! global phase where noted). Circuits are split at "wall" gates
//! (measure/reset/barrier) and at gates outside the supported
//! Clifford+T fragment; each maximal supported run is saturated
//! independently and the pieces are reassembled in order, so nothing
//! ever crosses a measurement boundary.
//!
//! Phase encoding: diagonal gates are unified as `Ph q k` =
//! diag(1, e^{i k pi/4}), k in 0..8. Adjacent phases fuse by table
//! lookup (64 rewrites), which is where T-count reduction comes from.

use qomni_parser::{Gate, Ir};
use std::fmt::Write as _;

const PI4: f64 = std::f64::consts::FRAC_PI_4;
/// Segments longer than this are returned untouched: saturation cost is
/// super-linear and a skipped segment is honest, a hung one is not.
const MAX_SEGMENT_GATES: usize = 400;

#[derive(Debug)]
pub struct EqsatResult {
    pub qasm: String,
    pub gates: usize,
    pub t_count: usize,
    pub segments: usize,
    pub saturated_segments: usize,
    pub skipped_segments: usize,
}

// ---------------------------------------------------------------------------
// Gate -> egglog term encoding
// ---------------------------------------------------------------------------

fn wires(g: &Gate) -> Vec<u32> {
    g.controls.iter().chain(g.qubits.iter()).copied().collect()
}

/// Phase angle -> Ph index k in 0..8, if theta is an exact multiple of pi/4.
fn phase_index(theta: f64) -> Option<i64> {
    let k = (theta / PI4).round() as i64;
    if (theta - k as f64 * PI4).abs() < 1e-9 {
        Some(k.rem_euclid(8))
    } else {
        None
    }
}

/// Returns Some(term) for supported gates, None for opaque ones.
/// An empty string means the gate is the identity and is dropped.
fn encode_gate(g: &Gate) -> Option<String> {
    let w = wires(g);
    let term = match g.name.as_str() {
        "id" => return Some(String::new()),
        "h" if w.len() == 1 => format!("(H {})", w[0]),
        "x" if w.len() == 1 => format!("(X {})", w[0]),
        "y" if w.len() == 1 => format!("(Y {})", w[0]),
        "sx" if w.len() == 1 => format!("(SX {})", w[0]),
        "sxdg" if w.len() == 1 => format!("(SXD {})", w[0]),
        "z" if w.len() == 1 => format!("(Ph {} 4)", w[0]),
        "s" if w.len() == 1 => format!("(Ph {} 2)", w[0]),
        "sdg" if w.len() == 1 => format!("(Ph {} 6)", w[0]),
        "t" if w.len() == 1 => format!("(Ph {} 1)", w[0]),
        "tdg" if w.len() == 1 => format!("(Ph {} 7)", w[0]),
        "cx" if w.len() == 2 => format!("(CX {} {})", w[0], w[1]),
        "cz" if w.len() == 2 => format!("(CZ {} {})", w[0], w[1]),
        "swap" if w.len() == 2 => format!("(SWAP {} {})", w[0], w[1]),
        // Rz/P-phase gates equal P(k*pi/4) up to a per-gate global phase;
        // the product of per-gate global phases is still global.
        "rz" | "u1" | "p" if w.len() == 1 => {
            let theta = g.params.first().copied().unwrap_or(0.0);
            match phase_index(theta) {
                Some(k) if k != 0 => format!("(Ph {} {})", w[0], k),
                Some(_) => return Some(String::new()),
                None => return None,
            }
        }
        _ => return None,
    };
    Some(term)
}

// ---------------------------------------------------------------------------
// egglog program generation
// ---------------------------------------------------------------------------

fn phase_fusion_rules() -> String {
    let mut out = String::new();
    for a in 0..8i64 {
        for b in 0..8i64 {
            let c = (a + b).rem_euclid(8);
            if c == 0 {
                let _ = writeln!(
                    out,
                    "(rewrite (QSeq (Ph q {a}) (QSeq (Ph q {b}) r)) r)"
                );
            } else {
                let _ = writeln!(
                    out,
                    "(rewrite (QSeq (Ph q {a}) (QSeq (Ph q {b}) r)) (QSeq (Ph q {c}) r))"
                );
            }
        }
    }
    out
}

fn commutation_rules() -> String {
    let mut out = String::new();
    // Diagonal phase on the CX control commutes exactly.
    for k in 0..8i64 {
        let _ = writeln!(
            out,
            "(rewrite (QSeq (Ph c {k}) (QSeq (CX c t) r)) (QSeq (CX c t) (QSeq (Ph c {k}) r)))"
        );
    }
    // X on the CX target commutes exactly.
    let _ = writeln!(
        out,
        "(rewrite (QSeq (X t) (QSeq (CX c t) r)) (QSeq (CX c t) (QSeq (X t) r)))"
    );
    // CZ is diagonal: a phase on either qubit commutes.
    for k in 0..8i64 {
        let _ = writeln!(
            out,
            "(rewrite (QSeq (Ph a {k}) (QSeq (CZ a b) r)) (QSeq (CZ a b) (QSeq (Ph a {k}) r)))"
        );
        let _ = writeln!(
            out,
            "(rewrite (QSeq (Ph b {k}) (QSeq (CZ a b) r)) (QSeq (CZ a b) (QSeq (Ph b {k}) r)))"
        );
    }
    out
}

fn rewrite_rules() -> String {
    let mut out = String::new();
    // Self-inverse gates: A . A = I
    for name in ["H", "X", "Y"] {
        let _ = writeln!(
            out,
            "(rewrite (QSeq ({n} q) (QSeq ({n} q) r)) r)",
            n = name
        );
    }
    for (a, b) in [("SX", "SXD"), ("SXD", "SX")] {
        let _ = writeln!(out, "(rewrite (QSeq ({a} q) (QSeq ({b} q) r)) r)");
    }
    // Self-inverse two-qubit gates (same arguments required).
    for name in ["CX", "CZ", "SWAP"] {
        let _ = writeln!(
            out,
            "(rewrite (QSeq ({n} a b) (QSeq ({n} a b) r)) r)",
            n = name
        );
    }
    // H X H = Z(=Ph 4);  H Z H = X   (exact identities)
    let _ = writeln!(
        out,
        "(rewrite (QSeq (H q) (QSeq (X q) (QSeq (H q) r))) (QSeq (Ph q 4) r))"
    );
    let _ = writeln!(
        out,
        "(rewrite (QSeq (H q) (QSeq (Ph q 4) (QSeq (H q) r))) (QSeq (X q) r))"
    );
    // (I x H) CX (I x H) = CZ  (exact identity)
    let _ = writeln!(
        out,
        "(rewrite (QSeq (H t) (QSeq (CX c t) (QSeq (H t) r))) (QSeq (CZ c t) r))"
    );
    // Safety: a zero phase is the identity.
    let _ = writeln!(out, "(rewrite (QSeq (Ph q 0) r) r)");
    out.push_str(&phase_fusion_rules());
    out.push_str(&commutation_rules());
    out
}

const DATATYPES: &str = "(datatype Gate (H i64) (X i64) (Y i64) (SX i64) (SXD i64) (Ph i64 i64) (CX i64 i64) (CZ i64 i64) (SWAP i64 i64))\n(datatype Circ (QCircNil) (QSeq Gate Circ))\n";

fn QSeq_term(gates: &[String]) -> String {
    let mut term = String::from("(QCircNil)");
    for g in gates.iter().rev() {
        term = format!("(QSeq {} {})", g, term);
    }
    term
}

// ---------------------------------------------------------------------------
// Extracted term -> QASM
// ---------------------------------------------------------------------------

#[derive(Debug)]
enum Sx {
    Atom(String),
    List(Vec<Sx>),
}

fn tokenize(src: &str) -> Vec<String> {
    let mut toks = Vec::new();
    let mut cur = String::new();
    for c in src.chars() {
        match c {
            '(' | ')' => {
                if !cur.is_empty() {
                    toks.push(std::mem::take(&mut cur));
                }
                toks.push(c.to_string());
            }
            c if c.is_whitespace() => {
                if !cur.is_empty() {
                    toks.push(std::mem::take(&mut cur));
                }
            }
            _ => cur.push(c),
        }
    }
    if !cur.is_empty() {
        toks.push(cur);
    }
    toks
}

fn parse_sx(toks: &[String], pos: &mut usize) -> Result<Sx, String> {
    if *pos >= toks.len() {
        return Err("unexpected end of term".into());
    }
    let t = toks[*pos].clone();
    *pos += 1;
    if t == "(" {
        let mut items = Vec::new();
        while *pos < toks.len() && toks[*pos] != ")" {
            items.push(parse_sx(toks, pos)?);
        }
        if *pos >= toks.len() {
            return Err("unclosed list".into());
        }
        *pos += 1; // consume ')'
        Ok(Sx::List(items))
    } else if t == ")" {
        Err("unexpected ')'".into())
    } else {
        Ok(Sx::Atom(t))
    }
}

fn sx_atom(s: &Sx) -> Option<&str> {
    match s {
        Sx::Atom(a) => Some(a),
        _ => None,
    }
}

fn sx_int(s: &Sx) -> Option<i64> {
    sx_atom(s)?.parse::<i64>().ok()
}

/// Ph k -> minimal {t,tdg,s,sdg,z} decomposition (k already mod 8).
fn phase_decomp(k: i64) -> &'static [&'static str] {
    match k.rem_euclid(8) {
        0 => &[],
        1 => &["t"],
        2 => &["s"],
        3 => &["t", "s"],
        4 => &["z"],
        5 => &["z", "t"],
        6 => &["sdg"],
        _ => &["tdg"],
    }
}

/// Decode one extracted `Circ` term into QASM lines.
/// Returns (gate_count, t_count).
fn decode_circ(term: &Sx, out: &mut String) -> Result<(usize, usize), String> {
    let mut gates = 0usize;
    let mut t_count = 0usize;
    let mut cur = term;
    loop {
        match cur {
            Sx::List(items) if items.len() == 1 && sx_atom(&items[0]).map_or(false, |a| a.eq_ignore_ascii_case("qcircnil")) => {
                return Ok((gates, t_count));
            }
            Sx::List(items) if items.len() == 3 => {
                let head = sx_atom(&items[0]).unwrap_or("");
                if !head.eq_ignore_ascii_case("QSeq") {
                    return Err(format!("expected QSeq, got '{head}'"));
                }
                let gate = &items[1];
                let rest = &items[2];
                let Sx::List(g) = gate else {
                    return Err(format!("expected gate list, got {gate:?}"));
                };
                if g.is_empty() {
                    return Err("empty gate term".into());
                }
                let name = sx_atom(&g[0]).unwrap_or("");
                let arg = |i: usize| -> Result<i64, String> {
                    g.get(i + 1)
                        .and_then(sx_int)
                        .ok_or_else(|| format!("bad arg {i} in {name}"))
                };
                match name {
                    "H" | "X" | "Y" | "SX" | "SXD" => {
                        let q = arg(0)?;
                        let lname = match name {
                            "H" => "h",
                            "X" => "x",
                            "Y" => "y",
                            "SX" => "sx",
                            _ => "sxdg",
                        };
                        let _ = writeln!(out, "{} q[{}];", lname, q);
                        gates += 1;
                    }
                    "Ph" => {
                        let q = arg(0)?;
                        let k = arg(1)?;
                        if k % 2 != 0 {
                            t_count += 1;
                        }
                        for gname in phase_decomp(k) {
                            let _ = writeln!(out, "{} q[{}];", gname, q);
                            gates += 1;
                        }
                    }
                    "CX" | "CZ" | "SWAP" => {
                        let a = arg(0)?;
                        let b = arg(1)?;
                        let lname = match name {
                            "CX" => "cx",
                            "CZ" => "cz",
                            _ => "swap",
                        };
                        let _ = writeln!(out, "{} q[{}],q[{}];", lname, a, b);
                        gates += 1;
                    }
                    other => return Err(format!("unknown gate '{other}'")),
                }
                cur = rest;
            }
            other => return Err(format!("expected QSeq/QCircNil, got {other:?}")),
        }
    }
}

// ---------------------------------------------------------------------------
// QASM emission for opaque (unsupported) gates
// ---------------------------------------------------------------------------

fn emit_opaque(out: &mut String, g: &Gate) {
    if g.name == "measure" {
        if let (Some(q), Some(c)) = (g.qubits.first(), g.clbits.first()) {
            let _ = writeln!(out, "measure q[{}] -> c[{}];", q, c);
        }
        return;
    }
    if g.name == "reset" {
        for q in &wires(g) {
            let _ = writeln!(out, "reset q[{}];", q);
        }
        return;
    }
    let w: Vec<String> = wires(g).iter().map(|q| format!("q[{}]", q)).collect();
    if g.params.is_empty() {
        let _ = writeln!(out, "{} {};", g.name, w.join(","));
    } else {
        let ps: Vec<String> = g.params.iter().map(|p| format!("{p}")).collect();
        let _ = writeln!(out, "{}({}) {};", g.name, ps.join(","), w.join(","));
    }
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

enum Part {
    /// Encoded terms plus the raw gates they came from (for oversized
    /// fallback re-emission).
    Unitary { terms: Vec<String>, raw: Vec<Gate> },
    Opaque(Gate),
}

/// Saturate every supported segment of `source` (OpenQASM 2.0 text) and
/// return the best extracted circuit as QASM.
pub fn saturate(source: &str, iterations: usize) -> Result<EqsatResult, String> {
    let ir = Ir::parse(source, "eqsat").map_err(|e| e.to_string())?;

    let mut parts: Vec<Part> = Vec::new();
    let mut terms: Vec<String> = Vec::new();
    let mut raw: Vec<Gate> = Vec::new();
    macro_rules! flush {
        () => {
            if !terms.is_empty() {
                parts.push(Part::Unitary {
                    terms: std::mem::take(&mut terms),
                    raw: std::mem::take(&mut raw),
                });
            }
        };
    }
    for g in &ir.gates {
        match encode_gate(g) {
            Some(t) if !t.is_empty() => {
                terms.push(t);
                raw.push(g.clone());
            }
            Some(_) => {} // id / zero-phase: dropped
            None => {
                flush!();
                parts.push(Part::Opaque(g.clone()));
            }
        }
    }
    flush!();

    // egglog program: datatypes + rules + one let per unitary run.
    let mut prog = String::new();
    prog.push_str(DATATYPES);
    prog.push('\n');
    prog.push_str(&rewrite_rules());
    prog.push('\n');
    let mut seg_lens: Vec<usize> = Vec::new();
    let mut ui = 0usize;
    for part in &parts {
        if let Part::Unitary { terms, .. } = part {
            seg_lens.push(terms.len());
            let _ = writeln!(prog, "(let $s{} {})", ui, QSeq_term(terms));
            ui += 1;
        }
    }
    let _ = writeln!(prog, "(run {})", iterations.max(1));
    for i in 0..ui {
        if seg_lens[i] <= MAX_SEGMENT_GATES {
            let _ = writeln!(prog, "(extract $s{})", i);
        }
    }

    if let Ok(path) = std::env::var("QOMNI_EQSAT_DEBUG") {
        let _ = std::fs::write(path, &prog);
    }
    let mut eg = egglog::EGraph::default();
    let outputs = eg
        .parse_and_run_program(None, &prog)
        .map_err(|e| format!("egglog: {e}"))?;

    // Collect ExtractBest outputs in segment order -> term strings.
    let mut extracted: Vec<Option<String>> = vec![None; ui];
    let mut out_i = 0usize;
    for o in &outputs {
        if let egglog::CommandOutput::ExtractBest(dag, _cost, term) = o {
            extracted[out_i] = Some(dag.to_string(*term));
            out_i += 1;
        }
    }

    // Reassemble QASM.
    let mut qasm = String::new();
    let _ = writeln!(qasm, "OPENQASM 2.0;");
    let _ = writeln!(qasm, "include \"qelib1.inc\";");
    let _ = writeln!(qasm, "qreg q[{}];", ir.num_qubits);
    if ir.num_clbits > 0 {
        let _ = writeln!(qasm, "creg c[{}];", ir.num_clbits);
    }

    let mut gates_out = 0usize;
    let mut t_out = 0usize;
    let mut saturated = 0usize;
    let mut skipped = 0usize;
    let mut idx = 0usize;
    for part in &parts {
        match part {
            Part::Unitary { raw, .. } => {
                match &extracted[idx] {
                    Some(text) => {
                        let toks = tokenize(text);
                        let mut pos = 0usize;
                        let sx = parse_sx(&toks, &mut pos)
                            .map_err(|e| format!("term parse: {e}: {text}"))?;
                        let (g, t) = decode_circ(&sx, &mut qasm)?;
                        gates_out += g;
                        t_out += t;
                        saturated += 1;
                    }
                    None => {
                        for g in raw {
                            emit_opaque(&mut qasm, g);
                            gates_out += 1;
                        }
                        skipped += 1;
                    }
                }
                idx += 1;
            }
            Part::Opaque(g) => emit_opaque(&mut qasm, g),
        }
    }

    Ok(EqsatResult {
        qasm,
        gates: gates_out,
        t_count: t_out,
        segments: ui,
        saturated_segments: saturated,
        skipped_segments: skipped,
    })
}
