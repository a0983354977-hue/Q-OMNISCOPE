"""Symbolic parameter expressions for the Unified IR.

The numeric IR stores `Gate.params` as `dict[str, float]`. That is enough for
a concrete circuit and wrong for an OpenQASM 3 circuit that declares

    input float phi;
    rz(phi) q[0];

because `phi` is not a number. The old code handled this by giving up on
structure entirely and keeping the whole statement as raw text, which meant no
downstream analysis could see the gate at all.

This module provides the missing layer:

    Expr            a small, immutable expression tree
      Const         a literal number
      Symbol        a declared parameter (e.g. phi)
      Neg           unary minus
      Binary        +  -  *  /  ^
      Call          sin cos tan exp ln sqrt (and pi-bound helpers)

Properties that matter:

  * `Expr.evaluate(env)` is the *only* way to get a float. A caller that
    cannot supply values for every symbol gets `UnboundSymbol`, not a silently
    substituted 0.0. This is the rule that keeps a symbolic circuit from being
    turned into a plausible-looking numeric one.
  * `Expr.free_symbols` lists what must be bound.
  * `Expr.render()` reproduces OpenQASM-compatible text, so an expression can
    round-trip through the parser and come back identical.
  * Equality is structural (`==`), not numeric: `phi + 1` and `1 + phi` are
    different trees. Canonical ordering is a separate, explicit step
    (`canonicalise`) so that it can never happen by accident.
  * No symbol is ever assumed real-valued-but-unknown in a way that changes a
    result: evaluation requires the binding, full stop.

The tree deliberately does not evaluate trigonometric identities or fold
`sin^2 + cos^2`. That is a symbolic algebra engine's job (a later phase); this
module only guarantees faithful representation and honest evaluation.
"""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping


class SymbolicError(ValueError):
    """Base class for symbolic-parameter failures."""


class UnboundSymbol(SymbolicError):
    """An expression was evaluated without a value for one of its symbols."""

    def __init__(self, name: str, missing: Iterable[str] = ()):
        self.name = name
        self.missing = sorted(set(missing) or {name})
        super().__init__(
            f"symbol '{name}' has no value; unbound: {', '.join(self.missing)}")


class ParseError(SymbolicError):
    """An expression string could not be parsed."""


# ---------------------------------------------------------------------------
# Expression nodes
# ---------------------------------------------------------------------------

class Expr:
    """Immutable expression tree node."""

    __slots__ = ()

    # ---- evaluation ----
    def evaluate(self, env: Mapping[str, float] | None = None) -> float:
        raise NotImplementedError

    @property
    def free_symbols(self) -> frozenset[str]:
        raise NotImplementedError

    # ---- rendering ----
    def render(self) -> str:
        raise NotImplementedError

    # ---- helpers ----
    @property
    def is_constant(self) -> bool:
        return not self.free_symbols

    def const_value(self) -> float | None:
        """Value if constant, else None (never a guess)."""
        if not self.is_constant:
            return None
        return self.evaluate({})

    def canonicalise(self) -> "Expr":
        """Sort commutative operands so structurally equal sums agree."""
        return self

    def __add__(self, other: Any) -> "Expr":
        return Binary("+", self, _coerce(other))

    def __radd__(self, other: Any) -> "Expr":
        return Binary("+", _coerce(other), self)

    def __sub__(self, other: Any) -> "Expr":
        return Binary("-", self, _coerce(other))

    def __rsub__(self, other: Any) -> "Expr":
        return Binary("-", _coerce(other), self)

    def __mul__(self, other: Any) -> "Expr":
        return Binary("*", self, _coerce(other))

    def __rmul__(self, other: Any) -> "Expr":
        return Binary("*", _coerce(other), self)

    def __truediv__(self, other: Any) -> "Expr":
        return Binary("/", self, _coerce(other))

    def __rtruediv__(self, other: Any) -> "Expr":
        return Binary("/", _coerce(other), self)

    def __neg__(self) -> "Expr":
        return Neg(self)

    def __pow__(self, other: Any) -> "Expr":
        return Binary("^", self, _coerce(other))

    def __eq__(self, other: object) -> bool:
        return (type(self) is type(other)
                and self.render() == other.render())  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash((type(self).__name__, self.render()))

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.render()})"


@dataclass(frozen=True)
class Const(Expr):
    value: float

    def evaluate(self, env: Mapping[str, float] | None = None) -> float:
        return float(self.value)

    @property
    def free_symbols(self) -> frozenset[str]:
        return frozenset()

    def render(self) -> str:
        v = float(self.value)
        if v.is_integer() and abs(v) < 1e16:
            return str(int(v))
        return repr(v)


@dataclass(frozen=True)
class Symbol(Expr):
    name: str

    def evaluate(self, env: Mapping[str, float] | None = None) -> float:
        env = env or {}
        if self.name in env:
            return float(env[self.name])
        if self.name in _CONSTANTS:
            return float(_CONSTANTS[self.name])
        raise UnboundSymbol(self.name, self.free_symbols)

    @property
    def free_symbols(self) -> frozenset[str]:
        # A mathematical constant is not a free parameter of the circuit.
        if self.name in _CONSTANTS:
            return frozenset()
        return frozenset({self.name})

    def render(self) -> str:
        return self.name


@dataclass(frozen=True)
class Neg(Expr):
    operand: Expr

    def evaluate(self, env: Mapping[str, float] | None = None) -> float:
        return -self.operand.evaluate(env)

    @property
    def free_symbols(self) -> frozenset[str]:
        return self.operand.free_symbols

    def render(self) -> str:
        return f"-{self.operand.render()}"

    def canonicalise(self) -> Expr:
        inner = self.operand.canonicalise()
        if isinstance(inner, Const):
            return Const(-inner.value)
        return Neg(inner)


_PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2, "^": 3}


@dataclass(frozen=True)
class Binary(Expr):
    op: str
    left: Expr
    right: Expr

    def evaluate(self, env: Mapping[str, float] | None = None) -> float:
        a = self.left.evaluate(env)
        b = self.right.evaluate(env)
        if self.op == "+":
            return a + b
        if self.op == "-":
            return a - b
        if self.op == "*":
            return a * b
        if self.op == "/":
            if b == 0.0:
                raise SymbolicError("division by zero in parameter expression")
            return a / b
        if self.op == "^":
            return a ** b
        raise SymbolicError(f"unknown operator '{self.op}'")

    @property
    def free_symbols(self) -> frozenset[str]:
        return self.left.free_symbols | self.right.free_symbols

    def render(self) -> str:
        def side(node: Expr, is_right: bool) -> str:
            text = node.render()
            if isinstance(node, Binary):
                inner = _PRECEDENCE[node.op]
                outer = _PRECEDENCE[self.op]
                needs = inner < outer or (is_right and inner == outer
                                          and self.op in ("-", "/", "^"))
                if needs:
                    return f"({text})"
            if isinstance(node, Neg) and _PRECEDENCE[self.op] > 1:
                return f"({text})"
            return text

        return f"{side(self.left, False)} {self.op} {side(self.right, True)}"

    def canonicalise(self) -> Expr:
        left, right = self.left.canonicalise(), self.right.canonicalise()
        if self.op in ("+", "*"):
            a, b = sorted((left, right), key=lambda n: n.render())
            left, right = a, b
        return Binary(self.op, left, right)


@dataclass(frozen=True)
class Call(Expr):
    name: str
    args: tuple[Expr, ...]

    def evaluate(self, env: Mapping[str, float] | None = None) -> float:
        fn = _FUNCTIONS.get(self.name)
        if fn is None:
            raise SymbolicError(f"unknown function '{self.name}'")
        values = [a.evaluate(env) for a in self.args]
        return fn(*values)

    @property
    def free_symbols(self) -> frozenset[str]:
        out: frozenset[str] = frozenset()
        for a in self.args:
            out |= a.free_symbols
        return out

    def render(self) -> str:
        return f"{self.name}({', '.join(a.render() for a in self.args)})"

    def canonicalise(self) -> Expr:
        return Call(self.name, tuple(a.canonicalise() for a in self.args))


_FUNCTIONS = {
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "exp": math.exp, "ln": math.log, "sqrt": math.sqrt,
    "abs": abs, "asin": math.asin, "acos": math.acos, "atan": math.atan,
}

_CONSTANTS = {"pi": math.pi, "e": math.e, "tau": 2 * math.pi}


def _coerce(value: Any) -> Expr:
    if isinstance(value, Expr):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SymbolicError(f"cannot use {value!r} as a parameter")
    return Const(float(value))


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def parse(text: str, *,
          env: Mapping[str, float] | None = None,
          allow: Iterable[str] | None = None) -> Expr:
    """Parse an OpenQASM parameter expression into a tree.

    `env` supplies numeric values that may be substituted immediately.
    `allow` restricts which symbol names are legal (e.g. declared inputs and
    loop variables); anything else is an error rather than an accidental symbol.
    """
    source = str(text).strip().replace("^", "**")
    if not source:
        raise ParseError("empty parameter expression")
    try:
        node = ast.parse(source, mode="eval")
    except SyntaxError as exc:
        raise ParseError(f"bad parameter expression {text!r}: {exc}") from exc

    allowed = set(allow) if allow is not None else None
    return _walk(node.body, text, env or {}, allowed)


def _walk(node: ast.AST, text: str, env: Mapping[str, float],
          allow: set[str] | None) -> Expr:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ParseError(f"unsupported literal {node.value!r} in {text!r}")
        return Const(float(node.value))

    if isinstance(node, ast.Name):
        name = node.id
        if name in env:
            return Const(float(env[name]))
        if allow is not None and name not in allow and name not in _CONSTANTS:
            raise ParseError(f"undeclared symbol {name!r} in {text!r}")
        # `pi`/`e`/`tau` stay symbolic so the rendered form matches the
        # source. Constant folding is an explicit step (`canonicalise` or
        # `evaluate`), never a silent side effect of parsing.
        return Symbol(name)

    if isinstance(node, ast.UnaryOp):
        operand = _walk(node.operand, text, env, allow)
        if isinstance(node.op, ast.USub):
            return Neg(operand)
        if isinstance(node.op, ast.UAdd):
            return operand
        raise ParseError(f"unsupported unary operator in {text!r}")

    if isinstance(node, ast.BinOp):
        left = _walk(node.left, text, env, allow)
        right = _walk(node.right, text, env, allow)
        op = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*",
              ast.Div: "/", ast.Pow: "^"}.get(type(node.op))
        if op is None:
            raise ParseError(f"unsupported operator in {text!r}")
        return Binary(op, left, right)

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTIONS:
            name = getattr(node.func, "id", "?")
            raise ParseError(f"unknown function {name!r} in {text!r}")
        if node.keywords:
            raise ParseError(f"keyword arguments are not allowed in {text!r}")
        args = tuple(_walk(a, text, env, allow) for a in node.args)
        return Call(node.func.id, args)

    raise ParseError(f"unsupported construct in {text!r}")


# ---------------------------------------------------------------------------
# Parameter bindings for a gate
# ---------------------------------------------------------------------------

def to_expr(value: Any, *, allow: Iterable[str] | None = None) -> Expr:
    """Accept a float, an Expr or a string; always return an Expr."""
    if isinstance(value, Expr):
        return value
    if isinstance(value, str):
        return parse(value, allow=allow)
    return _coerce(value)


def bind(params: Mapping[str, Any],
         env: Mapping[str, float] | None = None) -> dict[str, float]:
    """Evaluate every parameter, or raise on the first unbound symbol.

    This is the gate-level guard: a pipeline that needs numbers gets either
    all of them or a clear `UnboundSymbol`, never a partial circuit.
    """
    env = env or {}
    out: dict[str, float] = {}
    for key, value in params.items():
        expr = to_expr(value)
        out[str(key)] = expr.evaluate(env)
    return out


def free_symbols(params: Mapping[str, Any]) -> frozenset[str]:
    out: frozenset[str] = frozenset()
    for value in params.values():
        out |= to_expr(value).free_symbols
    return out


def is_concrete(params: Mapping[str, Any]) -> bool:
    """True when every parameter is a number (possibly a folded constant)."""
    return not free_symbols(params)


def render_params(params: Mapping[str, Any]) -> str:
    """OpenQASM-compatible parameter text."""
    return ", ".join(to_expr(v).render() for v in params.values())


def describe(params: Mapping[str, Any]) -> dict[str, Any]:
    """Report for a gate's parameters without forcing evaluation."""
    exprs = {str(k): to_expr(v) for k, v in params.items()}
    symbols = frozenset().union(*(e.free_symbols for e in exprs.values())) \
        if exprs else frozenset()
    values: dict[str, float] = {}
    errors: dict[str, str] = {}
    for key, expr in exprs.items():
        if not expr.free_symbols:
            values[key] = expr.evaluate({})
        else:
            errors[key] = f"unbound: {', '.join(sorted(expr.free_symbols))}"
    return {
        "expressions": {k: e.render() for k, e in exprs.items()},
        "free_symbols": sorted(symbols),
        "concrete": not symbols,
        "values": values,
        "unevaluated": errors,
    }
