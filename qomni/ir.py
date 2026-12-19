"""Unified IR (v0.2) - canonical circuit exchange format.

All engines translate to/from this dict-based IR so no engine ever sees
another engine's native format directly.

Schema (ir_version "0.2.0"):
{
  "ir_version": "0.2.0",
  "name": str,
  "num_qubits": int,
  "num_clbits": int,
  "gates": [
    {"name": "h", "qubits": [0], "controls": [], "params": {}, "clbits": []}
    ...
  ],
  "global_phase": 0.0,
  "meta": { ... }
}

Gate names are OpenQASM-2 canonical: h x y z s sdg t tdg id sx sxdg
rx ry rz u1 u2 u3 u cx cz cy ch swap cp crz crx cry rzz rxx
ccx ccz cswap measure reset barrier.

Conventions:
  * `qubits` holds the *target* wires; `controls` holds control wires.
    OpenQASM argument order (controls first) is reconstructed on export.
  * Param names follow OpenQASM 2 signatures: u2(phi,lam), u1(theta),
    cp(theta), cu3(theta,phi,lam); everything else uses "theta"/"lam".
  * Exactness: this IR is phase-exact. Every translation keeps `u1`
    (= diag(1, e^{i*theta})) distinct from `rz` (= diag(e^-i*theta/2,
    e^i*theta/2)); only the PyZX bridge deliberately trades a global
    phase, and it records that in `global_phase`/`meta`.

The parser is a real OpenQASM 2.0 front end (registers, `gate`
definitions with parameter substitution, expressions with pi/arithmetic,
measure/reset/barrier). It does not read `qelib1.inc`: the standard gate
library is built in, so no file lookup is required.
"""

from __future__ import annotations

import ast
import copy
import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

IR_VERSION = "0.2.0"

TWO_PI = 2.0 * math.pi


class QasmError(ValueError):
    """Raised when OpenQASM input cannot be represented."""


class QasmExportError(ValueError):
    """Raised when an IR gate has no faithful OpenQASM 2.0 encoding."""


@dataclass
class Gate:
    name: str
    qubits: list[int] = field(default_factory=list)   # targets
    controls: list[int] = field(default_factory=list)
    clbits: list[int] = field(default_factory=list)
    params: dict[str, float] = field(default_factory=dict)

    @property
    def wires(self) -> list[int]:
        return self.controls + self.qubits

    def copy(self) -> "Gate":
        return Gate(self.name, list(self.qubits), list(self.controls),
                    list(self.clbits), dict(self.params))

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "qubits": list(self.qubits),
            "controls": list(self.controls),
            "clbits": list(self.clbits),
            "params": dict(self.params),
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "Gate":
        return Gate(
            name=d["name"],
            qubits=list(d.get("qubits", [])),
            controls=list(d.get("controls", [])),
            clbits=list(d.get("clbits", [])),
            params=dict(d.get("params", {})),
        )


# ---------------------------------------------------------------------------
# Gate tables
# ---------------------------------------------------------------------------

# Exact parameter signatures, in OpenQASM 2 argument order.
PARAM_KEYS: dict[str, tuple[str, ...]] = {
    "u": ("theta", "phi", "lam"),
    "u3": ("theta", "phi", "lam"),
    "u2": ("phi", "lam"),
    "u1": ("theta",),
    "rx": ("theta",),
    "ry": ("theta",),
    "rz": ("theta",),
    "rzz": ("theta",),
    "rxx": ("theta",),
    "cp": ("theta",),
    "cu1": ("theta",),
    "crz": ("theta",),
    "crx": ("theta",),
    "cry": ("theta",),
    "cu3": ("theta", "phi", "lam"),
}

# Name -> total wire count.
ARITY: dict[str, int] = {
    "h": 1, "x": 1, "y": 1, "z": 1, "s": 1, "sdg": 1, "t": 1, "tdg": 1,
    "id": 1, "sx": 1, "sxdg": 1, "u0": 1,
    "rx": 1, "ry": 1, "rz": 1, "u1": 1, "u2": 1, "u3": 1, "u": 1,
    "cx": 2, "cz": 2, "cy": 2, "ch": 2, "swap": 2,
    "crx": 2, "cry": 2, "crz": 2, "cp": 2, "cu1": 2, "cu3": 2,
    "rzz": 2, "rxx": 2,
    "ccx": 3, "ccz": 3, "cswap": 3,
    "measure": 1, "reset": 1,
}

# Gate -> number of leading OpenQASM args that are controls.
CONTROLLED: dict[str, int] = {
    "cx": 1, "cz": 1, "cy": 1, "ch": 1, "crx": 1, "cry": 1, "crz": 1,
    "cp": 1, "cu1": 1, "cu3": 1, "rzz": 1, "rxx": 1,
    "ccx": 2, "ccz": 2, "cswap": 1,
}

# Aliases accepted on input, canonicalised on parse.
_ALIASES = {
    "p": "u1", "u0": "id", "tof": "ccx", "cnot": "cx", "fredkin": "cswap",
    "not": "x", "cphase": "cp", "c_if": "opaque",
}

SELF_INVERSE = frozenset({"h", "x", "y", "z", "id", "cx", "cz", "cy", "ch",
                          "swap", "ccx", "ccz", "cswap"})
ADJOINT_PAIRS = (
    ("s", "sdg"), ("t", "tdg"), ("sx", "sxdg"), ("sxdg", "sx"),
    ("sdg", "s"), ("tdg", "t"),
)
# Diagonal single-qubit phases: particle-exact products (u1(a)u1(b) = u1(a+b)).
DIAG_ANGLES = {"u1": 1.0, "z": 0.5, "s": 0.25, "sdg": -0.25,
               "t": 0.125, "tdg": -0.125}  # value = theta / 2pi


def _alias(name: str) -> str:
    key = name.lower()
    return _ALIASES.get(key, key)


def _clifford_t_cost(theta: float) -> int:
    """T-cost of a rotation by `theta` radians."""
    r = abs(math.remainder(float(theta), math.pi / 2.0))
    if r < 1e-9:
        return 0
    if abs(r - math.pi / 4.0) < 1e-9:
        return 1
    return 2


# ---------------------------------------------------------------------------
# Circuit
# ---------------------------------------------------------------------------

@dataclass
class CircuitIR:
    num_qubits: int
    num_clbits: int = 0
    name: str = "circuit"
    gates: list[Gate] = field(default_factory=list)
    global_phase: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)

    # ---- stats ----
    def gate_count(self) -> int:
        return len(self.gates)

    def single_qubit_count(self) -> int:
        return sum(1 for g in self.gates if len(g.wires) == 1)

    def two_qubit_count(self) -> int:
        return sum(1 for g in self.gates if len(g.wires) == 2)

    def measure_count(self) -> int:
        return sum(1 for g in self.gates if g.name == "measure")

    def t_count(self) -> int:
        """Clifford+T cost with the standard Toffoli = 7 T convention.

        Rotation gates are priced by distance from a Clifford angle
        (multiple of pi/2): Clifford 0, odd multiple of pi/4 1, otherwise 2
        (generic synthesis). Without this, fusing two T gates into one
        arbitrary u1 would look like a T-count win when it is not.
        """
        n = 0
        for g in self.gates:
            if g.name in ("t", "tdg"):
                n += 1
            elif g.name in ("ccx", "ccz"):
                n += 7
            elif g.name in ("u1", "rz", "rx", "ry"):
                n += _clifford_t_cost(g.params.get("theta", 0.0))
            elif g.name in ("u", "u2", "u3"):
                n += 2   # generic single-qubit synthesis
        return n

    def swap_count(self) -> int:
        return sum(1 for g in self.gates if g.name == "swap")

    def two_qubit_pairs(self) -> list[tuple[int, int]]:
        out = []
        for g in self.gates:
            w = g.wires
            if len(w) == 2 and g.name not in ("barrier", "measure", "reset"):
                out.append((w[0], w[1]))
        return out

    def nonlocal_count(self, edges: Iterable[tuple[int, int]]) -> int:
        """Two-qubit gates not backed by a physical edge (SWAP-equivalent)."""
        allowed = {frozenset(e) for e in edges}
        return sum(1 for a, b in self.two_qubit_pairs() if frozenset((a, b)) not in allowed)

    def routing_estimate(self, edges: Iterable[tuple[int, int]]) -> int:
        """Minimum SWAPs the target coupling graph forces on this circuit.

        Each two-qubit gate needs its partners adjacent; on a coupling graph
        that is `distance - 1` SWAPs. Unreachable pairs contribute nothing here
        (they are counted by `nonlocal_count` instead), which is exactly what
        the Rust core does, so both cores rank identically.
        """
        pairs = list(edges or ())
        n = max(self.num_qubits, 1)
        for a, b in pairs:
            n = max(n, int(a) + 1, int(b) + 1)
        adj: list[list[int]] = [[] for _ in range(n)]
        for a, b in pairs:
            a, b = int(a), int(b)
            if 0 <= a < n and 0 <= b < n and a != b:
                if b not in adj[a]:
                    adj[a].append(b)
                if a not in adj[b]:
                    adj[b].append(a)
        if not any(adj):
            return 0
        total = 0
        for a, b in self.two_qubit_pairs():
            if not (0 <= a < n and 0 <= b < n) or a == b:
                continue
            dist = [-1] * n
            dist[a] = 0
            queue = [a]
            head = 0
            while head < len(queue):
                u = queue[head]
                head += 1
                for v in adj[u]:
                    if dist[v] < 0:
                        dist[v] = dist[u] + 1
                        queue.append(v)
            if dist[b] > 1:
                total += dist[b] - 1
        return total

    def non_measure_gates(self) -> list[Gate]:
        return [g for g in self.gates if g.name != "measure"]

    def measurements_are_trailing(self) -> bool:
        """True if every measure gate appears after all other gates."""
        seen_measure = False
        for g in self.gates:
            if g.name == "measure":
                seen_measure = True
            elif seen_measure:
                return False
        return True

    def depth(self) -> int:
        """Layer depth over the wire timeline (barriers are transparent).

        Measurement and reset occupy a wire, matching how hardware schedules
        them, so depth reflects the real time extent of the program.
        """
        avail = [0] * max(self.num_qubits, 1)
        d = 0
        for g in self.gates:
            if g.name == "barrier":
                continue
            wires = [w for w in g.wires if 0 <= w < len(avail)]
            if not wires:
                continue
            start = max(avail[w] for w in wires)
            for w in wires:
                avail[w] = start + 1
            d = max(d, start + 1)
        return d

    # ---- structure ----
    def copy(self) -> "CircuitIR":
        return copy.deepcopy(self)

    def unitary(self) -> "CircuitIR":
        """Copy without measurement/barrier: what a ZX engine can consume.

        `reset` is deliberately kept: dropping it would silently change the
        map, so the ZX bridge refuses such circuits instead.
        """
        out = self.copy()
        out.gates = [g for g in out.gates if g.name not in ("measure", "barrier")]
        out.num_clbits = 0
        return out

    def measurements(self) -> list[Gate]:
        return [g for g in self.gates if g.name == "measure"]

    def qubits_used(self) -> int:
        top = -1
        for g in self.gates:
            for w in g.wires:
                top = max(top, w)
        return top + 1

    # ---- serialization ----
    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_version": IR_VERSION,
            "name": self.name,
            "num_qubits": self.num_qubits,
            "num_clbits": self.num_clbits,
            "gates": [g.to_dict() for g in self.gates],
            "global_phase": self.global_phase,
            "meta": dict(self.meta),
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "CircuitIR":
        return CircuitIR(
            num_qubits=int(d["num_qubits"]),
            num_clbits=int(d.get("num_clbits", 0)),
            name=d.get("name", "circuit"),
            gates=[Gate.from_dict(g) for g in d.get("gates", [])],
            global_phase=float(d.get("global_phase", 0.0)),
            meta=dict(d.get("meta", {})),
        )

    # ---- OpenQASM 2.0 front end ----
    @staticmethod
    def from_qasm(text: str, name: str = "circuit") -> "CircuitIR":
        return _Parser(text, name).parse()

    # ---- OpenQASM 2.0 export ----
    def to_qasm(self, *, expand: bool = True) -> str:
        """Serialise to OpenQASM 2.0.

        `expand=True` (default) decomposes gates qelib1.inc cannot express, so
        the text loads in Qiskit / QCEC. `expand=False` writes the IR verbatim
        and is only for cores that know the full gate table (the Rust parser),
        which keeps their counts identical to `ir_stats`.
        """
        body: list[str] = []
        dropped_phase = False
        for g in self.gates:
            for h in (_expand_for_qasm(g) if expand else [g]):
                if h is g and h.name in ("sx", "sxdg"):
                    dropped_phase = True
                body.append(_gate_to_qasm_line(h))

        lines = ["OPENQASM 2.0;", 'include "qelib1.inc";',
                 f"qreg q[{max(self.num_qubits, 1)}];"]
        if self.num_clbits:
            lines.append(f"creg c[{self.num_clbits}];")
        phase_note = _export_phase_note(self)
        if phase_note:
            lines.append(phase_note)
        if dropped_phase:
            lines.append("// note: sx/sxdg exported as u2, equal up to a global phase")
        lines.extend(body)
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# QASM export helpers
# ---------------------------------------------------------------------------

# Gates whose OpenQASM 2.0 name differs from the IR name.
_QASM_NAME = {"cp": "cu1"}

_QASM_READY = frozenset({
    "h", "x", "y", "z", "s", "sdg", "t", "tdg", "id",
    "rx", "ry", "rz", "u1", "u2", "u3", "u",
    "cx", "cz", "cy", "ch", "swap", "cu1", "crx", "cry", "crz", "cu3",
    "cp", "ccx", "cswap", "measure", "reset", "barrier",
})


def _export_phase_note(ir: "CircuitIR") -> str | None:
    """Comment recording the global phase an OpenQASM 2 export drops."""
    from . import phase as _phase
    return _phase.export_phase_note(ir)


def _expand_for_qasm(g: Gate) -> list[Gate]:
    """Decompose IR gates that qelib1.inc cannot express, exactly."""
    name = g.name
    if name in _QASM_READY:
        return [g]
    if name == "rzz":
        a, b = g.controls[0], g.qubits[0]
        th = g.params.get("theta", 0.0)
        return [Gate("cx", [b], [a]),
                Gate("rz", [b], params={"theta": th}),
                Gate("cx", [b], [a])]
    if name == "ccz":
        a, c, t = g.controls[0], g.controls[1], g.qubits[0]
        return [Gate("h", [t]), Gate("ccx", [t], [a, c]), Gate("h", [t])]
    if name in ("sx", "sxdg"):
        phi, lam = (-math.pi / 2, math.pi / 2) if name == "sx" else (math.pi / 2, -math.pi / 2)
        return [Gate("u2", [g.qubits[0]], params={"phi": phi, "lam": lam})]
    if name == "rxx":
        a, b = g.controls[0], g.qubits[0]
        th = g.params.get("theta", 0.0)
        return [Gate("h", [b]), Gate("cx", [b], [a]),
                Gate("rz", [b], params={"theta": th}),
                Gate("cx", [b], [a]), Gate("h", [b])]
    raise QasmExportError(
        f"gate '{name}' has no OpenQASM 2.0 encoding; "
        "decompose it before exporting")


def _gate_to_qasm_line(g: Gate) -> str:
    name = g.name
    # OpenQASM argument order: controls precede targets.
    qargs = ", ".join(f"q[{w}]" for w in g.wires)
    out_name = _QASM_NAME.get(name, name)

    if name == "measure":
        q = g.qubits[0]
        c = g.clbits[0] if g.clbits else 0
        return f"measure q[{q}]->c[{c}];"
    if name == "barrier":
        return f"barrier {qargs};" if qargs else "barrier;"
    if name == "reset":
        return f"reset q[{g.qubits[0]}];"

    keys = PARAM_KEYS.get(name, ())
    if keys:
        missing = [k for k in keys if k not in g.params]
        if missing:
            raise QasmExportError(f"gate '{name}' is missing params {missing}")
        args = ",".join(_fmt(g.params[k]) for k in keys)
        return f"{out_name}({args}) {qargs};"
    if g.params:
        args = ",".join(_fmt(v) for v in g.params.values())
        return f"{out_name}({args}) {qargs};"
    return f"{out_name} {qargs};"


def _fmt(x: float) -> str:
    x = float(x)
    if x == 0.0:
        return "0"
    return f"{x:.17g}"


# ---------------------------------------------------------------------------
# OpenQASM 2.0 parser
# ---------------------------------------------------------------------------

_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}
_FUNCS = {"sin": math.sin, "cos": math.cos, "tan": math.tan, "exp": math.exp,
          "sqrt": math.sqrt, "ln": math.log, "log": math.log}


def _eval_expr(text: str, env: dict[str, float] | None = None) -> float:
    """Evaluate an OpenQASM parameter expression (no eval(), whitelisted AST)."""
    env = env or {}
    # OpenQASM 2 uses '^' for exponentiation with higher precedence than
    # '*'; Python's '^' is XOR and binds lower. Rewriting to '**' matches
    # the QASM grammar exactly (`1/2^1*pi` = pi/2, not (1/2) XOR pi).
    expr = text.strip().replace("^", "**")
    try:
        node = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise QasmError(f"bad parameter expression {text!r}: {exc}") from exc

    def walk(n: ast.AST) -> float:
        if isinstance(n, ast.Expression):
            return walk(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return float(n.value)
        if isinstance(n, ast.Name):
            if n.id in env:
                return env[n.id]
            if n.id in _CONSTS:
                return _CONSTS[n.id]
            raise QasmError(f"unknown constant {n.id!r} in {text!r}")
        if isinstance(n, ast.UnaryOp):
            v = walk(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.BinOp):
            a, b = walk(n.left), walk(n.right)
            if isinstance(n.op, ast.Add):
                return a + b
            if isinstance(n.op, ast.Sub):
                return a - b
            if isinstance(n.op, ast.Mult):
                return a * b
            if isinstance(n.op, ast.Div):
                return a / b
            if isinstance(n.op, ast.Pow):
                return a ** b
            raise QasmError(f"unsupported operator in {text!r}")
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS:
            if n.keywords:
                raise QasmError(f"keyword args unsupported in {text!r}")
            return _FUNCS[n.func.id](*[walk(a) for a in n.args])
        raise QasmError(f"unsupported expression: {text!r}")

    return float(walk(node))


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", " ", text)


def _split_statements(text: str) -> list[str]:
    """Split QASM text into statements.

    A statement ends at a depth-0 ';' or at the '}' closing a gate body
    (gate declarations carry no trailing semicolon, so the brace itself is
    the terminator).
    """
    out: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in text:
        if ch == "{":
            depth += 1
            buf.append(ch)
            continue
        if ch == "}":
            depth -= 1
            if depth < 0:
                raise QasmError("unbalanced '}' in input")
            buf.append(ch)
            if depth == 0:
                stmt = "".join(buf).strip()
                if stmt:
                    out.append(stmt)
                buf = []
            continue
        if ch == ";" and depth == 0:
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        raise QasmError(f"unterminated statement: {tail[:80]!r}")
    return out


def _split_commas(text: str) -> list[str]:
    parts, buf, depth = [], [], 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


_QREG_RE = re.compile(r"^qreg\s+([A-Za-z_]\w*)\s*\[\s*(\d+)\s*\]$")
_CREG_RE = re.compile(r"^creg\s+([A-Za-z_]\w*)\s*\[\s*(\d+)\s*\]$")
_DEF_RE = re.compile(
    r"^gate\s+([A-Za-z_]\w*)\s*(?:\(([^)]*)\))?\s+(.+?)\s*\{(.*)\}$", re.S)
_OP_RE = re.compile(r"^([A-Za-z_]\w*)\s*(?:\(([^)]*)\))?\s*(.*)$", re.S)
_INDEXED_RE = re.compile(r"^([A-Za-z_]\w*)\s*\[\s*(\d+)\s*\]$")


class _GateDef:
    __slots__ = ("name", "params", "qargs", "ops")

    def __init__(self, name: str, params: list[str], qargs: list[str], ops: list[tuple]):
        self.name = name
        self.params = params
        self.qargs = qargs
        self.ops = ops  # list of (name, [expr], [arg tokens])


class _Parser:
    def __init__(self, text: str, name: str):
        self.text = text
        self.name = name
        self.qregs: dict[str, tuple[int, int]] = {}
        self.cregs: dict[str, tuple[int, int]] = {}
        self.defs: dict[str, _GateDef] = {}
        self.gates: list[Gate] = []
        self.global_phase = 0.0
        self.meta: dict[str, Any] = {}

    # -- registers --------------------------------------------------------
    def _groups(self, spec: str, table: dict[str, tuple[int, int]],
                kind: str) -> list[list[int]]:
        pairs: list[tuple[list[int], bool]] = []
        for tok in _split_commas(spec):
            m = _INDEXED_RE.match(tok)
            if m:
                reg, idx = m.group(1), int(m.group(2))
                if reg not in table:
                    raise QasmError(f"unknown {kind} register '{reg}'")
                off, size = table[reg]
                if not 0 <= idx < size:
                    raise QasmError(
                        f"index {idx} out of range for {reg}[{size}]")
                pairs.append(([off + idx], True))
            elif tok in table:
                off, size = table[tok]
                pairs.append((list(range(off, off + size)), False))
            else:
                raise QasmError(f"unknown {kind} argument '{tok}'")
        return _broadcast(pairs)

    def _qargs(self, spec: str) -> list[list[int]]:
        return self._groups(spec, self.qregs, "qubit")

    def _cargs(self, spec: str) -> list[list[int]]:
        return self._groups(spec, self.cregs, "classical")

    # -- driver -----------------------------------------------------------
    def parse(self) -> CircuitIR:
        text = _strip_comments(self.text)
        version = re.search(r"\bOPENQASM\s+([^\s;]+)\s*;", text, re.IGNORECASE)
        if version and version.group(1) != "2.0":
            raise QasmError(
                f"OpenQASM {version.group(1)} is not supported; qomni accepts "
                "OpenQASM 2.0 static circuits only (OpenQASM 3 input parameters, "
                "loops, and classical conditionals are not supported)")

        for stmt in _split_statements(text):
            head = stmt.split(None, 1)[0].lower()
            if head in ("openqasm", "include"):
                continue
            if head == "qreg":
                m = _QREG_RE.match(stmt)
                if not m:
                    raise QasmError(f"malformed qreg: {stmt!r}")
                if m.group(1) in self.qregs:
                    raise QasmError(f"duplicate qreg '{m.group(1)}'")
                off = sum(s for _, s in self.qregs.values())
                self.qregs[m.group(1)] = (off, int(m.group(2)))
                continue
            if head == "creg":
                m = _CREG_RE.match(stmt)
                if not m:
                    raise QasmError(f"malformed creg: {stmt!r}")
                if m.group(1) in self.cregs:
                    raise QasmError(f"duplicate creg '{m.group(1)}'")
                off = sum(s for _, s in self.cregs.values())
                self.cregs[m.group(1)] = (off, int(m.group(2)))
                continue
            if head == "gate":
                self._define(stmt)
                continue
            if head == "opaque":
                raise QasmError(f"opaque gate declarations are not supported: {stmt!r}")
            if head == "if":
                raise QasmError("classical conditionals (if) are not supported")
            self._apply(stmt, env=None, qmap=None, depth=0)

        ir = CircuitIR(
            num_qubits=sum(s for _, s in self.qregs.values()),
            num_clbits=sum(s for _, s in self.cregs.values()),
            name=self.name,
            gates=self.gates,
            global_phase=self.global_phase,
        )
        ir.meta["registers"] = {
            "q": {k: {"offset": o, "size": s} for k, (o, s) in self.qregs.items()},
            "c": {k: {"offset": o, "size": s} for k, (o, s) in self.cregs.items()},
        }
        return ir

    def _define(self, stmt: str) -> None:
        m = _DEF_RE.match(stmt)
        if not m:
            raise QasmError(f"malformed gate definition: {stmt[:80]!r}")
        name = _alias(m.group(1))
        params = [p.strip() for p in (m.group(2) or "").split(",") if p.strip()]
        qargs = [q.strip() for q in _split_commas(m.group(3))]
        ops = []
        for body in _split_statements(m.group(4)):
            op = _OP_RE.match(body)
            if not op:
                raise QasmError(f"malformed gate body op: {body!r}")
            ops.append((_alias(op.group(1)),
                        [p.strip() for p in (op.group(2) or "").split(",") if p.strip()],
                        [a.strip() for a in _split_commas(op.group(3))]))
        self.defs[name] = _GateDef(name, params, qargs, ops)

    def _apply(self, stmt: str, *, env: dict[str, float] | None,
               qmap: dict[str, int] | None, depth: int) -> None:
        if depth > 32:
            raise QasmError("gate definition recursion too deep (cycle?)")

        if stmt.startswith("measure"):
            body = stmt[len("measure"):].strip()
            if "->" not in body:
                raise QasmError(f"malformed measure: {stmt!r}")
            left, right = body.split("->", 1)
            qg = self._qargs(left.strip())
            cg = self._cargs(right.strip())
            widths = {len(g) for g in qg} | {len(g) for g in cg}
            if len(qg) != len(cg) or len(widths) != 1:
                raise QasmError(
                    f"measure needs equal quantum/classical widths: {stmt!r}")
            for qs, cs in zip(qg, cg):
                self.gates.append(Gate("measure", [qs[0]], clbits=[cs[0]]))
            return

        if stmt.startswith("reset"):
            for group in self._qargs(stmt[len("reset"):].strip()):
                for q in group:
                    self.gates.append(Gate("reset", [q]))
            return
        if stmt.startswith("barrier"):
            rest = stmt[len("barrier"):].strip()
            wires: list[int] = []
            for group in self._qargs(rest) if rest else []:
                wires.extend(group)
            self.gates.append(Gate("barrier", wires))
            return

        op = _OP_RE.match(stmt)
        if not op:
            raise QasmError(f"unrecognised statement: {stmt[:80]!r}")
        raw_name = op.group(1)
        name = _alias(raw_name)
        args = [_eval_expr(e, env) for e in _split_commas(op.group(2) or "")]

        if qmap is not None:
            tokens = _split_commas(op.group(3))
            groups: list[list[int]] = []
            for tok in tokens:
                if tok in qmap:
                    groups.append([qmap[tok]])
                else:
                    raise QasmError(
                        f"gate body may only use declared qubit arguments, got '{tok}'")
            groups = _broadcast(groups)
        else:
            groups = self._qargs(op.group(3))

        d = self.defs.get(name)
        if d is not None:
            if args and len(args) != len(d.params):
                raise QasmError(
                    f"gate '{name}' expects {len(d.params)} params, got {len(args)}")
            if len(groups) != len(d.qargs):
                raise QasmError(
                    f"gate '{name}' expects {len(d.qargs)} qubits, got {len(groups)}")
            n = max((len(g) for g in groups), default=1)
            penv = dict(zip(d.params, args))
            for i in range(n):
                sub = {formal: groups[j][i] for j, formal in enumerate(d.qargs)}
                for body in d.ops:
                    self._apply_body(body, penv, sub, depth + 1)
            return

        arity = ARITY.get(name)
        if arity is None:
            raise QasmError(f"unknown gate '{raw_name}'")
        if len(groups) != arity:
            raise QasmError(
                f"gate '{name}' expects {arity} qubit args, got {len(groups)}")

        nctl = CONTROLLED.get(name, 0)
        keys = PARAM_KEYS.get(name, ())
        if len(args) != len(keys):
            if args or keys:
                raise QasmError(
                    f"gate '{name}' expects {len(keys)} params, got {len(args)}")
        params = {k: float(v) for k, v in zip(keys, args)}

        n = max(len(g) for g in groups)
        for i in range(n):
            wires = [g[i] for g in groups]
            self.gates.append(Gate(
                name=name,
                controls=wires[:nctl],
                qubits=wires[nctl:],
                params=dict(params),
            ))

    def _apply_body(self, body: tuple, penv: dict[str, float],
                    qmap: dict[str, int], depth: int) -> None:
        name, param_exprs, arg_tokens = body
        args = [_eval_expr(e, penv) for e in param_exprs]
        groups = [[qmap[t]] if t in qmap else None for t in arg_tokens]
        if any(g is None for g in groups):
            bad = next(t for t, g in zip(arg_tokens, groups) if g is None)
            raise QasmError(f"gate body references undeclared qubit '{bad}'")

        d = self.defs.get(name)
        if d is not None:
            n = max(len(g) for g in groups)
            sub_env = dict(zip(d.params, args))
            for i in range(n):
                sub = {formal: groups[j][i] for j, formal in enumerate(d.qargs)}
                for inner in d.ops:
                    self._apply_body(inner, sub_env, sub, depth + 1)
            return

        arity = ARITY.get(name)
        if arity is None:
            raise QasmError(f"unknown gate '{name}' inside gate definition")
        nctl = CONTROLLED.get(name, 0)
        keys = PARAM_KEYS.get(name, ())
        params = {k: float(v) for k, v in zip(keys, args)}
        for i in range(max(len(g) for g in groups)):
            wires = [g[i] for g in groups]
            self.gates.append(Gate(
                name=name,
                controls=wires[:nctl],
                qubits=wires[nctl:],
                params=dict(params),
            ))


def _broadcast(pairs: list[tuple[list[int], bool]]) -> list[list[int]]:
    """Apply QASM argument broadcasting.

    Only scalar (indexed) arguments spread across a register argument;
    two registers must have the same length, otherwise the statement is
    rejected (e.g. `measure q -> c` with mismatched sizes).
    """
    if not pairs:
        return []
    reg_lengths = {len(group) for group, scalar in pairs if not scalar}
    if len(reg_lengths) > 1:
        raise QasmError("register arguments must have equal length")
    n = reg_lengths.pop() if reg_lengths else 1
    return [group * n if scalar else group for group, scalar in pairs]


# ---------------------------------------------------------------------------
# Convenience
# ---------------------------------------------------------------------------

def load_qasm_file(path: str, name: str | None = None) -> CircuitIR:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return CircuitIR.from_qasm(fh.read(), name=name or path)


def ir_stats(ir: CircuitIR,
             edges: Iterable[tuple[int, int]] | None = None) -> dict[str, Any]:
    """Measured circuit properties; coupling metrics only when edges are known."""
    stats: dict[str, Any] = {
        "gates": ir.gate_count(),
        "single_qubit": ir.single_qubit_count(),
        "two_qubit": ir.two_qubit_count(),
        "t_count": ir.t_count(),
        "swaps": ir.swap_count(),
        "measurements": ir.measure_count(),
        "depth": ir.depth(),
        "qubits": ir.num_qubits,
        "clbits": ir.num_clbits,
    }
    if edges is not None:
        stats["nonlocal"] = ir.nonlocal_count(edges)
        stats["routing"] = ir.routing_estimate(edges)
    return stats
