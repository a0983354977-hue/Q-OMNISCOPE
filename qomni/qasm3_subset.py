"""Bounded OpenQASM 3 support for parameterized, dynamically controlled circuits."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from . import symbolic as _symbolic
from .engines import pyzx_engine, qcec_engine
from .ir import (
    ARITY,
    CONTROLLED,
    PARAM_KEYS,
    CircuitIR,
    Gate,
    QasmError,
    _alias,
    _eval_expr,
    _expand_for_qasm,
    _gate_to_qasm_line,
    _split_commas,
    _split_statements,
    _strip_comments,
)

_LOOP_RE = re.compile(
    r"^for\s+(?:int|uint)\s+([A-Za-z_]\w*)\s+in\s+\[\s*(.*?)\s*:\s*(.*?)\s*\]\s*\{(.*)\}$",
    re.DOTALL,
)
_IF_RE = re.compile(r"^if\s*\(.*\)\s*\{.*\}$", re.DOTALL)
_CONST_RE = re.compile(
    r"^const\s+(int|uint|float|angle)\s+([A-Za-z_]\w*)\s*=\s*(.+)$",
    re.DOTALL,
)
_INPUT_RE = re.compile(r"^input\s+(float|angle)\s+([A-Za-z_]\w*)$")
_REGISTER_RE = re.compile(
    r"^(qubit|bit)\s*\[\s*(.+?)\s*\]\s+([A-Za-z_]\w*)$",
)
_MEASURE_RE = re.compile(
    r"^([A-Za-z_]\w*)\s*\[\s*(.+?)\s*\]\s*=\s*measure\s+"
    r"([A-Za-z_]\w*)\s*\[\s*(.+?)\s*\]$",
)
_OP_RE = re.compile(r"^([A-Za-z_]\w*)\s*(?:\((.*)\))?\s*(.*)$", re.DOTALL)
_INDEX_RE = re.compile(r"^([A-Za-z_]\w*)\s*\[\s*(.*?)\s*\]$")
_IDENT_RE = re.compile(r"\b[A-Za-z_]\w*\b")
_MAX_UNROLLED_GATES = 100_000


def is_openqasm3(text: str) -> bool:
    return bool(re.search(r"\bOPENQASM\s+3(?:\.0)?\s*;", text, re.IGNORECASE))


def _replace_names(text: str, values: dict[str, float | int]) -> str:
    return _IDENT_RE.sub(
        lambda match: str(values[match.group(0)])
        if match.group(0) in values else match.group(0),
        text,
    )


def _number(text: str, values: dict[str, float | int]) -> float:
    return _eval_expr(_replace_names(text, values), values)


def _integer(text: str, values: dict[str, float | int]) -> int:
    value = _number(text, values)
    if not value.is_integer():
        raise QasmError(f"expected an integer expression, got {text!r}")
    return int(value)


def _qubit_index(token: str, values: dict[str, float | int],
                 registers: dict[str, tuple[int, int]]) -> int:
    match = _INDEX_RE.fullmatch(token.strip())
    if not match or match.group(1) not in registers:
        raise QasmError(f"unsupported qubit operand: {token!r}")
    index = _integer(match.group(2), values)
    offset, size = registers[match.group(1)]
    if not 0 <= index < size:
        raise QasmError(f"qubit index {index} out of range for {match.group(1)}[{size}]")
    return offset + index


def _gate_operation(stmt: str, values: dict[str, float | int],
                    symbols: set[str], qregs: dict[str, tuple[int, int]]) -> dict[str, Any]:
    match = _OP_RE.fullmatch(stmt)
    if not match:
        raise QasmError(f"unsupported OpenQASM 3 statement: {stmt!r}")
    source_name, raw_params, raw_args = match.groups()
    name = _alias(source_name)
    if name not in ARITY:
        raise QasmError(f"unsupported OpenQASM 3 gate: {source_name}")
    if name == "measure":
        raise QasmError("use OpenQASM 3 assignment syntax for measurements")
    if name == "reset":
        raise QasmError("OpenQASM 3 reset statements are not supported")

    args = _split_commas(raw_args)
    if len(args) != ARITY[name]:
        raise QasmError(f"gate {source_name} expects {ARITY[name]} qubit operands")
    qubits = [_qubit_index(arg, values, qregs) for arg in args]

    expressions = _split_commas(raw_params or "")
    keys = PARAM_KEYS.get(name, ())
    if len(expressions) != len(keys):
        if expressions or keys:
            raise QasmError(f"gate {source_name} expects parameters {keys}")

    # Build an expression tree per parameter. Symbols stay symbolic; a numeric
    # value is only produced when every symbol is bound. The old behaviour --
    # collapsing the whole statement to raw text -- threw away the gate's
    # wires, so nothing downstream could analyse it.
    try:
        exprs = {key: _symbolic.parse(expr, env=values)
                 for key, expr in zip(keys, expressions)}
        bound = {key: expr.evaluate(values) for key, expr in exprs.items()}
        concrete = True
    except _symbolic.UnboundSymbol:
        exprs = {key: _symbolic.parse(expr, env=values)
                 for key, expr in zip(keys, expressions)}
        bound, concrete = {}, False
    except _symbolic.SymbolicError as exc:
        raise QasmError(f"unsupported parameter in {source_name}: {exc}") from exc

    controls_count = CONTROLLED.get(name, 0)
    operation: dict[str, Any] = {
        "kind": "gate",
        "gate": Gate(name, qubits[controls_count:], qubits[:controls_count],
                     params=bound),
    }
    if not concrete:
        # The gate stays a real gate. Its symbolic parameters travel alongside
        # so a consumer that cannot handle them fails loudly instead of
        # treating the absent numbers as zero.
        operation["symbolic"] = True
        operation["symbolic_params"] = {
            key: expr.render() for key, expr in exprs.items()}
        operation["free_symbols"] = sorted(
            frozenset().union(*(e.free_symbols for e in exprs.values()))
            if exprs else frozenset())
        operation["source_gate"] = source_name
    return operation


def _expand_statements(statements: list[str], values: dict[str, float | int],
                       symbols: set[str], qregs: dict[str, tuple[int, int]],
                       cregs: dict[str, int],
                       count: list[int]) -> list[dict[str, Any]]:
    operations: list[dict[str, Any]] = []
    for stmt in statements:
        loop = _LOOP_RE.fullmatch(stmt)
        if loop:
            variable, start_expr, end_expr, body = loop.groups()
            start = _integer(start_expr, values)
            end = _integer(end_expr, values)
            if end < start:
                continue
            if end - start + 1 > _MAX_UNROLLED_GATES:
                raise QasmError("for-loop range exceeds the supported unroll limit")
            for value in range(start, end + 1):
                inner_values = {**values, variable: value}
                operations.extend(_expand_statements(
                    _split_statements(body), inner_values, symbols,
                    qregs, cregs, count))
            continue

        if _IF_RE.fullmatch(stmt):
            operations.append({
                "kind": "raw",
                "text": stmt,
                "dynamic": True,
                "gate_count": len(re.findall(
                    r"(?m)^\s*[A-Za-z_]\w*\s*(?:\([^)]*\))?\s+"
                    r"[A-Za-z_]\w*\s*\[", stmt)),
            })
            continue

        measurement = _MEASURE_RE.fullmatch(stmt)
        if measurement:
            c_reg, c_index, q_reg, q_index = measurement.groups()
            if c_reg not in cregs:
                raise QasmError(f"unknown classical register '{c_reg}'")
            q = _qubit_index(f"{q_reg}[{q_index}]", values, qregs)
            output_index = _integer(c_index, values)
            if not 0 <= output_index < cregs[c_reg]:
                raise QasmError(f"classical index {output_index} out of range for "
                                f"{c_reg}[{cregs[c_reg]}]")
            operations.append({
                "kind": "raw",
                "text": f"{c_reg}[{output_index}] = measure q[{q}];",
                "dynamic": True,
            })
            continue

        operation = _gate_operation(stmt, values, symbols, qregs)
        operations.append(operation)
        count[0] += 1
        if count[0] > _MAX_UNROLLED_GATES:
            raise QasmError("expanded circuit exceeds the supported gate limit")
    return operations


def _parse_program(text: str) -> tuple[list[str], list[dict[str, Any]], int]:
    declarations: list[str] = ['OPENQASM 3.0;', 'include "stdgates.inc";']
    values: dict[str, float | int] = {}
    symbols: set[str] = set()
    qregs: dict[str, tuple[int, int]] = {}
    cregs: dict[str, int] = {}
    n_qubits = 0
    body: list[str] = []
    for stmt in _split_statements(_strip_comments(text)):
        if re.match(r"^OPENQASM\b", stmt, re.IGNORECASE) or re.match(
                r"^include\b", stmt, re.IGNORECASE):
            continue
        const = _CONST_RE.fullmatch(stmt)
        if const:
            type_name, name, expr = const.groups()
            value = _number(expr, values)
            values[name] = value
            declarations.append(f"const {type_name} {name} = {expr};")
            continue
        input_match = _INPUT_RE.fullmatch(stmt)
        if input_match:
            type_name, name = input_match.groups()
            symbols.add(name)
            declarations.append(f"input {type_name} {name};")
            continue
        register = _REGISTER_RE.fullmatch(stmt)
        if register:
            kind, size_expr, name = register.groups()
            size = _integer(size_expr, values)
            if size < 1:
                raise QasmError(f"{kind} register size must be positive")
            if kind == "qubit":
                if qregs:
                    raise QasmError("only one qubit register is supported")
                if name != "q":
                    raise QasmError("the supported OpenQASM 3 subset requires qubit register 'q'")
                qregs[name] = (n_qubits, size)
                n_qubits += size
            else:
                if name in cregs:
                    raise QasmError(f"duplicate classical register '{name}'")
                cregs[name] = size
            declarations.append(f"{kind}[{size}] {name};")
            continue
        body.append(stmt)
    if not qregs:
        raise QasmError("OpenQASM 3 input must declare a qubit register")
    operations = _expand_statements(
        body, values, symbols, qregs, cregs, [0])
    return declarations, operations, n_qubits


def _optimize_static_islands(operations: list[dict[str, Any]], n_qubits: int,
                             timeout_s: float | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    result: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    segment: list[Gate] = []

    def flush() -> None:
        if not segment:
            return
        original = CircuitIR(num_qubits=n_qubits, gates=list(segment))
        replacement = original
        status = "skipped"
        detail = "segment too small or optimizer/verifier unavailable"
        if len(segment) > 1 and qcec_engine.available():
            try:
                candidate = pyzx_engine.reduce_unitary(original)
                if candidate.gate_count() < original.gate_count():
                    verdict = qcec_engine.verify_equivalent(
                        original, candidate, timeout_s=timeout_s)
                    if verdict["status"] == "verified":
                        replacement = candidate
                        status = "verified"
                        detail = f"{len(segment)} -> {candidate.gate_count()} gates"
                    else:
                        status = "unchanged"
                        detail = f"candidate retained unchanged: {verdict['status']}"
                else:
                    status = "unchanged"
                    detail = "no gate-count reduction"
            except Exception as exc:
                status = "unchanged"
                detail = f"candidate retained unchanged: {type(exc).__name__}: {exc}"
        result.extend({"kind": "gate", "gate": gate} for gate in replacement.gates)
        records.append({"status": status, "detail": detail})
        segment.clear()

    for operation in operations:
        # A symbolic gate stays a gate in the output, but it is a proof
        # boundary: its parameter is not a number, so it must never enter a
        # ZX reduction (which would silently read it as 0.0). Flushing the
        # segment here keeps the symbolic region out of the static proof.
        if operation["kind"] == "gate" and not operation.get("symbolic"):
            segment.append(operation["gate"])
        else:
            flush()
            result.append(operation)
    flush()
    return result, records


def _serialize(declarations: list[str], operations: list[dict[str, Any]]) -> str:
    lines = declarations[:]
    for operation in operations:
        if operation["kind"] == "gate" and operation.get("symbolic"):
            # Re-emit the symbolic parameters verbatim: the gate carries no
            # numeric params, so the standard exporter would write defaults.
            gate = operation["gate"]
            name = operation.get("source_gate", gate.name)
            params = _symbolic.render_params(operation["symbolic_params"])
            args = ", ".join(f"q[{q}]" for q in gate.wires)
            lines.append(f"{name}({params}) {args};")
        elif operation["kind"] == "gate":
            for gate in _expand_for_qasm(operation["gate"]):
                lines.append(_gate_to_qasm_line(gate))
        else:
            lines.append(operation["text"])
    return "\n".join(lines) + "\n"


def run_pipeline(input_path: str, *, out_dir: str | None = None,
                 objective: str = "balanced",
                 verify_timeout: float | None = None, **_: Any) -> dict[str, Any]:
    started = time.perf_counter()
    stages: list[dict[str, Any]] = []
    artifacts: dict[str, str] = {}
    try:
        text = Path(input_path).read_text(encoding="utf-8-sig")
        declarations, operations, n_qubits = _parse_program(text)
    except (OSError, UnicodeError, QasmError) as exc:
        return {
            "tool": "qomni",
            "version": "0.6.0",
            "status": "load_failed",
            "input": input_path,
            "objective": objective,
            "stages": [{
                "stage": "load",
                "status": "error",
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "error": f"{type(exc).__name__}: {exc}",
            }],
            "artifacts": artifacts,
        }

    stages.append({
        "stage": "load",
        "status": "ok",
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "detail": f"OpenQASM 3 supported subset; {n_qubits} qubits",
    })
    original_gate_count = sum(
        1 for operation in operations
        if operation["kind"] == "gate" or operation.get("symbolic"))
    original_gate_count += sum(operation.get("gate_count", 0) for operation in operations)
    dynamic_count = sum(1 for operation in operations if operation.get("dynamic"))
    t0 = time.perf_counter()
    optimized, segments = _optimize_static_islands(
        operations, n_qubits, verify_timeout)
    stages.append({
        "stage": "explore",
        "status": "ok",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        "detail": f"optimized {len(segments)} numeric unitary island(s); "
                  "PyZX rewrites retained only after QCEC proof; "
                  "dynamic operations preserved",
        "segments": segments,
    })
    output = _serialize(declarations, optimized)
    if out_dir:
        directory = Path(out_dir)
        directory.mkdir(parents=True, exist_ok=True)
        output_path = directory / "optimized.qasm"
        output_path.write_text(output, encoding="utf-8")
        artifacts["output_qasm"] = str(output_path)
        report_path = directory / "report.json"
        artifacts["report"] = str(report_path)
    else:
        output_path = None

    changed_gate_count = sum(
        1 for operation in optimized
        if operation["kind"] == "gate")
    changed_gate_count += sum(operation.get("gate_count", 0) for operation in optimized)
    partial_reason = (
        "OpenQASM 3 symbolic parameters and dynamic measurement/control flow "
        "are preserved, but are not included in the unitary-island equivalence proof"
    )
    report: dict[str, Any] = {
        "tool": "qomni",
        "version": "0.6.0",
        "status": "partial",
        "input": input_path,
        "objective": objective,
        "stages": stages + [{
            "stage": "verify",
            "status": "partial",
            "elapsed_ms": 0.0,
            "detail": partial_reason,
        }],
        "verification": {
            "status": "partial",
            "method": "mqt-qcec",
            "detail": partial_reason,
            "dynamic_operations_preserved": dynamic_count,
        },
        "metrics": {
            "gates_before": original_gate_count,
            "gates_after": changed_gate_count,
            "gate_reduction_pct": round(
                (1 - changed_gate_count / original_gate_count) * 100, 2)
                if original_gate_count else 0.0,
            # QASM 3 circuits may be symbolic or dynamic, so these are not
            # always measurable. They are present and explicit rather than
            # missing, so the report shape stays stable across both pipelines.
            "t_count_before": None,
            "t_count_after": None,
            "depth_before": None,
            "depth_after": None,
            "two_qubit_before": None,
            "two_qubit_after": None,
            "unavailable": ["t_count", "depth", "two_qubit"],
            "unavailable_reason": (
                "symbolic parameters and dynamic control flow are not "
                "measured by this pipeline"),
        },
        # QASM 3 keeps its own status vocabulary; the Phase 1 tri-state is
        # present so consumers do not have to branch on which pipeline ran.
        "optimization_status": "completed",
        "verification_status": "unverified",
        "candidate_acceptance": "accepted",
        "artifacts": artifacts,
    }
    if output_path:
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
