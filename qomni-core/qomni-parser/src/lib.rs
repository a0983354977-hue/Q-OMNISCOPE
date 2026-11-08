//! qomni-parser - real OpenQASM 2.0 front end for the Rust core.
//!
//! Semantics intentionally mirror the Python front end in `qomni/ir.py`
//! statement for statement, so both cores agree on the same source:
//! registers with declaration-order offsets, `gate` definitions with
//! parameter substitution, QASM `^` precedence (tighter than `*`),
//! scalar-to-register broadcasting and the measure width rule. Anything
//! outside OpenQASM 2.0 (opaque, classical conditionals) is rejected with a
//! line number instead of being silently dropped.

use std::collections::HashMap;
use std::fmt;
use std::fs;
use std::path::Path;

// ---------------------------------------------------------------------------
// Gate tables (identical to the Python front end)
// ---------------------------------------------------------------------------

pub fn canonical_name(raw: &str) -> String {
    let lower = raw.to_ascii_lowercase();
    match lower.as_str() {
        "p" => "u1".to_string(),
        "u0" => "id".to_string(),
        "tof" => "ccx".to_string(),
        "cnot" => "cx".to_string(),
        "fredkin" => "cswap".to_string(),
        "not" => "x".to_string(),
        "cphase" => "cp".to_string(),
        _ => lower,
    }
}

pub fn arity(name: &str) -> Option<usize> {
    Some(match name {
        "h" | "x" | "y" | "z" | "s" | "sdg" | "t" | "tdg" | "id" | "sx" | "sxdg" => 1,
        "rx" | "ry" | "rz" | "u1" | "u2" | "u3" | "u" => 1,
        "cx" | "cz" | "cy" | "ch" | "swap" | "crx" | "cry" | "crz" | "cp" | "cu1" | "cu3"
        | "rzz" | "rxx" => 2,
        "ccx" | "ccz" | "cswap" => 3,
        _ => return None,
    })
}

pub fn controlled(name: &str) -> usize {
    match name {
        "cx" | "cz" | "cy" | "ch" | "crx" | "cry" | "crz" | "cp" | "cu1" | "cu3" | "rzz"
        | "rxx" | "cswap" => 1,
        "ccx" | "ccz" => 2,
        _ => 0,
    }
}

pub fn param_keys(name: &str) -> Option<&'static [&'static str]> {
    Some(match name {
        "u" | "u3" => &["theta", "phi", "lam"],
        "u2" => &["phi", "lam"],
        "u1" => &["theta"],
        "rx" | "ry" | "rz" | "rzz" | "rxx" | "cp" | "cu1" | "crz" | "crx" | "cry" => &["theta"],
        "cu3" => &["theta", "phi", "lam"],
        _ => return None,
    })
}

// ---------------------------------------------------------------------------
// IR
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, PartialEq)]
pub struct Gate {
    pub name: String,
    pub controls: Vec<u32>,
    pub qubits: Vec<u32>,
    pub clbits: Vec<u32>,
    pub params: Vec<f64>,
}

impl Gate {
    pub fn param(&self, key: &str) -> Option<f64> {
        let keys = param_keys(&self.name)?;
        let idx = keys.iter().position(|k| *k == key)?;
        self.params.get(idx).copied()
    }

    pub fn is_measure(&self) -> bool {
        self.name == "measure"
    }

    pub fn is_wall(&self) -> bool {
        matches!(self.name.as_str(), "measure" | "reset" | "barrier")
    }
}

#[derive(Clone, Debug, Default)]
pub struct Ir {
    pub name: String,
    pub num_qubits: u32,
    pub num_clbits: u32,
    pub gates: Vec<Gate>,
}

impl Ir {
    pub fn parse(src: &str, name: &str) -> Result<Ir, ParseError> {
        Parser::new().parse(src, name)
    }

    pub fn from_file(path: impl AsRef<Path>) -> Result<Ir, ParseError> {
        let path = path.as_ref();
        let text = fs::read_to_string(path).map_err(|e| ParseError {
            message: format!("cannot read {}: {e}", path.display()),
            line: 0,
        })?;
        Ir::parse(&text, &path.display().to_string())
    }

    pub fn measurement_count(&self) -> usize {
        self.gates.iter().filter(|g| g.is_measure()).count()
    }
}

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParseError {
    pub message: String,
    pub line: usize,
}

impl fmt::Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        if self.line > 0 {
            write!(f, "line {}: {}", self.line, self.message)
        } else {
            write!(f, "{}", self.message)
        }
    }
}

impl std::error::Error for ParseError {}

fn err<T>(line: usize, message: impl Into<String>) -> Result<T, ParseError> {
    Err(ParseError { message: message.into(), line })
}

// ---------------------------------------------------------------------------
// Expressions
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
pub enum Expr {
    Num(f64),
    Var(String),
    Neg(Box<Expr>),
    Bin(u8, Box<Expr>, Box<Expr>),
    Call(String, Box<Expr>),
}

impl Expr {
    pub fn eval(&self, env: &HashMap<String, f64>) -> Result<f64, String> {
        Ok(match self {
            Expr::Num(v) => *v,
            Expr::Var(name) => match name.as_str() {
                "pi" => std::f64::consts::PI,
                "e" => std::f64::consts::E,
                "tau" => std::f64::consts::TAU,
                other => *env
                    .get(other)
                    .ok_or_else(|| format!("unknown constant '{other}'"))?,
            },
            Expr::Neg(inner) => -inner.eval(env)?,
            Expr::Bin(op, a, b) => {
                let a = a.eval(env)?;
                let b = b.eval(env)?;
                match op {
                    b'+' => a + b,
                    b'-' => a - b,
                    b'*' => a * b,
                    b'/' => a / b,
                    b'^' => a.powf(b),
                    _ => return Err("unsupported operator".to_string()),
                }
            }
            Expr::Call(name, arg) => {
                let v = arg.eval(env)?;
                match name.as_str() {
                    "sin" => v.sin(),
                    "cos" => v.cos(),
                    "tan" => v.tan(),
                    "exp" => v.exp(),
                    "sqrt" => v.sqrt(),
                    "ln" | "log" => v.ln(),
                    other => return Err(format!("unknown function '{other}'")),
                }
            }
        })
    }
}

struct ExprParser<'a> {
    s: &'a [u8],
    pos: usize,
    line: usize,
}

impl<'a> ExprParser<'a> {
    fn new(text: &'a str, line: usize) -> Self {
        Self { s: text.as_bytes(), pos: 0, line }
    }

    fn parse_complete(mut self) -> Result<Expr, ParseError> {
        let e = self.parse_sum()?;
        self.skip_ws();
        if self.pos != self.s.len() {
            return err(self.line, "trailing characters in expression");
        }
        Ok(e)
    }

    fn skip_ws(&mut self) {
        while self.pos < self.s.len() && (self.s[self.pos] as char).is_whitespace() {
            self.pos += 1;
        }
    }

    fn peek(&self) -> Option<char> {
        self.s.get(self.pos).map(|b| *b as char)
    }

    fn bump(&mut self) -> Option<char> {
        let c = self.peek()?;
        self.pos += 1;
        Some(c)
    }

    fn parse_sum(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_term()?;
        loop {
            self.skip_ws();
            match self.peek() {
                Some('+') | Some('-') => {
                    let op = self.bump().unwrap() as u8;
                    let right = self.parse_term()?;
                    left = Expr::Bin(op, Box::new(left), Box::new(right));
                }
                _ => return Ok(left),
            }
        }
    }

    fn parse_term(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_unary()?;
        loop {
            self.skip_ws();
            match self.peek() {
                Some('*') | Some('/') => {
                    let op = self.bump().unwrap() as u8;
                    let right = self.parse_unary()?;
                    left = Expr::Bin(op, Box::new(left), Box::new(right));
                }
                _ => return Ok(left),
            }
        }
    }

    fn parse_unary(&mut self) -> Result<Expr, ParseError> {
        self.skip_ws();
        match self.peek() {
            Some('-') => {
                self.bump();
                Ok(Expr::Neg(Box::new(self.parse_unary()?)))
            }
            Some('+') => {
                self.bump();
                self.parse_unary()
            }
            _ => self.parse_pow(),
        }
    }

    /// `^` binds tighter than `*` and is right associative (QASM 2 grammar).
    fn parse_pow(&mut self) -> Result<Expr, ParseError> {
        let base = self.parse_atom()?;
        self.skip_ws();
        if self.peek() == Some('^') {
            self.bump();
            let exp = self.parse_unary()?;
            return Ok(Expr::Bin(b'^', Box::new(base), Box::new(exp)));
        }
        Ok(base)
    }

    fn parse_atom(&mut self) -> Result<Expr, ParseError> {
        self.skip_ws();
        match self.peek() {
            None => err(self.line, "unexpected end of expression"),
            Some('(') => {
                self.bump();
                let inner = self.parse_sum()?;
                self.skip_ws();
                if self.peek() != Some(')') {
                    return err(self.line, "missing ')' in expression");
                }
                self.bump();
                Ok(inner)
            }
            Some(c) if c.is_ascii_digit() || c == '.' => self.parse_number(),
            Some(c) if c.is_ascii_alphabetic() || c == '_' => {
                let start = self.pos;
                while let Some(c) = self.peek() {
                    if c.is_ascii_alphanumeric() || c == '_' {
                        self.pos += 1;
                    } else {
                        break;
                    }
                }
                let name = String::from_utf8_lossy(&self.s[start..self.pos]).to_string();
                self.skip_ws();
                if self.peek() == Some('(') {
                    self.bump();
                    let arg = self.parse_sum()?;
                    self.skip_ws();
                    if self.peek() != Some(')') {
                        return err(self.line, "missing ')' after function argument");
                    }
                    self.bump();
                    return Ok(Expr::Call(name, Box::new(arg)));
                }
                Ok(Expr::Var(name))
            }
            Some(other) => err(self.line, format!("unexpected character '{other}' in expression")),
        }
    }

    fn parse_number(&mut self) -> Result<Expr, ParseError> {
        let start = self.pos;
        while matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
            self.pos += 1;
        }
        if self.peek() == Some('.') {
            self.pos += 1;
            while matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
                self.pos += 1;
            }
        }
        if matches!(self.peek(), Some('e') | Some('E')) {
            let save = self.pos;
            self.pos += 1;
            if matches!(self.peek(), Some('+') | Some('-')) {
                self.pos += 1;
            }
            if matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
                while matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
                    self.pos += 1;
                }
            } else {
                self.pos = save;
            }
        }
        let text = String::from_utf8_lossy(&self.s[start..self.pos]).to_string();
        match text.parse::<f64>() {
            Ok(v) => Ok(Expr::Num(v)),
            Err(_) => err(self.line, format!("bad numeric literal '{text}'")),
        }
    }
}

fn parse_expr(text: &str, line: usize) -> Result<Expr, ParseError> {
    ExprParser::new(text.trim(), line).parse_complete()
}

// ---------------------------------------------------------------------------
// Statement splitting
// ---------------------------------------------------------------------------

fn preprocess(src: &str) -> Result<Vec<(usize, String)>, ParseError> {
    let chars: Vec<char> = src.chars().collect();
    let n = chars.len();
    let mut out: Vec<(usize, String)> = Vec::new();
    let mut buf = String::new();
    let mut depth: i32 = 0;
    let mut line = 1usize;
    let mut pending: Option<usize> = None;
    let mut i = 0usize;

    fn flush(buf: &mut String, pending: &mut Option<usize>, line: usize,
             out: &mut Vec<(usize, String)>) {
        let stmt = buf.trim().to_string();
        if !stmt.is_empty() {
            out.push((pending.unwrap_or(line), stmt));
        }
        buf.clear();
        *pending = None;
    }

    while i < n {
        let c = chars[i];
        if c == '/' && i + 1 < n && chars[i + 1] == '/' {
            while i < n && chars[i] != '\n' {
                i += 1;
            }
            continue;
        }
        if c == '/' && i + 1 < n && chars[i + 1] == '*' {
            i += 2;
            while i + 1 < n && !(chars[i] == '*' && chars[i + 1] == '/') {
                if chars[i] == '\n' {
                    line += 1;
                }
                i += 1;
            }
            i = (i + 2).min(n);
            continue;
        }
        match c {
            '{' => {
                if pending.is_none() {
                    pending = Some(line);
                }
                depth += 1;
                buf.push(c);
            }
            '}' => {
                depth -= 1;
                if depth < 0 {
                    return err(line, "unbalanced '}'");
                }
                buf.push(c);
                if depth == 0 {
                    flush(&mut buf, &mut pending, line, &mut out);
                }
            }
            ';' if depth == 0 => flush(&mut buf, &mut pending, line, &mut out),
            _ => {
                if pending.is_none() && !c.is_whitespace() {
                    pending = Some(line);
                }
                buf.push(c);
            }
        }
        if c == '\n' {
            line += 1;
        }
        i += 1;
    }
    if depth != 0 {
        return err(line, "unbalanced '{': unterminated gate body");
    }
    if let Some(l) = pending {
        let leftover = buf.trim();
        if !leftover.is_empty() {
            return err(l, format!("unterminated statement: '{}'", truncate(leftover, 80)));
        }
    }
    Ok(out)
}

fn truncate(s: &str, n: usize) -> String {
    if s.chars().count() <= n {
        s.to_string()
    } else {
        format!("{}...", s.chars().take(n).collect::<String>())
    }
}

fn split_head(stmt: &str) -> (String, &str) {
    let s = stmt.trim_start();
    let mut end = s.len();
    for (i, c) in s.char_indices() {
        if c.is_whitespace() || c == '(' || c == '{' {
            end = i;
            break;
        }
    }
    (s[..end].to_string(), &s[end..])
}

fn split_top_commas(text: &str) -> Vec<String> {
    let mut parts = Vec::new();
    let mut buf = String::new();
    let mut depth = 0i32;
    for c in text.chars() {
        match c {
            '(' => {
                depth += 1;
                buf.push(c);
            }
            ')' => {
                depth -= 1;
                buf.push(c);
            }
            ',' if depth == 0 => {
                parts.push(buf.trim().to_string());
                buf.clear();
            }
            _ => buf.push(c),
        }
    }
    let tail = buf.trim().to_string();
    if !tail.is_empty() {
        parts.push(tail);
    }
    parts.retain(|p| !p.is_empty());
    parts
}

/// Split `(params) args` into parameter text and argument text.
fn split_params_args(rest: &str) -> Result<(String, String), ParseError> {
    let s = rest.trim_start();
    if !s.starts_with('(') {
        return Ok((String::new(), s.to_string()));
    }
    let mut depth = 0i32;
    for (i, c) in s.char_indices() {
        match c {
            '(' => depth += 1,
            ')' => {
                depth -= 1;
                if depth == 0 {
                    return Ok((s[1..i].to_string(), s[i + c.len_utf8()..].trim().to_string()));
                }
            }
            _ => {}
        }
    }
    Ok((String::new(), s.to_string()))
}

// ---------------------------------------------------------------------------
// Gate definitions
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
struct BodyOp {
    name: String,
    params: Vec<Expr>,
    args: Vec<String>,
}

#[derive(Clone, Debug)]
struct GateDef {
    params: Vec<String>,
    qargs: Vec<String>,
    ops: Vec<BodyOp>,
}

fn parse_gate_def(head: &str, body: &str, line: usize) -> Result<(String, GateDef), ParseError> {
    let s = head.trim();
    let name_end = s
        .find(|c: char| c == '(' || c.is_whitespace())
        .unwrap_or(s.len());
    let name = canonical_name(s[..name_end].trim());
    let after_name = s[name_end..].trim_start();
    let (param_text, after_params) = if let Some(strip) = after_name.strip_prefix('(') {
        match strip.find(')') {
            Some(close) => (strip[..close].to_string(), strip[close + 1..].trim()),
            None => return err(line, "missing ')' in gate declaration"),
        }
    } else {
        (String::new(), after_name)
    };
    let params = split_top_commas(&param_text);
    let qargs = split_top_commas(after_params);

    let body_text = body.trim();
    let inner = body_text
        .strip_prefix('{')
        .and_then(|t| t.strip_suffix('}'))
        .ok_or_else(|| ParseError { message: "malformed gate body".to_string(), line })?;

    let mut ops = Vec::new();
    for (op_line, stmt) in preprocess(inner)? {
        let (raw_name, rest) = split_head(&stmt);
        let (param_spec, arg_spec) = split_params_args(rest)?;
        let mut exprs = Vec::new();
        for text in split_top_commas(&param_spec) {
            exprs.push(parse_expr(&text, line)?);
        }
        let args = split_top_commas(&arg_spec)
            .into_iter()
            .map(|a| a.trim().to_string())
            .collect();
        let _ = op_line;
        ops.push(BodyOp { name: canonical_name(&raw_name), params: exprs, args });
    }
    Ok((name, GateDef { params, qargs, ops }))
}

// ---------------------------------------------------------------------------
// Parser
// ---------------------------------------------------------------------------

struct Parser {
    qregs: HashMap<String, (u32, u32)>,
    cregs: HashMap<String, (u32, u32)>,
    defs: HashMap<String, GateDef>,
    gates: Vec<Gate>,
    num_qubits: u32,
    num_clbits: u32,
}

impl Parser {
    fn new() -> Self {
        Self {
            qregs: HashMap::new(),
            cregs: HashMap::new(),
            defs: HashMap::new(),
            gates: Vec::new(),
            num_qubits: 0,
            num_clbits: 0,
        }
    }

    fn parse(mut self, src: &str, name: &str) -> Result<Ir, ParseError> {
        for (line, stmt) in preprocess(src)? {
            let (head, rest) = split_head(&stmt);
            match head.to_ascii_lowercase().as_str() {
                "openqasm" | "include" => continue,
                "qreg" => self.declare_register(&rest, line, true)?,
                "creg" => self.declare_register(&rest, line, false)?,
                "gate" => {
                    let brace = stmt.find('{').unwrap_or(stmt.len());
                    let header = stmt["gate".len()..brace].to_string();
                    let body = stmt[brace..].to_string();
                    let (def_name, def) = parse_gate_def(&header, &body, line)?;
                    self.defs.insert(def_name, def);
                }
                "opaque" => return err(line, "opaque gate declarations are not supported"),
                "if" => return err(line, "classical conditionals (if) are not supported"),
                "measure" => self.apply_measure(&rest, line)?,
                "reset" => self.apply_reset(&rest, line)?,
                "barrier" => self.apply_barrier(&rest, line)?,
                _ => self.apply_statement(&stmt, None, None, 0, line)?,
            }
        }

        Ok(Ir {
            name: name.to_string(),
            num_qubits: self.num_qubits,
            num_clbits: self.num_clbits,
            gates: self.gates,
        })
    }

    fn declare_register(&mut self, rest: &str, line: usize, quantum: bool) -> Result<(), ParseError> {
        let s = rest.trim();
        let open = match s.find('[') {
            Some(p) => p,
            None => return err(line, format!("malformed register declaration '{s}'")),
        };
        let close = match s.find(']') {
            Some(p) => p,
            None => return err(line, format!("malformed register declaration '{s}'")),
        };
        let name = s[..open].trim().to_string();
        let size: u32 = match s[open + 1..close].trim().parse() {
            Ok(v) => v,
            Err(_) => return err(line, format!("bad register size in '{s}'")),
        };
        let table = if quantum { &mut self.qregs } else { &mut self.cregs };
        if table.contains_key(&name) {
            return err(line, format!("duplicate register '{name}'"));
        }
        if quantum {
            table.insert(name, (self.num_qubits, size));
            self.num_qubits += size;
        } else {
            table.insert(name, (self.num_clbits, size));
            self.num_clbits += size;
        }
        Ok(())
    }

    fn groups(&self, spec: &str, table: &HashMap<String, (u32, u32)>, kind: &str,
              line: usize) -> Result<Vec<Vec<u32>>, ParseError> {
        let mut pairs: Vec<(Vec<u32>, bool)> = Vec::new();
        for token in split_top_commas(spec) {
            let token = token.trim();
            if let Some(open) = token.find('[') {
                let close = match token.find(']') {
                    Some(p) => p,
                    None => return err(line, format!("malformed {kind} argument '{token}'")),
                };
                let reg = token[..open].trim();
                let idx: u32 = match token[open + 1..close].trim().parse() {
                    Ok(v) => v,
                    Err(_) => return err(line, format!("bad {kind} index in '{token}'")),
                };
                match table.get(reg) {
                    Some((offset, size)) => {
                        if idx >= *size {
                            return err(line, format!("index {idx} out of range for {reg}[{size}]"));
                        }
                        pairs.push((vec![offset + idx], true));
                    }
                    None => return err(line, format!("unknown {kind} register '{reg}'")),
                }
            } else if let Some((offset, size)) = table.get(token) {
                pairs.push((((*offset)..(*offset + *size)).collect(), false));
            } else {
                return err(line, format!("unknown {kind} argument '{token}'"));
            }
        }
        broadcast(pairs, line)
    }

    fn qargs(&self, spec: &str, line: usize) -> Result<Vec<Vec<u32>>, ParseError> {
        self.groups(spec, &self.qregs, "qubit", line)
    }

    fn cargs(&self, spec: &str, line: usize) -> Result<Vec<Vec<u32>>, ParseError> {
        self.groups(spec, &self.cregs, "classical", line)
    }

    fn apply_measure(&mut self, rest: &str, line: usize) -> Result<(), ParseError> {
        let (left, right) = match rest.split_once("->") {
            Some(pair) => pair,
            None => return err(line, "malformed measure (missing '->')"),
        };
        let qg = self.qargs(left, line)?;
        let cg = self.cargs(right, line)?;
        let mut widths: Vec<usize> = Vec::new();
        for g in qg.iter().chain(cg.iter()) {
            if !widths.contains(&g.len()) {
                widths.push(g.len());
            }
        }
        if qg.len() != cg.len() || widths.len() != 1 {
            return err(line, "measure needs equal quantum/classical widths");
        }
        for (qs, cs) in qg.iter().zip(cg.iter()) {
            self.gates.push(Gate {
                name: "measure".to_string(),
                controls: Vec::new(),
                qubits: vec![qs[0]],
                clbits: vec![cs[0]],
                params: Vec::new(),
            });
        }
        Ok(())
    }

    fn apply_reset(&mut self, rest: &str, line: usize) -> Result<(), ParseError> {
        for group in self.qargs(rest, line)? {
            for q in group {
                self.gates.push(Gate {
                    name: "reset".to_string(),
                    controls: Vec::new(),
                    qubits: vec![q],
                    clbits: Vec::new(),
                    params: Vec::new(),
                });
            }
        }
        Ok(())
    }

    fn apply_barrier(&mut self, rest: &str, line: usize) -> Result<(), ParseError> {
        let mut wires = Vec::new();
        if !rest.trim().is_empty() {
            for group in self.qargs(rest, line)? {
                wires.extend(group);
            }
        }
        self.gates.push(Gate {
            name: "barrier".to_string(),
            controls: Vec::new(),
            qubits: wires,
            clbits: Vec::new(),
            params: Vec::new(),
        });
        Ok(())
    }

    fn apply_statement(&mut self, stmt: &str, env: Option<&HashMap<String, f64>>,
                       qmap: Option<&HashMap<String, u32>>, depth: usize,
                       line: usize) -> Result<(), ParseError> {
        let (raw_name, rest) = split_head(stmt);
        let name = canonical_name(&raw_name);
        let (param_spec, arg_spec) = split_params_args(rest)?;

        let empty = HashMap::new();
        let env = env.unwrap_or(&empty);
        let mut params = Vec::new();
        for text in split_top_commas(&param_spec) {
            let expr = parse_expr(&text, line)?;
            match expr.eval(env) {
                Ok(v) => params.push(v),
                Err(msg) => return err(line, format!("bad parameter '{text}': {msg}")),
            }
        }

        let groups = if let Some(map) = qmap {
            let mut pairs: Vec<(Vec<u32>, bool)> = Vec::new();
            for token in split_top_commas(&arg_spec) {
                match map.get(token.trim()) {
                    Some(q) => pairs.push((vec![*q], true)),
                    None => {
                        return err(line, format!(
                            "gate body may only use declared qubit arguments, got '{}'",
                            token.trim()))
                    }
                }
            }
            broadcast(pairs, line)?
        } else {
            self.qargs(&arg_spec, line)?
        };

        self.apply_parts(name, params, groups, depth, line)
    }

    fn apply_parts(&mut self, name: String, params: Vec<f64>, groups: Vec<Vec<u32>>,
                   depth: usize, line: usize) -> Result<(), ParseError> {
        if depth > 32 {
            return err(line, "gate definition recursion too deep (cycle?)");
        }

        if let Some(def) = self.defs.get(&name).cloned() {
            if params.len() != def.params.len() {
                return err(line, format!("gate '{name}' expects {} params, got {}",
                                         def.params.len(), params.len()));
            }
            if groups.len() != def.qargs.len() {
                return err(line, format!("gate '{name}' expects {} qubits, got {}",
                                         def.qargs.len(), groups.len()));
            }
            let mut penv: HashMap<String, f64> = HashMap::new();
            for (key, value) in def.params.iter().zip(params.iter()) {
                penv.insert(key.clone(), *value);
            }
            let n = groups.iter().map(|g| g.len()).max().unwrap_or(1);
            for slice in 0..n {
                let mut sub: HashMap<String, u32> = HashMap::new();
                for (formal, group) in def.qargs.iter().zip(groups.iter()) {
                    sub.insert(formal.clone(), group[slice]);
                }
                for op in &def.ops {
                    let mut values = Vec::new();
                    for expr in &op.params {
                        match expr.eval(&penv) {
                            Ok(v) => values.push(v),
                            Err(msg) => return err(line, format!("bad parameter: {msg}")),
                        }
                    }
                    let mut pairs: Vec<(Vec<u32>, bool)> = Vec::new();
                    for arg in &op.args {
                        match sub.get(arg.trim()) {
                            Some(q) => pairs.push((vec![*q], true)),
                            None => {
                                return err(line, format!(
                                    "gate body references undeclared qubit '{}'", arg.trim()))
                            }
                        }
                    }
                    let op_groups = broadcast(pairs, line)?;
                    self.apply_parts(op.name.clone(), values, op_groups, depth + 1, line)?;
                }
            }
            return Ok(());
        }

        let expected = match arity(&name) {
            Some(a) => a,
            None => return err(line, format!("unknown gate '{name}'")),
        };
        if groups.len() != expected {
            return err(line, format!("gate '{name}' expects {expected} qubit args, got {}",
                                     groups.len()));
        }
        let keys = param_keys(&name).unwrap_or(&[]);
        if params.len() != keys.len() {
            return err(line, format!("gate '{name}' expects {} params, got {}",
                                     keys.len(), params.len()));
        }

        let nctl = controlled(&name);
        let n = groups.iter().map(|g| g.len()).max().unwrap_or(1);
        for slice in 0..n {
            let wires: Vec<u32> = groups.iter().map(|g| g[slice]).collect();
            self.gates.push(Gate {
                name: name.clone(),
                controls: wires[..nctl].to_vec(),
                qubits: wires[nctl..].to_vec(),
                clbits: Vec::new(),
                params: params.clone(),
            });
        }
        Ok(())
    }
}

fn broadcast(pairs: Vec<(Vec<u32>, bool)>, line: usize) -> Result<Vec<Vec<u32>>, ParseError> {
    if pairs.is_empty() {
        return Ok(Vec::new());
    }
    let mut lengths: Vec<usize> = Vec::new();
    for (group, scalar) in &pairs {
        if !scalar && !lengths.contains(&group.len()) {
            lengths.push(group.len());
        }
    }
    if lengths.len() > 1 {
        return err(line, "register arguments must have equal length");
    }
    let n = lengths.first().copied().unwrap_or(1);
    Ok(pairs
        .into_iter()
        .map(|(group, scalar)| {
            if scalar {
                let mut out = Vec::with_capacity(n * group.len());
                for _ in 0..n {
                    out.extend(&group);
                }
                out
            } else {
                group
            }
        })
        .collect())
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(src: &str) -> Ir {
        Ir::parse(src, "t").expect("parse")
    }

    #[test]
    fn registers_and_offsets() {
        let ir = parse(
            "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; qreg r[2]; creg c[1]; creg d[2];\n\
             h q[0]; cx q,r; measure r[1] -> d[1];",
        );
        assert_eq!(ir.num_qubits, 4);
        assert_eq!(ir.num_clbits, 3);
        // `cx q,r` is pairwise, so the two slices are (q[0],r[0]) and (q[1],r[1]).
        assert_eq!(ir.gates[1].controls, vec![0]);
        assert_eq!(ir.gates[1].qubits, vec![2]);
        assert_eq!(ir.gates[2].controls, vec![1]);
        assert_eq!(ir.gates[2].qubits, vec![3]);
        let last = ir.gates.last().unwrap();
        assert_eq!(last.qubits, vec![3]);
        assert_eq!(last.clbits, vec![2]);
    }

    #[test]
    fn power_binds_tighter_than_times() {
        let ir = parse("OPENQASM 2.0; qreg q[1]; rz(1/2^1*pi) q[0];");
        let theta = ir.gates[0].param("theta").unwrap();
        assert!((theta - std::f64::consts::FRAC_PI_2).abs() < 1e-12, "{theta}");
    }

    #[test]
    fn gate_definition_expands_with_parameters() {
        let ir = parse(
            "OPENQASM 2.0; qreg q[2]; gate pair(theta) a,b { u1(theta/2) a; cx a,b; u1(theta/2) b; }\n\
             pair(pi) q[0],q[1];",
        );
        assert_eq!(ir.gates.len(), 3);
        assert_eq!(ir.gates[0].param("theta").unwrap(), std::f64::consts::FRAC_PI_2);
        assert_eq!(ir.gates[1].controls, vec![0]);
        assert_eq!(ir.gates[1].qubits, vec![1]);
        assert_eq!(ir.gates[2].qubits, vec![1]);
    }

    #[test]
    fn rejects_unsupported_and_bad_input() {
        assert!(Ir::parse("OPENQASM 2.0; qreg q[1]; foo q[0];", "t").is_err());
        assert!(Ir::parse("OPENQASM 2.0; qreg q[1]; creg c[1]; if(c==1) x q[0];", "t").is_err());
        assert!(Ir::parse("OPENQASM 2.0; qreg q[2]; creg c[1]; measure q -> c;", "t").is_err());
        assert!(Ir::parse("OPENQASM 2.0; qreg q[1]; h q[3];", "t").is_err());
        assert!(Ir::parse("OPENQASM 2.0; qreg q[1]; h q[0];", "t").is_ok());
    }
}
