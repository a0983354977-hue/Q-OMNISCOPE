"""Engine 03 - Qiskit hardware-aware transpilation bridge.

Optional dependency: without qiskit the compile stage reports "skipped"
and the pipeline still produces a verified candidate.

Gate coverage is complete for every gate the IR front end can produce, so
a real circuit never dies on an unmapped name. `coupling_edges()` exposes
the target topology to the cost model so candidate ranking is hardware
aware instead of purely gate-count driven.
"""

from __future__ import annotations

import math
from typing import Any

from ..ir import CONTROLLED, CircuitIR, Gate

try:
    from qiskit import ClassicalRegister, QuantumCircuit, QuantumRegister, transpile
    from qiskit.providers.fake_provider import GenericBackendV2
    _HAS_QISKIT = True
except Exception:  # pragma: no cover - environment dependent
    _HAS_QISKIT = False
    QuantumCircuit = None  # type: ignore[assignment]
    GenericBackendV2 = None  # type: ignore[assignment]


def available() -> bool:
    return _HAS_QISKIT


# Name -> qiskit single-qubit method (no parameters).
_SINGLE = {"h": "h", "x": "x", "y": "y", "z": "z", "s": "s", "sdg": "sdg",
           "t": "t", "tdg": "tdg", "id": "id", "sx": "sx", "sxdg": "sxdg"}

# Name -> qiskit method for rotation gates (theta, ...).
_ROT2 = {"cp": "cp", "crx": "crx", "cry": "cry", "crz": "crz",
         "rzz": "rzz", "rxx": "rxx"}


def ir_to_qiskit(ir: CircuitIR) -> "QuantumCircuit":
    if not _HAS_QISKIT:
        raise RuntimeError("qiskit is not installed")
    qreg = QuantumRegister(ir.num_qubits, "q")
    creg = ClassicalRegister(ir.num_clbits, "c") if ir.num_clbits else None
    qc = QuantumCircuit(qreg, creg) if creg else QuantumCircuit(qreg)

    for g in ir.gates:
        _append(qc, g)
    return qc


def _append(qc: "QuantumCircuit", g: Gate) -> None:
    name = g.name
    q = list(g.qubits)
    c = list(g.controls)

    if name == "measure":
        qc.measure(q[0], g.clbits[0] if g.clbits else 0)
        return
    if name == "reset":
        qc.reset(q[0])
        return
    if name == "barrier":
        wires = c + q
        qc.barrier(*wires) if wires else qc.barrier()
        return

    if name in _SINGLE:
        getattr(qc, _SINGLE[name])((c + q)[0])
        return
    if name == "u1":
        qc.p(g.params["theta"], q[0])
        return
    if name == "u2":
        qc.u(math.pi / 2, g.params["phi"], g.params["lam"], q[0])
        return
    if name in ("u", "u3"):
        qc.u(g.params.get("theta", 0.0), g.params.get("phi", 0.0),
             g.params.get("lam", 0.0), q[0])
        return
    if name in ("rx", "ry", "rz"):
        getattr(qc, name)(g.params["theta"], q[0])
        return
    if name in _ROT2:
        getattr(qc, _ROT2[name])(g.params["theta"], c[0], q[0])
        return
    if name == "cx":
        qc.cx(c[0], q[0])
        return
    if name == "cy":
        qc.cy(c[0], q[0])
        return
    if name == "cz":
        qc.cz(c[0], q[0])
        return
    if name == "ch":
        qc.ch(c[0], q[0])
        return
    if name == "swap":
        qc.swap(q[0], q[1])
        return
    if name == "ccx":
        qc.ccx(c[0], c[1], q[0])
        return
    if name == "ccz":
        qc.ccz(c[0], c[1], q[0])
        return
    if name == "cswap":
        qc.cswap(c[0], q[0], q[1])
        return
    raise ValueError(f"IR gate '{name}' has no qiskit mapping")


def qiskit_to_ir(qc: "QuantumCircuit", name: str = "circuit") -> CircuitIR:
    """QuantumCircuit -> Unified IR using the same control/target convention."""
    ir = CircuitIR(num_qubits=qc.num_qubits, num_clbits=qc.num_clbits, name=name)

    for inst in qc.data:
        op = inst.operation
        qargs = [qc.find_bit(x).index for x in inst.qubits]
        cargs = [qc.find_bit(x).index for x in inst.clbits]
        gname = op.name
        params = [float(p) for p in op.params] if op.params else []

        if gname == "measure":
            ir.gates.append(Gate("measure", qargs[:1], clbits=cargs[:1]))
            continue
        if gname == "reset":
            ir.gates.append(Gate("reset", qargs[:1]))
            continue
        if gname == "barrier":
            ir.gates.append(Gate("barrier", qargs))
            continue

        canonical, pkeys = _canonical(gname)
        pdict = {k: v for k, v in zip(pkeys, params)}
        nctl = CONTROLLED.get(canonical, 0)
        ir.gates.append(Gate(
            name=canonical,
            controls=qargs[:nctl],
            qubits=qargs[nctl:],
            params=pdict,
        ))
    return ir


def _canonical(qname: str) -> tuple[str, tuple[str, ...]]:
    """qiskit op name -> (IR name, param key order)."""
    table: dict[str, tuple[str, tuple[str, ...]]] = {
        "p": ("u1", ("theta",)),
        "u1": ("u1", ("theta",)),
        "u2": ("u2", ("phi", "lam")),
        "u3": ("u3", ("theta", "phi", "lam")),
        "u": ("u", ("theta", "phi", "lam")),
        "cu1": ("cp", ("theta",)),
        "cp": ("cp", ("theta",)),
        "crx": ("crx", ("theta",)),
        "cry": ("cry", ("theta",)),
        "crz": ("crz", ("theta",)),
        "rzz": ("rzz", ("theta",)),
        "rxx": ("rxx", ("theta",)),
        "rx": ("rx", ("theta",)),
        "ry": ("ry", ("theta",)),
        "rz": ("rz", ("theta",)),
        "ccx": ("ccx", ()),
        "ccz": ("ccz", ()),
        "cswap": ("cswap", ()),
    }
    if qname in table:
        return table[qname]
    if qname in _SINGLE.values() or qname in _SINGLE:
        return qname, ()
    if qname in ("cx", "cz", "cy", "ch", "swap"):
        return qname, ()
    raise ValueError(f"qiskit gate '{qname}' has no IR mapping")


# u/cx basis: universally supported by QCEC 3.11. The IBM-native
# {rz,sx,x,cx} basis triggers false not_equivalent verdicts in mqt-qcec,
# so it is avoided as the default compile target.
_BASIS_GATES = ["id", "u", "cx", "measure", "reset"]


def _make_backend(backend_name: str | None, num_qubits: int):
    """Resolve a target backend.

    - a named fake backend when qiskit-aer / qiskit-ibm-runtime supplies it;
    - "linear" / None -> GenericBackendV2 with a linear coupling map sized
      to the circuit.
    """
    if backend_name and backend_name != "linear":
        try:
            from qiskit.providers.fake_provider import FakeBackendV2
            return FakeBackendV2(backend_name), f"FakeBackendV2({backend_name})"
        except Exception:
            pass
        try:
            from qiskit_ibm_runtime.fake_provider import FakeBackendV2 as IBMFake
            return IBMFake(backend_name), f"IBMFake({backend_name})"
        except Exception:
            pass
        raise ValueError(
            f"unknown backend '{backend_name}'; available presets: 'linear', "
            "or install qiskit-aer / qiskit-ibm-runtime for named fake backends")

    n = max(num_qubits, 2)
    backend = GenericBackendV2(
        num_qubits=n,
        basis_gates=list(_BASIS_GATES),
        coupling_map=[[i, i + 1] for i in range(n - 1)],
    )
    return backend, f"GenericBackendV2(linear,{n}q)"


def coupling_edges(backend_name: str | None, num_qubits: int) -> list[tuple[int, int]] | None:
    """Undirected physical edges of the target, for layout-aware scoring."""
    if not _HAS_QISKIT:
        return None
    try:
        backend, _ = _make_backend(backend_name, num_qubits)
    except Exception:
        return None
    cmap = getattr(backend, "coupling_map", None)
    if cmap is None:
        return None
    try:
        return [(int(a), int(b)) for a, b in cmap.get_edges()]
    except Exception:
        return None


def _identity_layout(qc: "QuantumCircuit", n: int):
    return list(range(n))


def _unpermute(tqc: "QuantumCircuit") -> "QuantumCircuit":
    """Append SWAPs undoing transpile's output qubit permutation.

    transpile() returns a circuit whose logical qubit v sits on physical
    wire final_layout[v]; consumers (QCEC, downstream IR) expect wire v to
    hold logical v, so the inverse permutation is realised explicitly.
    """
    layout = getattr(tqc, "layout", None)
    if layout is None or layout.final_layout is None:
        return tqc
    fv = {qb._index: phys for qb, phys in
          layout.final_layout.get_virtual_bits().items()}
    n = tqc.num_qubits
    if len(fv) != n or sorted(fv.values()) != list(range(n)):
        return tqc
    wire_logical = [0] * n
    for v, p in fv.items():
        wire_logical[p] = v
    for i in range(n):
        if wire_logical[i] == i:
            continue
        k = next(j for j in range(i + 1, n) if wire_logical[j] == i)
        tqc.swap(i, k)
        wire_logical[i], wire_logical[k] = wire_logical[k], wire_logical[i]
    return tqc


def compile_for_backend(ir: CircuitIR, backend_name: str | None = None,
                        optimization_level: int = 3) -> tuple[CircuitIR, dict[str, Any]]:
    """Transpile IR against a backend. Returns (artifact IR, info)."""
    if not _HAS_QISKIT:
        raise RuntimeError("qiskit is not installed")

    backend, label = _make_backend(backend_name, ir.num_qubits)
    qc = ir_to_qiskit(ir)
    orig_clbits = qc.num_clbits
    orig_measures = ir.measurements()

    try:
        tqc = transpile(qc, backend=backend,
                        optimization_level=optimization_level,
                        initial_layout=_identity_layout(qc, qc.num_qubits))
    except Exception:
        tqc = transpile(qc, backend=backend,
                        optimization_level=optimization_level)

    tqc.remove_final_measurements()
    canonical = _unpermute(tqc)

    artifact_unitary = qiskit_to_ir(canonical, name=ir.name)
    artifact = CircuitIR(
        num_qubits=artifact_unitary.num_qubits,
        num_clbits=orig_clbits,
        name=artifact_unitary.name,
        gates=artifact_unitary.gates + [
            Gate("measure", list(g.qubits), clbits=list(g.clbits))
            for g in orig_measures
        ],
        global_phase=artifact_unitary.global_phase,
        meta=dict(artifact_unitary.meta),
    )
    artifact.meta["backend"] = label
    artifact.meta["engine"] = "qiskit.transpile"
    artifact.meta["opt_level"] = optimization_level

    # Verification variant: canonical unitary + measure on every qubit, so
    # QCEC can infer the output permutation.
    verify_qc = canonical.copy()
    deficit = verify_qc.num_qubits - verify_qc.num_clbits
    if deficit > 0:
        verify_qc.add_register(ClassicalRegister(deficit, "vfy"))
    for q in range(verify_qc.num_qubits):
        verify_qc.measure(q, q)
    verify_ir = qiskit_to_ir(verify_qc, name=ir.name)

    info = {
        "backend": label,
        "optimization_level": optimization_level,
        "verify_ir": verify_ir.to_dict(),
    }
    return artifact, info
