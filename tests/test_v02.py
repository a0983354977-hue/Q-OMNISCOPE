"""v0.2 test suite.

The important tests here are not shape checks: the rewrite engine is
validated against an independent numpy operator simulation, so every rule
must preserve the unitary up to a global phase on random circuits. QASM
export is validated by real external parsers (Qiskit and PyZX), and QCEC
gets both a positive and a negative control so a broken verifier cannot
pass silently.
"""

from __future__ import annotations

import math
import random
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path

import numpy as np

from qomni import candidate_manager
from qomni.engines import pyzx_engine, qcec_engine, qiskit_engine, quartz_engine
from qomni.ir import CircuitIR, Gate, QasmError, ir_stats, load_qasm_file
from qomni.pipeline import run_pipeline
from qomni.qasm3_subset import _optimize_static_islands, _parse_program, _serialize

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"

I2 = np.eye(2, dtype=complex)
X = np.array([[0, 1], [1, 0]], dtype=complex)
Y = np.array([[0, -1j], [1j, 0]], dtype=complex)
Z = np.diag([1, -1]).astype(complex)
H = np.array([[1, 1], [1, -1]], dtype=complex) / math.sqrt(2)
S = np.diag([1, 1j]).astype(complex)
SDG = np.diag([1, -1j]).astype(complex)
T = np.diag([1, np.exp(1j * math.pi / 4)]).astype(complex)
TDG = np.diag([1, np.exp(-1j * math.pi / 4)]).astype(complex)
SX = 0.5 * np.array([[1 + 1j, 1 - 1j], [1 - 1j, 1 + 1j]], dtype=complex)
SXDG = SX.conj().T


def _u1(t: float) -> np.ndarray:
    return np.diag([1, np.exp(1j * t)]).astype(complex)


def _rz(t: float) -> np.ndarray:
    return np.diag([np.exp(-1j * t / 2), np.exp(1j * t / 2)]).astype(complex)


def _rx(t: float) -> np.ndarray:
    return math.cos(t / 2) * I2 - 1j * math.sin(t / 2) * X


def _ry(t: float) -> np.ndarray:
    return math.cos(t / 2) * I2 - 1j * math.sin(t / 2) * Y


def _u3(th: float, ph: float, lam: float) -> np.ndarray:
    return np.array([
        [math.cos(th / 2), -np.exp(1j * lam) * math.sin(th / 2)],
        [np.exp(1j * ph) * math.sin(th / 2),
         np.exp(1j * (ph + lam)) * math.cos(th / 2)],
    ], dtype=complex)


def _embed(mat: np.ndarray, targets: list[int], n: int) -> np.ndarray:
    """Lift a k-qubit operator onto n qubits; targets[0] is the low bit."""
    dim = 1 << n
    k = len(targets)
    out = np.zeros((dim, dim), dtype=complex)
    for col in range(dim):
        src = sum(((col >> t) & 1) << i for i, t in enumerate(targets))
        for row in range(1 << k):
            amp = mat[row, src]
            if amp == 0:
                continue
            dst = col
            for i, t in enumerate(targets):
                dst = (dst & ~(1 << t)) | (((row >> i) & 1) << t)
            out[dst, col] += amp
    return out


def _controlled(base: np.ndarray, controls: list[int], targets: list[int],
                n: int) -> np.ndarray:
    sub = _embed(base, targets, n)
    dim = 1 << n
    on = [all((i >> c) & 1 for c in controls) for i in range(dim)]
    out = np.zeros((dim, dim), dtype=complex)
    for i in range(dim):
        for j in range(dim):
            if on[i] and on[j]:
                out[i, j] = sub[i, j]
            elif i == j and not on[i]:
                out[i, j] = 1
    return out


def _swap(pair: list[int], n: int) -> np.ndarray:
    dim = 1 << n
    a, b = pair[0], pair[1]
    out = np.zeros((dim, dim), dtype=complex)
    for col in range(dim):
        bit_a = (col >> a) & 1
        bit_b = (col >> b) & 1
        dst = col & ~(1 << a) & ~(1 << b)
        dst |= (bit_b << a) | (bit_a << b)
        out[dst, col] = 1
    return out


def _gate_operator(g: Gate, n: int) -> np.ndarray:
    p = g.params
    base = None
    if g.name == "h":
        base = H
    elif g.name == "x":
        base = X
    elif g.name == "y":
        base = Y
    elif g.name == "z":
        base = Z
    elif g.name == "id":
        base = I2
    elif g.name == "s":
        base = S
    elif g.name == "sdg":
        base = SDG
    elif g.name == "t":
        base = T
    elif g.name == "tdg":
        base = TDG
    elif g.name == "sx":
        base = SX
    elif g.name == "sxdg":
        base = SXDG
    elif g.name == "u1":
        base = _u1(p["theta"])
    elif g.name == "rx":
        base = _rx(p["theta"])
    elif g.name == "ry":
        base = _ry(p["theta"])
    elif g.name == "rz":
        base = _rz(p["theta"])
    elif g.name == "u2":
        base = _u3(math.pi / 2, p["phi"], p["lam"])
    elif g.name in ("u3", "u"):
        base = _u3(p["theta"], p["phi"], p["lam"])
    elif g.name in ("cx", "ccx"):
        base = X
    elif g.name in ("cz", "ccz"):
        base = Z
    elif g.name == "cy":
        base = Y
    elif g.name == "ch":
        base = H
    elif g.name == "cp":
        base = _u1(p["theta"])
    elif g.name == "crz":
        base = _rz(p["theta"])
    elif g.name == "swap":
        return _swap(g.qubits, n)

    if base is None:
        raise AssertionError(f"simulator has no matrix for '{g.name}'")
    if g.controls:
        return _controlled(base, g.controls, g.qubits, n)
    return _embed(base, g.qubits, n)


def _primitives(g: Gate) -> list[Gate]:
    if g.name == "rzz":
        a, b = g.controls[0], g.qubits[0]
        th = g.params["theta"]
        return [Gate("cx", [b], [a]), Gate("rz", [b], params={"theta": th}),
                Gate("cx", [b], [a])]
    if g.name == "ccz":
        t = g.qubits[0]
        return [Gate("h", [t]), Gate("ccx", [t], list(g.controls)),
                Gate("h", [t])]
    if g.name == "cswap":
        a, b, c = g.controls[0], g.qubits[0], g.qubits[1]
        return [Gate("cx", [c], [b]), Gate("ccx", [c], [a, b]),
                Gate("cx", [c], [b])]
    return [g]


def unitary(ir: CircuitIR) -> np.ndarray:
    n = ir.num_qubits
    total = np.eye(1 << n, dtype=complex)
    for g in ir.gates:
        if g.name in ("measure", "barrier"):
            continue
        if g.name == "reset":
            raise AssertionError("reset is not unitary")
        for prim in _primitives(g):
            total = _gate_operator(prim, n) @ total
    return total


def assert_same_unitary(tc: unittest.TestCase, a: CircuitIR, b: CircuitIR,
                        tol: float = 1e-9) -> None:
    ua, ub = unitary(a), unitary(b)
    ratio = None
    for idx in np.ndindex(ub.shape):
        if abs(ub[idx]) > 1e-8:
            ratio = ua[idx] / ub[idx]
            break
    tc.assertIsNotNone(ratio, "reference operator is zero")
    tc.assertAlmostEqual(abs(abs(ratio) - 1), 0.0, places=6,
                         msg="difference is not a global phase")
    np.testing.assert_allclose(ua, ratio * ub, atol=tol)


# ---------------------------------------------------------------------------
# OpenQASM 2.0 front end
# ---------------------------------------------------------------------------

class QasmFrontend(unittest.TestCase):
    def test_mixed_gate_fidelity(self):
        ir = load_qasm_file(str(SAMPLES / "chaos.qasm"))
        names = [g.name for g in ir.gates]
        self.assertIn("u2", names)
        self.assertIn("u3", names)
        self.assertIn("barrier", names)

        u2 = next(g for g in ir.gates if g.name == "u2")
        self.assertAlmostEqual(u2.params["phi"], 0.2)
        self.assertAlmostEqual(u2.params["lam"], 0.3)
        u3 = next(g for g in ir.gates if g.name == "u3")
        self.assertAlmostEqual(u3.params["lam"], 0.6)

        ccx = next(g for g in ir.gates if g.name == "ccx")
        self.assertEqual(ccx.controls, [0, 1])
        self.assertEqual(ccx.qubits, [2])

        swap = next(g for g in ir.gates if g.name == "swap")
        self.assertEqual(swap.qubits, [0, 4])
        self.assertEqual(swap.controls, [])

        # two cregs: c[3] then d[2]; measure q[1]->d[1] lands on clbit 4
        self.assertEqual(ir.num_clbits, 5)
        last = [g for g in ir.gates if g.name == "measure"][-1]
        self.assertEqual(last.qubits, [1])
        self.assertEqual(last.clbits, [4])

    def test_custom_gate_and_register_broadcast(self):
        ir = load_qasm_file(str(SAMPLES / "extreme.qasm"))
        h_gates = [g for g in ir.gates if g.name == "h"]
        self.assertEqual([g.qubits for g in h_gates], [[0], [1], [2], [3]])
        cx = [g for g in ir.gates if g.name == "cx"]
        self.assertEqual([(g.controls[0], g.qubits[0]) for g in cx],
                         [(0, 4), (1, 5), (2, 6), (3, 7)])
        # phase_shift(pi/2) a { u1(theta/2) a; u1(theta/2) a; }
        amps = [g.params["theta"] for g in ir.gates if g.name == "u1"]
        self.assertEqual(len(amps), 2)
        for theta in amps:
            self.assertAlmostEqual(theta, math.pi / 4, places=12)

    def test_parameter_expressions(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[1];\n'
            "rz(pi/2) q[0]; rz(-pi/4) q[0]; rz(2*pi/3) q[0]; rz(1/2^1*pi) q[0];\n")
        thetas = [g.params["theta"] for g in ir.gates]
        np.testing.assert_allclose(thetas, [math.pi / 2, -math.pi / 4,
                                            2 * math.pi / 3, math.pi / 2])

    def test_rejects_unsupported_input(self):
        with self.assertRaisesRegex(QasmError, "OpenQASM 3.0 is not supported"):
            CircuitIR.from_qasm(
                'OPENQASM 3.0; include "stdgates.inc"; const int N = 8;')
        with self.assertRaises(QasmError):
            CircuitIR.from_qasm('OPENQASM 2.0; qreg q[1]; foo q[0];')
        with self.assertRaises(QasmError):
            CircuitIR.from_qasm('OPENQASM 2.0; qreg q[1]; creg c[1]; '
                                'if(c==1) x q[0];')
        with self.assertRaises(QasmError):
            CircuitIR.from_qasm('OPENQASM 2.0; qreg q[2]; creg c[1]; '
                                'measure q -> c;')
        with self.assertRaises(QasmError):
            CircuitIR.from_qasm('OPENQASM 2.0; qreg q[1]; h q[3];')


class Qasm3Subset(unittest.TestCase):
    SOURCE = """OPENQASM 3.0;
include "stdgates.inc";
const int N = 2;
const float theta = pi/4;
qubit[N] q;
bit[N] result;
input float phi;
h q[0];
h q[0];
for int i in [0:N-1] {
    rx(theta) q[i];
    rz(phi) q[i];
}
for int i in [0:N-1] {
    result[i] = measure q[i];
}
if (result[0] == 1) {
    x q[1];
}
"""

    def test_expands_loops_and_preserves_symbolic_and_dynamic_ops(self):
        declarations, operations, n_qubits = _parse_program(self.SOURCE)
        optimized, _ = _optimize_static_islands(operations, n_qubits, None)
        output = _serialize(declarations, optimized)

        self.assertIn("const int N = 2;", output)
        self.assertIn("input float phi;", output)
        self.assertIn("rz(phi) q[0];", output)
        self.assertIn("rz(phi) q[1];", output)
        self.assertIn("result[0] = measure q[0];", output)
        self.assertIn("result[1] = measure q[1];", output)
        self.assertIn("if (result[0] == 1) {", output)
        self.assertNotIn("for int", output)

    def test_rejects_non_integer_loop_bounds(self):
        source = self.SOURCE.replace("[0:N-1]", "[0:0.5]", 1)
        with self.assertRaisesRegex(QasmError, "expected an integer expression"):
            _parse_program(source)

    @unittest.skipUnless(qcec_engine.available(), "mqt-qcec is not installed")
    def test_only_adopts_static_rewrite_after_qcec_proof(self):
        source = """OPENQASM 3.0;
include "stdgates.inc";
qubit[2] q;
bit[2] result;
input float phi;
h q[0];
h q[0];
rz(phi) q[0];
result[0] = measure q[0];
if (result[0] == 1) {
    x q[1];
}
"""
        declarations, operations, n_qubits = _parse_program(source)
        optimized, segments = _optimize_static_islands(operations, n_qubits, None)
        output = _serialize(declarations, optimized)

        self.assertTrue(any(segment["status"] == "verified" for segment in segments))
        self.assertNotIn("h q[0];", output)
        self.assertIn("input float phi;", output)
        self.assertIn("if (result[0] == 1) {", output)

    def test_pipeline_reports_partial_and_writes_reparseable_output(self):
        with TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "input.qasm"
            input_path.write_text(self.SOURCE, encoding="utf-8")
            output_dir = Path(temp_dir) / "output"
            report = run_pipeline(
                str(input_path), out_dir=str(output_dir), verify_timeout=10)

            self.assertEqual(report["status"], "partial")
            self.assertEqual(report["verification"]["status"], "partial")
            output_path = Path(report["artifacts"]["output_qasm"])
            self.assertTrue(output_path.is_file())
            _parse_program(output_path.read_text(encoding="utf-8"))


class QasmExport(unittest.TestCase):
    def test_export_is_stable_and_preserves_unitary(self):
        for name in ("chaos", "clifford_t", "extreme"):
            ir = load_qasm_file(str(SAMPLES / f"{name}.qasm"))
            text1 = ir.to_qasm()
            again = CircuitIR.from_qasm(text1)
            self.assertEqual(text1, again.to_qasm(),
                             msg=f"{name}: export is not canonical/stable")
            self.assertEqual(ir.num_qubits, again.num_qubits)
            self.assertEqual(ir.num_clbits, again.num_clbits)
            if name != "extreme":      # reset is not a unitary map
                assert_same_unitary(self, ir, again)

    def test_external_parsers_accept_output(self):
        for name in ("chaos", "clifford_t", "extreme"):
            text = load_qasm_file(str(SAMPLES / f"{name}.qasm")).to_qasm()
            if qiskit_engine.available():
                from qiskit import QuantumCircuit
                QuantumCircuit.from_qasm_str(text)      # raises on invalid QASM
            import pyzx as zx
            zx.Circuit.from_qasm(text)

    def test_non_standard_gates_are_expanded(self):
        ir = CircuitIR(3)
        ir.gates = [Gate("rzz", [1], [0], params={"theta": 0.4}),
                    Gate("ccz", [2], [0, 1]),
                    Gate("cp", [2], [1], params={"theta": 0.7})]
        exported = ir.to_qasm()
        self.assertNotIn("rzz", exported)
        self.assertNotIn("ccz", exported)
        self.assertIn("cu1(", exported)      # cp is exported under its QASM name
        self.assertNotIn(" cp(", exported)
        from qiskit import QuantumCircuit
        QuantumCircuit.from_qasm_str(exported)


# ---------------------------------------------------------------------------
# Engine bridges
# ---------------------------------------------------------------------------

class PyzxBridge(unittest.TestCase):
    def _sample(self) -> CircuitIR:
        return CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[3];\n'
            "h q[0]; t q[0]; cx q[0],q[1]; rz(0.3) q[1]; u1(0.2) q[2];\n"
            "swap q[0],q[2]; ccx q[0],q[1],q[2]; s q[1]; sdg q[1];\n")

    def test_bridge_preserves_unitary(self):
        ir = self._sample()
        back = pyzx_engine.circuit_to_ir(
            pyzx_engine.ir_to_pyZX_circuit(ir), name=ir.name)
        back.num_qubits = ir.num_qubits
        assert_same_unitary(self, ir, back)

    def test_reduce_preserves_unitary(self):
        ir = self._sample()
        reduced = pyzx_engine.reduce_unitary(ir)
        reduced.num_qubits = ir.num_qubits
        assert_same_unitary(self, ir, reduced)

    def test_reset_is_refused_not_dropped(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[1]; h q[0]; reset q[0];')
        with self.assertRaises(ValueError):
            pyzx_engine.ir_to_pyZX_circuit(ir)


class RuleSearch(unittest.TestCase):
    def _cost(self, circuit: CircuitIR, objective: str) -> float:
        return candidate_manager.score(circuit, objective)["cost"]

    def test_cancellation_blocks(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[2];\n'
            "h q[0]; h q[0]; cx q[0],q[1]; cx q[0],q[1]; s q[1]; sdg q[1];\n")
        out = quartz_engine.rewrite(ir, self._cost, "gate")
        self.assertEqual(out.gate_count(), 0)

    def test_t_gate_fusion_is_exact(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[2];\n'
            "t q[0]; t q[0]; t q[1]; t q[1]; t q[1]; t q[1];\n")
        out = quartz_engine.rewrite(ir, self._cost, "tcount")
        self.assertEqual(out.gate_count(), 2)
        self.assertEqual(out.t_count(), 0)
        names = sorted(g.name for g in out.gates)
        self.assertEqual(names, ["s", "z"])
        assert_same_unitary(self, ir, out)

    def test_phase_commutes_through_cx_control(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[2];\n'
            "u1(0.4) q[0]; cx q[0],q[1]; u1(0.6) q[0];\n")
        out = quartz_engine.rewrite(ir, self._cost, "gate")
        self.assertEqual(out.gate_count(), 2)
        fused = out.gates[0]
        self.assertEqual((fused.name, fused.qubits), ("u1", [0]))
        self.assertAlmostEqual(fused.params["theta"], 1.0, places=9)
        assert_same_unitary(self, ir, out)

    def test_phase_does_not_commute_through_cx_target(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[2];\n'
            "u1(0.4) q[1]; cx q[0],q[1]; u1(0.6) q[1];\n")
        out = quartz_engine.rewrite(ir, self._cost, "gate")
        self.assertEqual(out.gate_count(), 3)

    def test_hadamard_conjugation(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[2];\n'
            "h q[0]; rz(0.5) q[0]; h q[0]; h q[1]; cx q[0],q[1]; h q[1];\n")
        out = quartz_engine.rewrite(ir, self._cost, "gate")
        names = [g.name for g in out.gates]
        self.assertIn("rx", names)
        self.assertIn("cz", names)
        self.assertNotIn("h", names)
        assert_same_unitary(self, ir, out)

    def test_every_conjugation_identity_holds(self):
        # Each pattern must collapse from three gates to one *and* keep the
        # operator. Checking only one variant is how a control/target mix-up
        # slips through, so every wire placement is exercised here.
        patterns = [
            "h q[0]; rz(0.5) q[0]; h q[0];",
            "h q[1]; rx(0.5) q[1]; h q[1];",
            "h q[1]; cx q[0],q[1]; h q[1];",
            "h q[0]; cz q[0],q[1]; h q[0];",
            "h q[1]; cz q[0],q[1]; h q[1];",
        ]
        for pattern in patterns:
            ir = CircuitIR.from_qasm(
                'OPENQASM 2.0; include "qelib1.inc"; qreg q[2];\n' + pattern)
            out = quartz_engine.rewrite(ir, self._cost, "gate")
            self.assertEqual(out.gate_count(), 1, msg=pattern)
            assert_same_unitary(self, ir, out)

    def test_unproven_patterns_are_left_alone(self):
        # h(q0) . CX(q0,q1) . h(q0) has no single-gate form (it is neither
        # CX nor CZ), and h(q0) . CX(q0,q1) . h(q1) is not a pattern at all.
        for pattern in ("h q[0]; cx q[0],q[1]; h q[0];",
                        "h q[0]; cx q[0],q[1]; h q[1];"):
            ir = CircuitIR.from_qasm(
                'OPENQASM 2.0; include "qelib1.inc"; qreg q[2];\n' + pattern)
            out = quartz_engine.rewrite(ir, self._cost, "gate")
            self.assertEqual(out.gate_count(), 3, msg=pattern)
            assert_same_unitary(self, ir, out)

    def test_x_basis_group_fusion(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[2];\n'
            "x q[0]; sx q[0]; sx q[1]; sx q[1]; sxdg q[1]; sxdg q[1];\n")
        out = quartz_engine.rewrite(ir, self._cost, "gate")
        # q0: x.sx = sxdg; q1: sx.sx.sxdg.sxdg = identity
        self.assertEqual([(g.name, g.qubits) for g in out.gates],
                         [("sxdg", [0])])
        assert_same_unitary(self, ir, out)

    def test_measurement_wall_is_respected(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[1]; creg c[1];\n'
            "t q[0]; measure q[0]->c[0]; t q[0];\n")
        out = quartz_engine.rewrite(ir, self._cost, "gate")
        self.assertEqual([g.name for g in out.gates], ["t", "measure", "t"])

    def test_random_circuits_stay_equivalent(self):
        rng = random.Random(20261107)
        one = ["h", "x", "y", "z", "s", "sdg", "t", "tdg"]
        rot = ["rx", "ry", "rz", "u1"]
        for trial in range(30):
            n = rng.choice([2, 2, 3, 4])
            ir = CircuitIR(n)
            for _ in range(rng.randint(6, 18)):
                kind = rng.random()
                q = rng.randrange(n)
                if kind < 0.45:
                    ir.gates.append(Gate(rng.choice(one), [q]))
                elif kind < 0.65:
                    name = rng.choice(rot)
                    ir.gates.append(Gate(name, [q], params={
                        "theta": rng.choice([math.pi / 4, math.pi / 2,
                                             math.pi, 0.37, -0.81])}))
                elif kind < 0.85 or n < 3:
                    p, r = rng.sample(range(n), 2)
                    name = rng.choice(["cx", "cz", "swap"])
                    if name == "swap":
                        ir.gates.append(Gate("swap", [p, r]))
                    else:
                        ir.gates.append(Gate(name, [r], [p]))
                else:
                    p, r, t = rng.sample(range(n), 3)
                    ir.gates.append(Gate(rng.choice(["ccx", "ccz"]), [t], [p, r]))
            for objective in quartz_engine.DEFAULT_OBJECTIVES:
                out = quartz_engine.rewrite(ir, self._cost, objective)
                self.assertLessEqual(out.gate_count(), ir.gate_count())
                assert_same_unitary(self, ir, out, tol=1e-9)


# ---------------------------------------------------------------------------
# Candidate manager
# ---------------------------------------------------------------------------

class CandidateManager(unittest.TestCase):
    def test_fingerprint_matches_equal_circuits(self):
        a = CircuitIR.from_qasm('OPENQASM 2.0; qreg q[2]; h q[0]; cx q[0],q[1];')
        b = CircuitIR.from_qasm('OPENQASM 2.0; qreg q[2]; h q[0]; cx q[0],q[1];')
        self.assertEqual(candidate_manager.fingerprint(a),
                         candidate_manager.fingerprint(b))

    def test_dedup_keeps_one_of_identical(self):
        a = CircuitIR.from_qasm('OPENQASM 2.0; qreg q[1]; h q[0]; h q[0];')
        pool = candidate_manager.collect(
            [("x", "e1", a), ("y", "e2", a.copy())], "balanced")
        self.assertEqual(len(pool), 1)

    def test_ranking_prefers_cheaper(self):
        small = CircuitIR.from_qasm('OPENQASM 2.0; qreg q[2]; cx q[0],q[1];')
        big = CircuitIR.from_qasm(
            'OPENQASM 2.0; qreg q[2]; cx q[0],q[1]; cx q[0],q[1]; cx q[0],q[1];')
        pool = candidate_manager.collect(
            [("big", "e", big), ("small", "e", small)], "gate")
        self.assertEqual(pool[0].label, "small")

    def test_edges_change_the_cost(self):
        ir = CircuitIR.from_qasm('OPENQASM 2.0; qreg q[3]; cx q[0],q[2];')
        direct = candidate_manager.score(ir, "gate", edges=[(0, 2), (1, 2)])
        routed = candidate_manager.score(ir, "gate", edges=[(0, 1), (1, 2)])
        self.assertEqual(direct["nonlocal"], 0)
        self.assertEqual(routed["nonlocal"], 1)
        self.assertGreater(routed["cost"], direct["cost"])


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

class Verification(unittest.TestCase):
    def setUp(self):
        if not qcec_engine.available():
            self.skipTest("mqt-qcec not installed")

    def test_positive_and_negative_control(self):
        ir = CircuitIR.from_qasm(
            'OPENQASM 2.0; include "qelib1.inc"; qreg q[2]; creg c[2];\n'
            "h q[0]; cx q[0],q[1]; t q[1];\n"
            "measure q[0]->c[0]; measure q[1]->c[1];\n")
        good = ir.copy()
        self.assertEqual(qcec_engine.verify_equivalent(ir, good)["status"],
                         "verified")

        bad = ir.copy()
        bad.gates.insert(0, Gate("z", [0]))
        self.assertEqual(qcec_engine.verify_equivalent(ir, bad)["status"],
                         "not_equivalent")


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

class Pipeline(unittest.TestCase):
    def test_no_gate_regression_on_corpus(self):
        # Without verification there is no proof, so the input circuit must be
        # the reported answer: a cheap unproved rewrite is never accepted.
        for name in ("bell", "redundant", "chaos", "clifford_t", "extreme"):
            report = run_pipeline(str(SAMPLES / f"{name}.qasm"), verify=False)
            self.assertEqual(report["status"], "ok", msg=name)
            self.assertEqual(report["verification_status"], "not_requested", msg=name)
            self.assertEqual(report["candidate_acceptance"], "fallback_original",
                             msg=name)
            self.assertEqual(report["selected"], "input", msg=name)
            m = report["metrics"]
            self.assertEqual(m["gates_after"], m["gates_before"], msg=name)
            self.assertEqual(m["t_count_after"], m["t_count_before"], msg=name)
            self.assertIn("selected", report)
            self.assertIn("candidates", report)

    def test_end_to_end_verification(self):
        if not qcec_engine.available():
            self.skipTest("mqt-qcec not installed")
        report = run_pipeline(str(SAMPLES / "clifford_t.qasm"))
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["verification"]["status"], "verified")
        self.assertTrue(report["selected"].startswith("quartz/"), msg=report["selected"])
        self.assertLess(report["metrics"]["gates_after"],
                        report["metrics"]["gates_before"])

    def test_interleaved_measurement_skips_transpile(self):
        if not qcec_engine.available():
            self.skipTest("mqt-qcec not installed")
        report = run_pipeline(str(SAMPLES / "chaos.qasm"))
        self.assertEqual(report["status"], "ok")
        compile_stage = next(s for s in report["stages"] if s["stage"] == "compile")
        self.assertEqual(compile_stage["status"], "skipped")
        self.assertIn("interleaved", compile_stage["reason"])
        self.assertEqual(report["verification"]["status"], "verified")

    def test_objective_changes_ranking(self):
        report = run_pipeline(str(SAMPLES / "clifford_t.qasm"),
                              verify=False, objective="tcount")
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["objective"], "tcount")
        costs = [c["cost"] for c in report["candidates"]]
        self.assertEqual(costs, sorted(costs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
