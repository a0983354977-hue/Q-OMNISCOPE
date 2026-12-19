"""Phase 3C -- symbolic parameters and expression trees.

The rule under test everywhere: a symbolic circuit must stay symbolic. Nothing
may substitute 0.0 for an unbound parameter, and no gate may be demoted to raw
text (which would hide its wires from every later analysis).
"""

from __future__ import annotations

import math
import unittest

from qomni import symbolic as S
from qomni.ir import Gate
from qomni.qasm3_subset import _optimize_static_islands, _parse_program, _serialize

SYMBOLIC_SOURCE = """OPENQASM 3.0;
qubit[2] q;
bit[2] result;
input float phi;
h q[0];
h q[0];
rz(phi) q[0];
rz(phi * 2 + pi / 3) q[1];
result[0] = measure q[0];
if (result[0] == 1) {
    x q[1];
}
"""


class Tree(unittest.TestCase):
    def test_constant(self):
        e = S.parse("0.5")
        self.assertIsInstance(e, S.Const)
        self.assertEqual(e.evaluate({}), 0.5)
        self.assertEqual(e.free_symbols, frozenset())
        self.assertTrue(e.is_constant)

    def test_symbol_is_not_a_number(self):
        e = S.parse("phi")
        self.assertIsInstance(e, S.Symbol)
        self.assertEqual(e.free_symbols, frozenset({"phi"}))
        self.assertIsNone(e.const_value())

    def test_unbound_symbol_raises(self):
        with self.assertRaises(S.UnboundSymbol) as ctx:
            S.parse("phi").evaluate({})
        self.assertIn("phi", str(ctx.exception))
        self.assertEqual(ctx.exception.missing, ["phi"])

    def test_bound_symbol_evaluates(self):
        self.assertAlmostEqual(S.parse("phi").evaluate({"phi": 0.25}), 0.25)

    def test_arithmetic(self):
        self.assertAlmostEqual(S.parse("phi * 2 + 1").evaluate({"phi": 0.5}), 2.0)
        self.assertAlmostEqual(S.parse("(a - b) / 2").evaluate({"a": 3, "b": 1}), 1.0)
        self.assertAlmostEqual(S.parse("2^3").evaluate({}), 8.0)

    def test_qasm_precedence_for_caret(self):
        # OpenQASM: ^ binds tighter than *, so 1/2^1*pi == pi/2.
        self.assertAlmostEqual(S.parse("1/2^1*pi").evaluate({}), math.pi / 2)

    def test_functions(self):
        self.assertAlmostEqual(S.parse("sin(pi/2)").evaluate({}), 1.0)
        self.assertAlmostEqual(S.parse("sqrt(x)").evaluate({"x": 9}), 3.0)

    def test_unknown_function_rejected(self):
        with self.assertRaises(S.ParseError):
            S.parse("evil(1)")

    def test_division_by_zero_raises(self):
        with self.assertRaises(S.SymbolicError):
            S.parse("1/x").evaluate({"x": 0.0})

    def test_constants_are_not_free_symbols(self):
        e = S.parse("pi/2")
        self.assertEqual(e.free_symbols, frozenset())
        self.assertAlmostEqual(e.evaluate({}), math.pi / 2)

    def test_constant_stays_symbolic_in_render(self):
        # Parsing must not fold pi into 3.14159...; rendering must round-trip.
        self.assertEqual(S.parse("phi + 2*pi/3").render(), "phi + 2 * pi / 3")

    def test_render_roundtrips(self):
        for text in ("phi", "phi * 2 + pi / 3", "(a + b) * c", "-x", "sin(t)/2"):
            with self.subTest(text=text):
                first = S.parse(text)
                again = S.parse(first.render())
                self.assertEqual(first.render(), again.render())

    def test_structural_equality(self):
        self.assertEqual(S.parse("a + 1"), S.parse("a + 1"))
        self.assertNotEqual(S.parse("a + 1"), S.parse("1 + a"))

    def test_canonicalise_sorts_commutative_operands(self):
        self.assertEqual(S.parse("1 + a").canonicalise(),
                         S.parse("a + 1").canonicalise())

    def test_undeclared_symbol_rejected_when_restricted(self):
        with self.assertRaises(S.ParseError):
            S.parse("bogus", allow=["phi"])
        self.assertIsInstance(S.parse("phi", allow=["phi"]), S.Symbol)

    def test_multiple_unbound_symbols_are_all_reported(self):
        with self.assertRaises(S.UnboundSymbol) as ctx:
            S.parse("a + b").evaluate({"a": 1})
        self.assertEqual(ctx.exception.missing, ["b"])


class Params(unittest.TestCase):
    def test_free_symbols_across_params(self):
        params = {"theta": S.parse("a"), "phi": S.parse("b")}
        self.assertEqual(S.free_symbols(params), frozenset({"a", "b"}))

    def test_is_concrete(self):
        self.assertTrue(S.is_concrete({"theta": 0.5}))
        self.assertFalse(S.is_concrete({"theta": "phi"}))

    def test_bind_refuses_partial_binding(self):
        with self.assertRaises(S.UnboundSymbol):
            S.bind({"theta": "phi", "phi": 1.0})

    def test_bind_succeeds_when_complete(self):
        self.assertEqual(S.bind({"theta": "a + b"}, {"a": 1, "b": 2}),
                         {"theta": 3.0})

    def test_describe_reports_without_forcing(self):
        data = S.describe({"theta": "phi * 2"})
        self.assertFalse(data["concrete"])
        self.assertEqual(data["free_symbols"], ["phi"])
        self.assertIn("theta", data["unevaluated"])
        self.assertEqual(data["values"], {})

    def test_describe_concrete(self):
        data = S.describe({"theta": 0.5})
        self.assertTrue(data["concrete"])
        self.assertEqual(data["values"], {"theta": 0.5})


class ParserKeepsGates(unittest.TestCase):
    """A symbolic gate must remain a gate, not become raw text."""

    def setUp(self):
        self.declarations, self.operations, self.n = _parse_program(SYMBOLIC_SOURCE)

    def test_symbolic_gate_is_a_gate(self):
        gates = [op for op in self.operations if op["kind"] == "gate"]
        self.assertTrue(gates)

    def test_symbolic_gate_keeps_its_wires(self):
        sym = [op for op in self.operations
               if op["kind"] == "gate" and op.get("symbolic")]
        self.assertEqual(len(sym), 2)
        wires = sorted(op["gate"].wires[0] for op in sym)
        self.assertEqual(wires, [0, 1])

    def test_symbolic_gate_has_no_fake_numbers(self):
        for op in self.operations:
            if op["kind"] == "gate" and op.get("symbolic"):
                self.assertEqual(op["gate"].params, {})

    def test_symbolic_params_are_recorded(self):
        rendered = " ".join(
            v for op in self.operations if op.get("symbolic")
            for v in op["symbolic_params"].values())
        self.assertIn("phi", rendered)
        self.assertIn("pi", rendered)

    def test_free_symbols_are_reported(self):
        sym = [op for op in self.operations if op.get("symbolic")][0]
        self.assertEqual(sym["free_symbols"], ["phi"])

    def test_raw_ops_are_only_measure_and_if(self):
        raw = [op for op in self.operations if op["kind"] == "raw"]
        for op in raw:
            self.assertTrue(op["text"].startswith(("result[", "if")),
                            msg=op["text"])

    def test_no_symbolic_operation_is_raw(self):
        for op in self.operations:
            if op["kind"] == "raw":
                self.assertFalse(op.get("symbolic"), msg=op["text"])


class StaticIslandsRespectSymbolicBoundaries(unittest.TestCase):
    def test_symbolic_gate_does_not_enter_a_zx_segment(self):
        declarations, operations, n = _parse_program(SYMBOLIC_SOURCE)
        optimized, segments = _optimize_static_islands(operations, n, None)
        # h q[0]; h q[0]; cancel, but they sit before the first symbolic gate.
        self.assertEqual(len(segments), 1)
        self.assertIn("verified", [s["status"] for s in segments])

    def test_symbolic_gates_survive_optimisation(self):
        declarations, operations, n = _parse_program(SYMBOLIC_SOURCE)
        optimized, _ = _optimize_static_islands(operations, n, None)
        sym = [op for op in optimized if op.get("symbolic")]
        self.assertEqual(len(sym), 2)


class Serialisation(unittest.TestCase):
    def test_output_preserves_symbolic_parameters(self):
        declarations, operations, n = _parse_program(SYMBOLIC_SOURCE)
        optimized, _ = _optimize_static_islands(operations, n, None)
        text = _serialize(declarations, optimized)
        self.assertIn("rz(phi) q[0];", text)
        self.assertIn("phi * 2 + pi / 3", text)
        self.assertIn("input float phi;", text)

    def test_output_reparses_to_the_same_symbols(self):
        declarations, operations, n = _parse_program(SYMBOLIC_SOURCE)
        optimized, _ = _optimize_static_islands(operations, n, None)
        text = _serialize(declarations, optimized)
        _, again, _ = _parse_program(text)
        symbols = {tuple(sorted(op.get("free_symbols", [])))
                   for op in again if op.get("symbolic")}
        self.assertEqual(symbols, {("phi",)})

    def test_control_flow_is_preserved(self):
        declarations, operations, n = _parse_program(SYMBOLIC_SOURCE)
        optimized, _ = _optimize_static_islands(operations, n, None)
        text = _serialize(declarations, optimized)
        self.assertIn("if (result[0] == 1) {", text)
        self.assertIn("measure q[0]", text)


class ReportShape(unittest.TestCase):
    def test_unmeasurable_metrics_are_null_not_zero(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from qomni.qasm3_subset import run_pipeline

        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "s.qasm"
            src.write_text(SYMBOLIC_SOURCE, encoding="utf-8")
            report = run_pipeline(str(src))
        metrics = report["metrics"]
        self.assertIsNone(metrics["t_count_before"])
        self.assertIsNone(metrics["depth_after"])
        self.assertIn("unavailable_reason", metrics)
        self.assertEqual(report["verification_status"], "unverified")
        self.assertIn("optimization_status", report)


class ValidatorUnderstandsSymbolicGates(unittest.TestCase):
    """A symbolic gate legitimately has empty params -- with the right hint."""

    def test_without_hint_it_looks_like_a_missing_parameter(self):
        from qomni import ir_validator
        from qomni.ir import CircuitIR
        ir = CircuitIR(num_qubits=1, gates=[Gate("rz", [0])])
        self.assertIn(ir_validator.E_MISSING_PARAM,
                      ir_validator.validate(ir).codes())

    def test_with_hint_it_is_a_warning_not_an_error(self):
        from qomni import ir_validator
        from qomni.ir import CircuitIR
        ir = CircuitIR(num_qubits=1, gates=[Gate("rz", [0])])
        result = ir_validator.validate(
            ir, symbolic_params={0: {"theta": "phi"}})
        self.assertTrue(result.ok)
        self.assertIn(ir_validator.W_SYMBOLIC_UNEVALUATED, result.codes())
        self.assertNotIn(ir_validator.E_MISSING_PARAM, result.codes())

    def test_parser_output_validates_cleanly(self):
        from qomni import ir_validator
        from qomni.ir import CircuitIR
        declarations, operations, n = _parse_program(SYMBOLIC_SOURCE)
        gates, hints = [], {}
        for op in operations:
            if op["kind"] != "gate":
                continue
            if op.get("symbolic"):
                hints[len(gates)] = dict(op["symbolic_params"])
            gates.append(op["gate"])
        ir = CircuitIR(num_qubits=n, gates=gates)
        result = ir_validator.validate(ir, symbolic_params=hints)
        self.assertTrue(result.ok, msg=str(result.errors))
        self.assertIn(ir_validator.W_SYMBOLIC_UNEVALUATED, result.codes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
