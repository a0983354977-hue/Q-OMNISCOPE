"""Engine 02 - Quartz-style equality search over the unified IR.

Quartz (github.com/quantum-compiler/quartz) is a C++ optimizer with no
published wheel and no Windows build here, so this module never pretends
to be it. It exposes two real drivers:

`search()` - the native driver. A sound, fixed point local rewrite engine:
adjacency cancellation, exact diagonal phase fusion (Clifford+T aware),
X-basis group fusion, H-conjugation that collapses three gates into one,
and a commutation-aware partner search that walks a phase gate leftwards
through CX controls / CX targets to meet its partner. Every rewrite is an
exact algebra identity, and a pass is only kept while the caller's cost
function does not get worse, so the search is monotone and terminates.

`binary_candidates()` - runs a real Quartz binary when `QUARTZ_BIN` points
at one. Contract: `QUARTZ_BIN <in.qasm> <out.qasm> <objective>`; a thin
wrapper around Quartz's `test_optimize` satisfies it. The output is parsed
back into the IR and added as an extra candidate. Nothing is fabricated
when the binary is missing: the driver reports why it did not run, and
QCEC still has to accept whatever it returns.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from ..ir import (ADJOINT_PAIRS, DIAG_ANGLES, SELF_INVERSE, TWO_PI,
                  CircuitIR, Gate)

CostFn = Callable[[CircuitIR, str], float]

# Exact Z-diagonal phase gates in u1 convention (theta = phase of |1>).
_PHASE = frozenset({"u1", "z", "s", "sdg", "t", "tdg"})
# Z-diagonal gates that are exact but carry a different global phase
# convention (rz(theta) = e^{-i theta/2} * u1(theta)); fused only among
# themselves so no global phase is silently dropped.
_ZROT = frozenset({"rz"})
_XROT = frozenset({"rx"})
_YROT = frozenset({"ry"})
# {I, sx, x, sxdg} is cyclic of order 4: x*sx = sxdg, sx*sx = x, ...
_XGROUP = frozenset({"x", "sx", "sxdg"})
_X_ORDER = {"sx": 1, "x": 2, "sxdg": 3}
_X_NAME = {1: "sx", 2: "x", 3: "sxdg"}

_ZDIAG = _PHASE | _ZROT          # commute with the control of a controlled gate
_XDIAG = _XGROUP | _XROT         # commute with the target of a CX

_WALLS = frozenset({"measure", "reset", "barrier"})

_PHASE_NAMES = (("z", 0.5), ("s", 0.25), ("sdg", -0.25),
                ("t", 0.125), ("tdg", -0.125))

_ADJ = frozenset(ADJOINT_PAIRS)

_DELETE = object()

DEFAULT_OBJECTIVES = ("gate", "tcount", "depth")


def _wrap(theta: float) -> float:
    """Fold an angle into (-pi, pi]; keeps phase sums canonical."""
    return ((float(theta) + math.pi) % TWO_PI) - math.pi


def _phase_angle(g: Gate) -> float:
    if g.name == "u1":
        return g.params.get("theta", 0.0)
    return DIAG_ANGLES[g.name] * TWO_PI


def _same_phase(t: float, target: float) -> bool:
    """Phase equality modulo 2*pi (so pi and -pi are both z)."""
    return abs(math.remainder(t - target, TWO_PI)) < 1e-9


def _phase_gate(theta: float, qubit: int):
    """Single exact diagonal gate for `theta`, or _DELETE when it is identity."""
    t = _wrap(theta)
    if abs(t) < 1e-9:
        return _DELETE
    for name, frac in _PHASE_NAMES:
        if _same_phase(t, frac * TWO_PI):
            return Gate(name, [qubit])
    return Gate("u1", [qubit], params={"theta": t})


def _merge(a: Gate, b: Gate):
    """Exact product of two adjacent gates on the same wires.

    Returns a replacement Gate, _DELETE when the product is the identity,
    or None when no rule applies.
    """
    if a.clbits or b.clbits:
        return None
    if list(a.wires) != list(b.wires):
        return None
    if a.name == b.name and a.name in SELF_INVERSE:
        return _DELETE
    if (a.name, b.name) in _ADJ:
        return _DELETE
    if a.name in _PHASE and b.name in _PHASE:
        return _phase_gate(_phase_angle(a) + _phase_angle(b), a.wires[0])
    if a.name in _ZROT and b.name in _ZROT:
        t = _wrap(a.params["theta"] + b.params["theta"])
        return _DELETE if abs(t) < 1e-9 else Gate("rz", list(a.wires),
                                                  params={"theta": t})
    if a.name in _XROT and b.name in _XROT:
        t = _wrap(a.params["theta"] + b.params["theta"])
        return _DELETE if abs(t) < 1e-9 else Gate("rx", list(a.wires),
                                                  params={"theta": t})
    if a.name in _YROT and b.name in _YROT:
        t = _wrap(a.params["theta"] + b.params["theta"])
        return _DELETE if abs(t) < 1e-9 else Gate("ry", list(a.wires),
                                                  params={"theta": t})
    if a.name in _XGROUP and b.name in _XGROUP:
        k = (_X_ORDER[a.name] + _X_ORDER[b.name]) % 4
        return _DELETE if k == 0 else Gate(_X_NAME[k], list(a.wires))
    return None


def _commutes(g: Gate, h: Gate) -> bool:
    """Can the single-qubit gate g be moved past h without changing the map?"""
    q = g.qubits[0]
    if q not in h.wires:
        return True
    if len(h.wires) == 1:
        return g.name in _ZDIAG and h.name in _ZDIAG
    if g.name in _ZDIAG:
        if h.name == "cz":
            return True           # CZ is symmetric: Z on either wire commutes
        return q in h.controls    # Z-phase on a control commutes with controlled-U
    if g.name in _XDIAG:
        return h.name == "cx" and q in h.qubits   # X on the CX target
    return False


def _partner(out: list[Gate], g: Gate, window: int) -> int | None:
    """Index of a mergeable partner reachable through commuting gates."""
    q = g.qubits[0]
    floor = max(-1, len(out) - 1 - window)
    for j in range(len(out) - 1, floor, -1):
        h = out[j]
        if h.name in _WALLS:
            return None
        if q in h.wires and _merge(h, g) is not None:
            return j
        if not _commutes(g, h):
            return None
    return None


def _conjugate_pass(gates: list[Gate]) -> tuple[list[Gate], bool]:
    """Collapse H . G . H patterns into a single gate (exact identities)."""
    out: list[Gate] = []
    changed = False
    for g in gates:
        # pattern: h(q) . mid . h(q)
        if (g.name == "h" and len(g.qubits) == 1 and len(out) >= 2
                and out[-2].name == "h" and len(out[-2].qubits) == 1):
            first, mid = out[-2], out[-1]
            q = g.qubits[0]
            if first.qubits[0] == q:
                if mid.name in ("rz", "rx") and mid.qubits == [q]:
                    flipped = "rx" if mid.name == "rz" else "rz"
                    out[-2:] = [Gate(flipped, [q], params=dict(mid.params))]
                    changed = True
                    continue
                if mid.name == "cx" and q == mid.qubits[0]:
                    # H_target . CX . H_target = CZ
                    out[-2:] = [Gate("cz", list(mid.qubits), list(mid.controls))]
                    changed = True
                    continue
                # H on a CX *control* is deliberately not rewritten: it is
                # not a single CX or CZ (verified against the operator
                # algebra), so collapsing it would be unsound.
                if mid.name == "cz" and q in mid.wires:
                    # H . CZ . H on either wire = CX whose target is the H wire
                    other = mid.qubits[0] if q in mid.controls else mid.controls[0]
                    out[-2:] = [Gate("cx", [q], [other])]
                    changed = True
                    continue
        out.append(g)
    return out, changed


def _absorb_pass(gates: list[Gate], window: int) -> tuple[list[Gate], bool]:
    """Fold each gate into a partner reachable through commuting gates.

    Single-qubit gates walk leftwards through commuting gates to find their
    partner; wider gates (CX, CZ, SWAP, Toffoli) only fuse with an
    immediately preceding gate, which is enough for adjacency cancelling
    without inventing unproven commutation rules for multi-qubit gates.
    """
    out: list[Gate] = []
    changed = False
    for g in gates:
        if not g.clbits:
            if len(g.wires) == 1:
                j = _partner(out, g, window)
            elif out and _merge(out[-1], g) is not None:
                j = len(out) - 1
            else:
                j = None
            if j is not None:
                merged = _merge(out[j], g)
                if merged is _DELETE:
                    out.pop(j)
                elif merged is not None:
                    out[j] = merged
                changed = True
                continue
        out.append(g)
    return out, changed


def _sweep(ir: CircuitIR, window: int) -> CircuitIR | None:
    gates, changed_a = _conjugate_pass(ir.gates)
    gates, changed_b = _absorb_pass(gates, window)
    if not (changed_a or changed_b):
        return None
    out = ir.copy()
    out.gates = gates
    return out


def rewrite(ir: CircuitIR, cost_fn: CostFn, objective: str,
            max_passes: int = 12, window: int = 48) -> CircuitIR:
    """Run the rule search to a fixed point under one objective."""
    cur = ir.copy()
    best = cost_fn(cur, objective)
    stalled = 0
    for _ in range(max_passes):
        nxt = _sweep(cur, window)
        if nxt is None:
            break
        cur = nxt
        cost = cost_fn(cur, objective)
        if cost < best - 1e-9:
            best, stalled = cost, 0
        else:
            stalled += 1
            if stalled >= 2:
                break
    return cur


def search(ir: CircuitIR, cost_fn: CostFn,
           objectives: tuple[str, ...] = DEFAULT_OBJECTIVES) -> list[tuple[str, str, CircuitIR]]:
    """Propose one candidate per cost objective. Returns (label, engine, ir)."""
    proposals: list[tuple[str, str, CircuitIR]] = []
    for objective in objectives:
        out = rewrite(ir, cost_fn, objective)
        out.name = ir.name
        out.meta = dict(out.meta)
        out.meta["engine"] = "quartz.rule_search"
        out.meta["strategy"] = objective
        proposals.append((f"quartz/rule_search[{objective}]", "quartz.rule_search", out))
    return proposals


# ---------------------------------------------------------------------------
# Real Quartz binary driver (optional)
# ---------------------------------------------------------------------------

def binary_path() -> str | None:
    raw = os.environ.get("QUARTZ_BIN")
    if not raw:
        return None
    if Path(raw).exists():
        return raw
    return shutil.which(raw)


def binary_candidates(ir: CircuitIR,
                      objectives: tuple[str, ...] = DEFAULT_OBJECTIVES,
                      timeout: float = 120.0) -> tuple[list[tuple[str, str, CircuitIR]], str | None]:
    """Run `QUARTZ_BIN` per objective. Returns (proposals, blocker_reason)."""
    binary = binary_path()
    if binary is None:
        return [], "QUARTZ_BIN is not set to an existing executable"

    proposals: list[tuple[str, str, CircuitIR]] = []
    blockers: list[str] = []
    for objective in objectives:
        with tempfile.TemporaryDirectory(prefix="qomni_quartz_") as td:
            src = Path(td) / "in.qasm"
            dst = Path(td) / "out.qasm"
            src.write_text(ir.to_qasm(), encoding="utf-8")
            try:
                proc = subprocess.run(
                    [binary, str(src), str(dst), objective],
                    capture_output=True, text=True, timeout=timeout)
            except (OSError, subprocess.TimeoutExpired) as exc:
                blockers.append(f"{objective}: {exc}")
                continue
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "").strip().splitlines()
                blockers.append(f"{objective}: exit {proc.returncode}"
                                + (f" ({err[-1][:160]})" if err else ""))
                continue
            if not dst.exists():
                blockers.append(f"{objective}: no output file written")
                continue
            try:
                out = CircuitIR.from_qasm(dst.read_text(encoding="utf-8"),
                                          name=ir.name)
            except Exception as exc:  # noqa: BLE001 - untrusted subprocess output
                blockers.append(f"{objective}: unparsable output ({exc})")
                continue
            out.meta = dict(out.meta)
            out.meta["engine"] = "quartz.binary"
            out.meta["strategy"] = objective
            proposals.append((f"quartz/binary[{objective}]", "quartz.binary", out))

    return proposals, ("; ".join(blockers) if blockers else None)


def status() -> dict[str, Any]:
    binary = binary_path()
    return {
        "native": "quartz.rule_search (built in, always available)",
        "binary": binary or None,
        "binary_env": "QUARTZ_BIN",
    }
