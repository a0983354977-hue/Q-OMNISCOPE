"""Engine 01 - PyZX bridge (ZX-calculus graph rewriting).

Translation is direct object construction, never a QASM round-trip: the
v0.1 round-trip went through PyZX's parser, which silently dropped u2/u3
parameters, Toffoli controls and `x` targets. Direct construction keeps
every wire and parameter.

Phase convention: PyZX's ZPhase is exactly u1(theta) = diag(1, e^{i theta})
and XPhase is exactly rx(theta); S/T are exact. A ZX graph rewrite is only
defined up to a global scalar, so the extracted circuit carries an *unknown*
global phase by construction.

The IR records that honestly rather than approximately:
  * `meta["phase_loose"] = True`  -- a phase may differ
  * `meta["phase_scope"] = "unknown_offset"` -- no numeric value is claimed,
    because PyZX does not report the scalar it dropped. Writing a guessed
    number into `global_phase` would be worse than recording its absence.

QCEC then reports `equivalent_up_to_global_phase`, which `phase.py` maps onto
the `equivalent_up_to_global_phase` relation. A reduction is never reported
as exact equality unless exact phases were tracked.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

import pyzx as zx
from pyzx import gates as pg

from ..ir import CircuitIR, Gate

_PARAM_SIGNATURE = {"u": ("theta", "phi", "lam"), "u3": ("theta", "phi", "lam"),
                    "u2": ("phi", "lam"), "u1": ("theta",), "cp": ("theta",),
                    "crz": ("theta",), "crx": ("theta",), "cry": ("theta",),
                    "rz": ("theta",), "rx": ("theta",), "ry": ("theta",),
                    "rzz": ("theta",)}


def _frac(radians: float) -> Fraction:
    """Radians -> exact fraction of pi (PyZX phases are multiples of pi)."""
    return Fraction(radians / math.pi).limit_denominator(10 ** 6)


def _radians(phase: Any) -> float:
    return float(phase) * math.pi


# ---------------------------------------------------------------------------
# pyzx -> IR
# ---------------------------------------------------------------------------

def pyzx_gate_to_ir(gt: Any) -> Gate:
    """Translate one pyzx gate into canonical IR. Raises on unknown gates."""
    cls = type(gt).__name__
    target = getattr(gt, "target", None)
    control = getattr(gt, "control", None)
    adjoint = bool(getattr(gt, "adjoint", False))

    def out(name: str, qubits: list[int], controls: list[int] | None = None,
            params: dict[str, float] | None = None) -> Gate:
        return Gate(name, qubits, controls or [], [], params or {})

    if cls == "HAD":
        return out("h", [int(target)])
    if cls == "NOT":
        return out("x", [int(target)])
    if cls == "Y":
        return out("y", [int(target)])
    if cls == "Z":
        return out("z", [int(target)])
    if cls == "S":
        return out("sdg" if adjoint else "s", [int(target)])
    if cls == "T":
        return out("tdg" if adjoint else "t", [int(target)])
    if cls == "SX":
        return out("sxdg" if adjoint else "sx", [int(target)])
    if cls == "ZPhase":
        return out("u1", [int(target)], params={"theta": _radians(gt.phase)})
    if cls == "XPhase":
        return out("rx", [int(target)], params={"theta": _radians(gt.phase)})
    if cls == "YPhase":
        return out("ry", [int(target)], params={"theta": _radians(gt.phase)})
    if cls == "Tofolli":
        return out("ccx", [int(gt.target)], [int(gt.ctrl1), int(gt.ctrl2)])
    if cls == "CCZ":
        return out("ccz", [int(gt.target)], [int(gt.ctrl1), int(gt.ctrl2)])
    if cls == "CSWAP":
        return out("cswap", [int(gt.target)], [int(gt.ctrl1)])
    if cls == "SWAP":
        return out("swap", [int(gt.control), int(gt.target)])
    if cls == "CNOT":
        return out("cx", [int(gt.target)], [int(gt.control)])
    if cls == "CZ":
        return out("cz", [int(gt.target)], [int(gt.control)])
    if cls == "CY":
        return out("cy", [int(gt.target)], [int(gt.control)])
    if cls == "CHAD":
        return out("ch", [int(gt.target)], [int(gt.control)])
    if cls in ("CPhase", "CRZ", "CRX", "CRY"):
        name = {"CPhase": "cp", "CRZ": "crz", "CRX": "crx", "CRY": "cry"}[cls]
        return out(name, [int(gt.target)], [int(gt.control)],
                   {"theta": _radians(gt.phase)})
    if cls == "RZZ":
        return out("rzz", [int(gt.target)], [int(gt.control)],
                   {"theta": _radians(gt.phase)})
    if cls == "ParityPhase":
        targets = [int(t) for t in getattr(gt, "targets", [])]
        if len(targets) != 2:
            raise ValueError(f"ParityPhase over {len(targets)} qubits unsupported")
        return out("rzz", [targets[1]], [targets[0]],
                   {"theta": _radians(gt.phase)})
    if cls == "U3":
        return out("u3", [int(target)],
                   params={"theta": _radians(gt.theta), "phi": _radians(gt.phi),
                           "lam": _radians(gt.rho)})
    if cls == "U2":
        return out("u2", [int(target)],
                   params={"phi": _radians(gt.theta), "lam": _radians(gt.phi)})
    if cls == "Reset":
        return out("reset", [int(target)])
    if cls == "Measurement":
        bit = getattr(gt, "result_bit", None)
        return Gate("measure", [int(target)], clbits=[int(bit or 0)])
    raise ValueError(f"pyzx gate class '{cls}' has no IR mapping")


def circuit_to_ir(circ: zx.Circuit, name: str = "circuit") -> CircuitIR:
    ir = CircuitIR(
        num_qubits=int(circ.qubits),
        num_clbits=int(circ.bits),
        name=name,
        gates=[pyzx_gate_to_ir(gt) for gt in circ.gates],
    )
    return ir


def load_qasm(path: str, name: str | None = None) -> CircuitIR:
    """Compatibility shim: the IR now owns the OpenQASM 2.0 front end."""
    from ..ir import load_qasm_file
    return load_qasm_file(path, name=name)


# ---------------------------------------------------------------------------
# IR -> pyzx
# ---------------------------------------------------------------------------

_SIMPLE = {"h": pg.HAD, "x": pg.NOT, "y": pg.Y, "z": pg.Z,
           "s": pg.S, "t": pg.T, "sx": pg.SX}
_ADJOINT = {"sdg": (pg.S, True), "tdg": (pg.T, True), "sxdg": (pg.SX, True)}


def ir_to_pyZX_circuit(ir: CircuitIR) -> zx.Circuit:
    """Unified IR -> pyzx.Circuit by direct construction (no QASM)."""
    circ = zx.Circuit(ir.num_qubits)
    for g in ir.gates:
        name = g.name
        if name in ("measure", "barrier"):
            continue
        if name == "reset":
            raise ValueError("reset has no unitary ZX representation")
        if name == "id":
            continue
        if name in _SIMPLE:
            circ.add_gate(_SIMPLE[name](g.qubits[0]))
            continue
        if name in _ADJOINT:
            cls, adj = _ADJOINT[name]
            circ.add_gate(cls(g.qubits[0], adjoint=adj))
            continue
        if name in ("u1", "rz"):
            # rz(theta) = e^{-i theta/2} u1(theta); PyZX stores the u1 phase.
            circ.add_gate(pg.ZPhase(g.qubits[0], _frac(g.params["theta"])))
            continue
        if name in ("rx", "ry"):
            cls = pg.XPhase if name == "rx" else pg.YPhase
            circ.add_gate(cls(g.qubits[0], _frac(g.params["theta"])))
            continue
        if name in ("u", "u3"):
            circ.add_gate(pg.U3(g.qubits[0],
                                _frac(g.params.get("theta", 0.0)),
                                _frac(g.params.get("phi", 0.0)),
                                _frac(g.params.get("lam", 0.0))))
            continue
        if name == "u2":
            # u2(phi, lam) == u3(pi/2, phi, lam)
            circ.add_gate(pg.U3(g.qubits[0], Fraction(1, 2),
                                _frac(g.params.get("phi", 0.0)),
                                _frac(g.params.get("lam", 0.0))))
            continue
        if name == "cx":
            circ.add_gate(pg.CNOT(g.controls[0], g.qubits[0]))
            continue
        if name == "cz":
            circ.add_gate(pg.CZ(g.controls[0], g.qubits[0]))
            continue
        if name == "cy":
            circ.add_gate(pg.CY(g.controls[0], g.qubits[0]))
            continue
        if name == "ch":
            circ.add_gate(pg.CHAD(g.controls[0], g.qubits[0]))
            continue
        if name == "swap":
            circ.add_gate(pg.SWAP(g.qubits[0], g.qubits[1]))
            continue
        if name == "ccx":
            circ.add_gate(pg.Tofolli(g.controls[0], g.controls[1], g.qubits[0]))
            continue
        if name == "ccz":
            circ.add_gate(pg.CCZ(g.controls[0], g.controls[1], g.qubits[0]))
            continue
        if name == "cswap":
            circ.add_gate(pg.CSWAP(g.controls[0], g.qubits[0], g.qubits[1]))
            continue
        if name in ("cp", "crz", "crx", "cry"):
            cls = {"cp": pg.CPhase, "crz": pg.CRZ,
                   "crx": pg.CRX, "cry": pg.CRY}[name]
            circ.add_gate(cls(g.controls[0], g.qubits[0],
                              _frac(g.params["theta"])))
            continue
        if name == "rzz":
            circ.add_gate(pg.RZZ(g.controls[0], g.qubits[0],
                                 _frac(g.params["theta"])))
            continue
        raise ValueError(f"IR gate '{name}' has no PyZX mapping")
    return circ


def ir_to_qasm(ir: CircuitIR) -> str:
    return ir.to_qasm()


# ---------------------------------------------------------------------------
# Reduction
# ---------------------------------------------------------------------------

def reduce_unitary(ir: CircuitIR) -> CircuitIR:
    """PyZX full_reduce on the unitary part, then extract_circuit.

    Returns a unitary IR (no measurement/classical bits): interleaved
    measurement has no ZX meaning. The caller re-attaches the original
    measurement block.
    """
    unitary = ir.unitary()
    circ = ir_to_pyZX_circuit(unitary)
    graph = circ.to_graph()
    zx.full_reduce(graph)

    perm_used = False
    try:
        # up_to_perm=False preserves qubit labels, which the downstream
        # equivalence check depends on.
        extracted = zx.extract_circuit(graph, up_to_perm=False)
    except ValueError:
        extracted = zx.extract_circuit(graph, up_to_perm=True)
        perm_used = True

    out = circuit_to_ir(extracted, name=ir.name)
    out.num_qubits = ir.num_qubits
    out.meta["engine"] = "pyzx.full_reduce"
    out.meta["phase_loose"] = True
    # PyZX drops an unknown scalar; do not invent a number for it.
    out.meta["phase_scope"] = "unknown_offset"
    out.meta["input_global_phase"] = float(ir.global_phase)
    out.meta["input_gates"] = unitary.gate_count()
    if perm_used:
        out.meta["perm_warning"] = (
            "extract_circuit used up_to_perm=True; output qubit order may be permuted")
    return out
