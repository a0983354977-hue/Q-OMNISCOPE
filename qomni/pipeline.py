"""v0.2 pipeline - multi-path candidate generation, scoring, verification.

Stages:
  1. load     : .qasm -> Unified IR (own OpenQASM 2.0 front end)
  2. explore  : every engine proposes candidates
                  input        (baseline, always present)
                  pyzx         full_reduce over the unitary part
                  quartz       native rule search, one per cost objective
                  quartz.bin   only when QUARTZ_BIN is a real executable
  3. select   : weighted cost ranking + structural dedup, run by the
                Rust core when its library is built (routing distance
                breaks equal-cost ties); Python is the fallback
  4. compile  : Qiskit transpile of the winner (optional)
  5. verify   : MQT QCEC on the winner; on not_equivalent the next
                ranked candidate is tried, so a bad rewrite can never
                become the reported answer.

QCEC only ever sees the selected candidate, never the whole pool: the
pool is cheap, the proof is not.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__, candidate_manager, ir_validator, rust_core
from .engines import (eqsat_engine, lean_engine, pyzx_engine, qcec_engine,
                      qiskit_engine, quartz_engine, topology_engine, z3_engine)
from .ir import ir_stats, load_qasm_file

if TYPE_CHECKING:
    from .ir import CircuitIR

DEFAULT_ENGINES = ("pyzx", "quartz")
MAX_VERIFY_ATTEMPTS = 3


def _stage(name: str, fn, *args, **kwargs) -> tuple[Any, dict[str, Any]]:
    t0 = time.perf_counter()
    try:
        result = fn(*args, **kwargs)
        return result, {
            "stage": name,
            "status": "ok",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }
    except Exception as exc:  # noqa: BLE001 - stage boundary
        return None, {
            "stage": name,
            "status": "error",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            "error": f"{type(exc).__name__}: {exc}",
        }


def _rec(stage: str, status: str, ms: float = 0.0, **extra) -> dict[str, Any]:
    return {"stage": stage, "status": status, "elapsed_ms": round(ms, 2), **extra}


# ---------------------------------------------------------------------------
# Candidate generation
# ---------------------------------------------------------------------------

def _pyzx_blocker(ir: CircuitIR) -> str | None:
    if not ir.measurements_are_trailing():
        return "measurements are not trailing (ZX graphs are unitary-only)"
    if any(g.name == "reset" for g in ir.gates):
        return "circuit contains reset (not a unitary map)"
    return None


def _with_measurements(unitary: CircuitIR, original: CircuitIR) -> CircuitIR:
    out = unitary.copy()
    out.name = original.name
    out.num_clbits = original.num_clbits
    out.gates = list(unitary.gates) + [g.copy() for g in original.measurements()]
    return out


def _explore(ir: CircuitIR, engines: tuple[str, ...],
             edges: list[tuple[int, int]] | None,
             eqsat_iters: int = 8,
             ) -> tuple[list[tuple[str, str, CircuitIR]], list[dict[str, Any]]]:
    proposals: list[tuple[str, str, CircuitIR]] = [("input", "input", ir)]
    log: list[dict[str, Any]] = []

    def cost_fn(circ: CircuitIR, obj: str) -> float:
        return candidate_manager.score(circ, obj, edges)["cost"]

    if "pyzx" in engines:
        blocker = _pyzx_blocker(ir)
        if blocker:
            log.append(_rec("pyzx", "skipped", 0.0, reason=blocker))
        else:
            reduced, rec = _stage("pyzx", pyzx_engine.reduce_unitary, ir)
            if reduced is None:
                log.append({"stage": "pyzx", "status": "error",
                            "elapsed_ms": rec["elapsed_ms"], "error": rec["error"]})
            else:
                proposals.append(("pyzx/full_reduce", "pyzx.full_reduce",
                                  _with_measurements(reduced, ir)))
                log.append(_rec("pyzx", "ok", rec["elapsed_ms"],
                                detail=f"gates {ir.gate_count()} -> {reduced.gate_count()}"))

    if "quartz" in engines:
        t0 = time.perf_counter()
        try:
            found = quartz_engine.search(ir, cost_fn)
            proposals.extend(found)
            log.append(_rec("quartz", "ok", (time.perf_counter() - t0) * 1000,
                            detail=f"{len(found)} candidate(s) "
                                   f"[{', '.join(quartz_engine.DEFAULT_OBJECTIVES)}]"))
        except Exception as exc:  # noqa: BLE001
            log.append(_rec("quartz", "error", (time.perf_counter() - t0) * 1000,
                            error=f"{type(exc).__name__}: {exc}"))

        t0 = time.perf_counter()
        binary, blocker = quartz_engine.binary_candidates(ir)
        if binary:
            proposals.extend(binary)
            log.append(_rec("quartz.bin", "ok", (time.perf_counter() - t0) * 1000,
                            detail=f"{len(binary)} candidate(s) from {quartz_engine.binary_path()}"))
        else:
            log.append(_rec("quartz.bin", "skipped", 0.0,
                            reason=blocker or "no candidates"))

    if "eqsat" in engines:
        if not eqsat_engine.available():
            log.append(_rec("eqsat", "skipped", 0.0,
                            reason=rust_core.unavailable_reason() or "core not built"))
        else:
            t0 = time.perf_counter()
            try:
                out = eqsat_engine.saturate(ir, iterations=eqsat_iters)
                proposals.append(("eqsat/egglog", "eqsat", out))
                log.append(_rec("eqsat", "ok", (time.perf_counter() - t0) * 1000,
                                detail=f"gates {ir.gate_count()} -> {out.gate_count()}"))
            except Exception as exc:  # noqa: BLE001
                log.append(_rec("eqsat", "error", (time.perf_counter() - t0) * 1000,
                                error=f"{type(exc).__name__}: {exc}"))

    return proposals, log



def _rank_pool(proposals, objective, edges, qubits):
    """Rank proposals, preferring the Rust core.

    Returns `(pool, core)`; `core` records who actually produced the ordering so
    the report never implies Rust ran when it did not.
    """
    python_fallback = lambda reason: (  # noqa: E731 - one expression
        candidate_manager.collect(proposals, objective, edges),
        {"engine": "python", "reason": reason},
    )

    if not rust_core.available():
        return python_fallback(rust_core.unavailable_reason() or "library not built")

    entries: list[tuple[str, str]] = []
    owners: list[int] = []
    for index, (label, _engine, circ) in enumerate(proposals):
        try:
            # expand=False keeps the core's counts identical to ir_stats
            entries.append((f"#{index}", circ.to_qasm(expand=False)))
        except Exception as exc:  # noqa: BLE001 - fall back, never lose the pool
            return python_fallback(f"qasm export failed for {label}: {exc}")
        owners.append(index)

    try:
        data = rust_core.rank(entries, objective=objective, edges=edges, qubits=qubits)
    except Exception as exc:  # noqa: BLE001 - stage boundary
        return python_fallback(f"{type(exc).__name__}: {exc}")

    pool: list[candidate_manager.Candidate] = []
    for item in data.get("candidates", []):
        if item.get("error"):
            continue
        label, engine, circ = proposals[owners[int(str(item["label"]).lstrip("#"))]]
        stats = {
            "gates": item["gates"],
            "single_qubit": item["single_qubit"],
            "two_qubit": item["two_qubit"],
            "t_count": item["t_count"],
            # The core reports explicit SWAPs and unrouted gates apart; the cost
            # model (and the report) add them, exactly like the Python scorer.
            "swaps": item["swaps"] + item["nonlocal"],
            "measurements": item["measurements"],
            "depth": item["depth"],
            "nonlocal": item["nonlocal"],
            "routing": item["routing"],
            "qubits": circ.num_qubits,
            "clbits": circ.num_clbits,
        }
        pool.append(candidate_manager.Candidate(
            label, engine, circ, float(item["cost"]), stats, str(item["hash"])))

    core = {
        "engine": "rust",
        "version": data.get("core"),
        "threads": data.get("threads"),
        "library": str(rust_core.library_path()),
    }
    return pool, core


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def run_pipeline(
    input_path: str,
    *,
    backend: str | None = None,
    optimization_level: int = 3,
    verify: bool = True,
    verify_timeout: float | None = None,
    out_dir: str | None = None,
    objective: str = "balanced",
    engines: tuple[str, ...] = DEFAULT_ENGINES,
    eqsat_iters: int = 8,
    solver: str | None = None,
    solver_constraints: dict[str, float] | None = None,
    topology: bool = False,
    lean: bool = False,
) -> dict[str, Any]:
    try:
        source = Path(input_path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        source = ""
    if source and re.search(r"\bOPENQASM\s+3(?:\.0)?\s*;", source, re.IGNORECASE):
        from .qasm3_subset import run_pipeline as run_qasm3_pipeline
        return run_qasm3_pipeline(
            input_path,
            out_dir=out_dir,
            objective=objective,
            verify_timeout=verify_timeout,
        )

    stages: list[dict[str, Any]] = []
    artifacts: dict[str, str] = {}

    # ---- 1. LOAD -------------------------------------------------------
    ir, rec = _stage("load", load_qasm_file, input_path)
    stages.append(rec)
    if ir is None:
        return _report(input_path, stages, None, artifacts, "load_failed",
                       objective=objective)

    # The front end already rejects malformed input, but engines are a second
    # source of IR. Validate the parsed circuit so a parser gap surfaces here
    # rather than inside a rewrite.
    input_validation = ir_validator.validate(ir)
    rec["ir_validation"] = input_validation.summary()
    if not input_validation.ok:
        stages.append(_rec("validate", "error",
                           detail="; ".join(d.message
                                            for d in input_validation.errors)))
        report = _report(input_path, stages, None, artifacts, "invalid_ir",
                         objective=objective)
        report["ir_validation"] = input_validation.to_dict()
        return report
    if input_validation.warnings:
        stages.append(_rec("validate", "ok",
                           detail=f"{len(input_validation.warnings)} warning(s)",
                           validation=input_validation.to_dict()))

    original = ir
    original_stats = ir_stats(ir)
    artifacts["input_ir"] = _dump_json(ir.to_dict(), out_dir, "01_input.ir.json")

    # ---- 2. EXPLORE ----------------------------------------------------
    edges = qiskit_engine.coupling_edges(backend, ir.num_qubits) \
        if qiskit_engine.available() else None
    t0 = time.perf_counter()
    proposals, engine_log = _explore(ir, engines, edges, eqsat_iters)
    pool, core = _rank_pool(proposals, objective, edges, original.num_qubits)
    stages.append(_rec("explore", "ok", (time.perf_counter() - t0) * 1000,
                       detail=f"{len(pool)} unique candidate(s) from "
                              f"{len({p[1] for p in proposals})} engine(s), "
                              f"ranked by {core['engine']}",
                       core=core["engine"], engines=engine_log))
    artifacts["candidates"] = _dump_json(
        {"objective": objective,
         "weights": candidate_manager.WEIGHTS[objective],
         "core": core,
         # Candidates are merged by semantic key; the structural hash is kept
         # so a reviewer can see which representations were folded together.
         "dedup": "semantic_key",
         "identity_scope": "dedup_heuristic_only",
         "proposed": len(proposals),
         "kept": len(pool),
         "pool": [c.brief() for c in pool]}, out_dir, "02_candidates.json")

    if not pool:
        return _report(input_path, stages, None, artifacts, "no_candidates",
                       objective=objective, original_stats=original_stats, core=core)

    # ---- 3. SELECT -----------------------------------------------------
    solver_report: dict[str, Any] | None = None
    if solver == "z3" and z3_engine.available() and pool:
        t0 = time.perf_counter()
        solver_report = z3_engine.solve(
            pool, constraints=solver_constraints, objective=objective)
        solver_report["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        if solver_report.get("status") == "sat" and solver_report.get("index") is not None:
            pick = pool.pop(solver_report["index"])
            pool.insert(0, pick)
    elif solver == "z3":
        solver_report = {"status": "skipped",
                         "detail": "z3-solver not installed"}

    chosen = candidate_manager.best(pool)
    assert chosen is not None
    select_detail = (f"{chosen.label} "
                     f"(cost {chosen.cost:.2f}, {chosen.stats['gates']} gates, "
                     f"{chosen.stats['t_count']} T, depth {chosen.stats['depth']}, "
                     f"routing {chosen.stats.get('routing', 0)})")
    if solver_report is not None:
        select_detail += f" [solver={solver_report.get('status')}]"
    stages.append(_rec("select", "ok", detail=select_detail))
    artifacts["selected_ir"] = _dump_json(chosen.ir.to_dict(), out_dir,
                                          "02_selected.ir.json")
    try:
        artifacts["selected_qasm"] = _dump_text(chosen.ir.to_qasm(), out_dir,
                                                "02_selected.qasm")
    except Exception as exc:  # noqa: BLE001 - export cannot fail the run
        artifacts["selected_qasm_error"] = str(exc)

    # ---- 4/5. COMPILE + VERIFY (winner first, real fallback chain) -----
    #
    # Three independent outcomes are tracked from here on:
    #   optimization_status  did the optimizer produce a usable circuit?
    #   verification_status  was equivalence actually proved?
    #   candidate_acceptance which circuit is the reported answer?
    # They must never be collapsed into one field: an optimizer that finishes
    # is not a proof, and a missing verifier is not a pass.
    verification: dict[str, Any] = qcec_engine.not_requested()
    attempts: list[dict[str, Any]] = []
    final_ir = chosen.ir
    final_candidate = chosen
    acceptance = "rejected"
    verified_candidate = None
    compile_status: dict[str, Any] = _rec("compile", "skipped",
                                          reason="qiskit not installed")
    # The transpile path strips and re-attaches measurements and relies on
    # a final-output permutation fix-up. That canonicalization is only
    # sound for plain unitary tails: interleaved measurements would move
    # classical bits in time, and mid-circuit resets act on wires whose
    # logical label is only known at that point of the schedule.
    can_compile = qiskit_engine.available()
    if can_compile and not original.measurements_are_trailing():
        can_compile = False
        compile_status = _rec("compile", "skipped",
                               reason="interleaved measurement: transpile would "
                                      "reorder classical bits")
    if can_compile and any(g.name == "reset" for g in original.gates):
        can_compile = False
        compile_status = _rec("compile", "skipped",
                               reason="mid-circuit reset: transpile permutation "
                                      "fix-up cannot canonicalize wall ops")

    limit = MAX_VERIFY_ATTEMPTS if verify else 1
    for cand in pool[:limit]:
        # Name the probe after its candidate so the verdict reads
        # "input vs quartz/rule_search[gate]" instead of twice the path.
        current = cand.ir.copy()
        current.name = cand.label
        info: dict[str, Any] = {}
        if can_compile:
            t0 = time.perf_counter()
            try:
                current, info = qiskit_engine.compile_for_backend(
                    current, backend_name=backend,
                    optimization_level=optimization_level)
                compile_status = _rec("compile", "ok",
                                      (time.perf_counter() - t0) * 1000,
                                      detail=f"backend={info.get('backend')}")
            except Exception as exc:  # noqa: BLE001
                compile_status = _rec("compile", "error",
                                      (time.perf_counter() - t0) * 1000,
                                      error=f"{type(exc).__name__}: {exc}")

        if verify:
            t0 = time.perf_counter()
            verdict = qcec_engine.verify_equivalent(
                original, current,
                after_verify_ir=info.get("verify_ir"),
                optimization_level=optimization_level,
                timeout_s=verify_timeout)
            verdict["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        else:
            verdict = qcec_engine.not_requested()

        attempts.append({
            "candidate": cand.label,
            "gates": ir_stats(current)["gates"],
            "verdict": verdict.get("status"),
            "reason_code": verdict.get("reason_code"),
            "equivalence": verdict.get("equivalence"),
        })
        verification = verdict
        status = verdict.get("status")

        # Only a proof may replace the input. `not_equivalent` is a valid
        # counterexample: reject this candidate and try the next one.
        # Anything inconclusive (unknown/timeout/error/skipped) is recorded
        # and the search continues -- it is never a licence to accept.
        if status == "verified":
            verified_candidate = cand
            final_ir, final_candidate = current, cand
            acceptance = "accepted"
            break
        if status == "not_equivalent":
            continue
        if not verify:
            # Verification was switched off: there is no proof to be had, so
            # the original circuit stays the answer and the candidate is
            # reported but not accepted.
            break
        continue

    if verified_candidate is None:
        # No candidate was proved equivalent. Keep the input circuit and say
        # so, instead of shipping the cheapest unproved rewrite.
        final_ir, final_candidate = original, None
        acceptance = "fallback_original"

    if acceptance == "accepted":
        verification_status = "verified"
    elif not verify:
        verification_status = "not_requested"
    elif verification.get("status") == "not_equivalent":
        verification_status = "failed"
    else:
        verification_status = "unverified"

    # `after` describes the optimizer's own output (pre-transpile); the
    # backend basis expansion is reported separately so a real gate-count
    # win is not hidden by transpiler unrolling. When nothing was proved we
    # fell back to the input, so both sides describe the input.
    final_stats = ir_stats(final_candidate.ir if final_candidate else original)
    compiled_stats = ir_stats(final_ir)
    stages.append(compile_status)
    stages.append(_rec("verify", verification["status"],
                       verification.get("elapsed_ms", 0.0),
                       detail=verification.get("detail"),
                       reason_code=verification.get("reason_code")))
    if len(attempts) > 1:
        verification["attempts"] = attempts
    if attempts:
        verification["selected_candidate"] = (
            final_candidate.label if final_candidate else "input")

    artifacts["compiled_ir"] = _dump_json(final_ir.to_dict(), out_dir,
                                          "03_compiled.ir.json")
    try:
        artifacts["compiled_qasm"] = _dump_text(final_ir.to_qasm(), out_dir,
                                                "03_compiled.qasm")
    except Exception as exc:  # noqa: BLE001
        artifacts["compiled_qasm_error"] = str(exc)

    lean_report: dict[str, Any] | None = None
    if lean:
        t0 = time.perf_counter()
        lean_report = lean_engine.check()
        lean_report["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        stages.append(_rec("lean.proof", lean_report["status"],
                           lean_report["elapsed_ms"],
                           detail=f"{lean_report.get('theorems', '?')} theorems"))

    # `status` keeps its historical meaning (did the run produce a proven
    # answer?) and is never used as a stand-in for verification.
    #   verified        -> ok
    #   not_requested   -> ok        (the user explicitly asked for no proof)
    #   failed          -> verification_failed
    #   unverified      -> unverified (no evidence either way: a dependency is
    #                                 missing, the solver was inconclusive or it
    #                                 timed out; the input is what we report)
    #
    # `unverified` is deliberately not `ok`: a caller that gates on the exit
    # code must not mistake "we could not check" for "we checked and it is
    # fine". It is also not `verification_failed`: no counterexample exists.
    if verification_status == "failed":
        status = "verification_failed"
    elif verification_status == "unverified":
        status = "unverified"
    else:
        status = "ok"

    report = _report(input_path, stages, final_ir, artifacts, status,
                   objective=objective, original_stats=original_stats,
                   final_stats=final_stats, compiled_stats=compiled_stats,
                   verification=verification, pool=pool, chosen=final_candidate,
                   core=core,
                   optimization_status="completed",
                   verification_status=verification_status,
                   candidate_acceptance=acceptance)
    if solver_report is not None:
        report["solver"] = solver_report
    if lean_report is not None:
        report["lean"] = lean_report
    if topology and topology_engine.available() and final_ir is not None:
        t0 = time.perf_counter()
        try:
            report["topology"] = topology_engine.compare(original, final_ir)
            report["topology"]["elapsed_ms"] = round(
                (time.perf_counter() - t0) * 1000, 2)
        except Exception as exc:  # noqa: BLE001
            report["topology"] = {"status": "error",
                                  "error": f"{type(exc).__name__}: {exc}"}
    return report


def _report(input_path, stages, final_ir, artifacts, status,
            objective: str = "balanced", original_stats=None,
            final_stats=None, compiled_stats=None, verification=None,
            pool=None, chosen=None, core=None,
            optimization_status: str | None = None,
            verification_status: str | None = None,
            candidate_acceptance: str | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {
        "tool": "qomni",
        "version": __version__,
        "status": status,
        "input": input_path,
        "objective": objective,
        "stages": stages,
        "artifacts": artifacts,
    }
    if optimization_status is not None:
        report["optimization_status"] = optimization_status
    if verification_status is not None:
        report["verification_status"] = verification_status
    if candidate_acceptance is not None:
        report["candidate_acceptance"] = candidate_acceptance
    if core is not None:
        report["core"] = core
    if pool is not None:
        report["candidates"] = [c.brief() for c in pool]
    if chosen is not None:
        report["selected"] = chosen.label
    elif pool is not None:
        # Nothing was proved: the answer is the untouched input.
        report["selected"] = "input"
    if original_stats and final_stats:
        before, after = original_stats["gates"], final_stats["gates"]
        report["metrics"] = {
            "gates_before": before,
            "gates_after": after,
            "gate_reduction_pct": round((1 - after / before) * 100, 2) if before else 0.0,
            "t_count_before": original_stats["t_count"],
            "t_count_after": final_stats["t_count"],
            "depth_before": original_stats["depth"],
            "depth_after": final_stats["depth"],
            "two_qubit_before": original_stats["two_qubit"],
            "two_qubit_after": final_stats["two_qubit"],
            "before": original_stats,
            "after": final_stats,
        }
        if compiled_stats:
            report["metrics"]["compiled"] = compiled_stats
    if verification is not None:
        report["verification"] = verification
    if final_ir is not None:
        report["output_ir"] = final_ir.to_dict()
    return report


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _dump_json(obj: Any, out_dir: str | None, filename: str) -> str | None:
    if not out_dir:
        return None
    path = Path(out_dir)
    path.mkdir(parents=True, exist_ok=True)
    target = path / filename
    target.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    return str(target)


def _dump_text(text: str, out_dir: str | None, filename: str) -> str | None:
    if not out_dir:
        return None
    path = Path(out_dir)
    path.mkdir(parents=True, exist_ok=True)
    target = path / filename
    target.write_text(text, encoding="utf-8")
    return str(target)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="qomni")
    sub = parser.add_subparsers(dest="command", required=True)

    p_opt = sub.add_parser("optimize", help="run the v0.2 pipeline")
    p_opt.add_argument("input", help="input .qasm file")
    p_opt.add_argument("--backend", default=None,
                       help="Qiskit fake backend name (e.g. FakeSherbrooke)")
    p_opt.add_argument("--opt-level", type=int, default=3,
                       help="Qiskit optimization level 0-3")
    p_opt.add_argument("--objective", default="balanced",
                       choices=list(candidate_manager.OBJECTIVES),
                       help="cost model used to rank candidates")
    p_opt.add_argument("--engines", default=",".join(DEFAULT_ENGINES),
                       help="comma separated candidate engines "
                            "(default: pyzx,quartz)")
    p_opt.add_argument("--eqsat-iters", type=int, default=8,
                       help="egglog saturation iterations per segment")
    p_opt.add_argument("--solver", choices=["z3"], default=None,
                       help="SMT constraint solver for candidate selection")
    p_opt.add_argument("--max-t", type=float, default=None)
    p_opt.add_argument("--max-depth", type=float, default=None)
    p_opt.add_argument("--max-gates", type=float, default=None)
    p_opt.add_argument("--max-two-qubit", type=float, default=None)
    p_opt.add_argument("--max-swaps", type=float, default=None)
    p_opt.add_argument("--topology", action="store_true",
                       help="GUDHI persistent-homology analysis of input vs output")
    p_opt.add_argument("--lean", action="store_true",
                       help="Lean 4 kernel check of the gate-identity library")
    p_opt.add_argument("--verify-timeout", type=float, default=None,
                       metavar="SECONDS",
                       help="per-attempt QCEC timeout (0 disables)")
    p_opt.add_argument("--no-verify", action="store_true",
                       help="skip the QCEC equivalence check; without a proof "
                            "the input circuit is reported unchanged "
                            "(exit code 0)")
    p_opt.add_argument("--out-dir", default=None,
                       help="directory for IR/QASM/JSON artifacts")
    p_opt.add_argument("--json", action="store_true",
                       help="print the full JSON report (default: summary)")

    args = parser.parse_args(argv)

    if args.command == "optimize":
        engines = tuple(e.strip() for e in args.engines.split(",") if e.strip())
        unknown = set(engines) - {"pyzx", "quartz", "eqsat", "input"}
        if unknown:
            parser.error(f"unknown engine(s): {', '.join(sorted(unknown))}")
        solver_constraints = {
            k: v for k, v in {
                "max_t": args.max_t, "max_depth": args.max_depth,
                "max_gates": args.max_gates,
                "max_two_qubit": args.max_two_qubit,
                "max_swaps": args.max_swaps,
            }.items() if v is not None
        }
        report = run_pipeline(
            args.input,
            backend=args.backend,
            optimization_level=args.opt_level,
            verify=not args.no_verify,
            verify_timeout=(args.verify_timeout or None),
            out_dir=args.out_dir,
            objective=args.objective,
            engines=engines,
            eqsat_iters=args.eqsat_iters,
            solver=args.solver,
            solver_constraints=solver_constraints or None,
            topology=args.topology,
            lean=args.lean,
        )
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(_human_summary(report))
        # Exit codes: 0 proven or explicitly unproven; 1 a counterexample was
        # found; 3 verification could not reach a conclusion.
        return {"ok": 0, "partial": 0,
                "verification_failed": 1,
                "unverified": 3}.get(report["status"], 1)

    return 2


def _core_line(report: dict[str, Any]) -> str:
    core = report.get("core") or {}
    if core.get("engine") == "rust":
        return f"rust ({core.get('version')}, {core.get('threads')} threads)"
    reason = core.get("reason")
    return f"python (fallback: {reason})" if reason else "python"


def _human_summary(report: dict[str, Any]) -> str:
    lines = [
        f"qomni v{report['version']} - {report['status']}",
        f"input: {report['input']}",
        f"objective: {report.get('objective', 'balanced')}",
        f"core: {_core_line(report)}",
    ]
    opt = report.get("optimization_status")
    ver = report.get("verification_status")
    acc = report.get("candidate_acceptance")
    if opt or ver or acc:
        lines.append(
            "state: "
            f"optimization={opt or '?'} "
            f"verification={ver or '?'} "
            f"acceptance={acc or '?'}")
        if ver == "unverified":
            reason = (report.get("verification") or {}).get("reason_code")
            lines.append(
                "note: equivalence was NOT proved"
                f"{f' ({reason})' if reason else ''}")
    lines += ["", "stages:"]
    for s in report["stages"]:
        detail = s.get("detail") or s.get("reason") or s.get("error") or ""
        lines.append(f"  [{s['status']:>7}] {s['stage']:<8} "
                     f"{s.get('elapsed_ms', 0):>8.2f} ms  {detail}")
        for e in s.get("engines", []):
            sub = e.get("detail") or e.get("reason") or e.get("error") or ""
            lines.append(f"            . {e['stage']:<10} {e['status']:<8} {sub}")

    if "candidates" in report:
        lines += ["", "candidates (cost ascending):"]
        for c in report["candidates"]:
            mark = "*" if c["label"] == report.get("selected") else " "
            lines.append(
                f" {mark} {c['label']:<28} cost={c['cost']:>8.2f} "
                f"gates={c['gates']:>4} T={c['t_count']:>3} "
                f"depth={c['depth']:>3} 2q={c['two_qubit']:>3} "
                f"route={c.get('routing', 0):>3}")

    if "candidates" in report and report.get("candidate_acceptance") == "fallback_original":
        lines += ["", "note: no candidate was proved equivalent; "
                          "the input circuit is the reported answer"]
    if report.get("status") == "partial" and not report.get("candidates"):
        lines += ["", "note: static regions were proved; symbolic parameters and "
                          "dynamic control flow were preserved but not included "
                          "in that proof"]

    if "metrics" in report:
        m = report["metrics"]
        lines += [
            "",
            "metrics:",
            f"  gates:     {m['gates_before']} -> {m['gates_after']} "
            f"({m['gate_reduction_pct']:+.2f}%)",
        ]
        # A metric that could not be measured is reported as such, never as 0.
        for label, before_key, after_key in (
                ("T-count", "t_count_before", "t_count_after"),
                ("depth", "depth_before", "depth_after"),
                ("two-qubit", "two_qubit_before", "two_qubit_after")):
            before, after = m.get(before_key), m.get(after_key)
            if before is None or after is None:
                lines.append(f"  {label + ':':<10} unavailable")
            else:
                lines.append(f"  {label + ':':<10} {before} -> {after}")
        if "compiled" in m:
            c = m["compiled"]
            lines.append(f"  compiled:  {c['gates']} gates, depth {c['depth']} "
                         f"(backend basis; transpile may expand gates)")
    if "verification" in report:
        v = report["verification"]
        reason = v.get("reason_code")
        suffix = f", {reason}" if reason else ""
        lines.append(f"verification: {v['status']} ({v['method']}{suffix})")
        if v.get("equivalence"):
            lines.append(f"  verdict: {v['equivalence']}")
        for a in v.get("attempts", [])[1:]:
            rc = a.get("reason_code") or ""
            lines.append(f"  retried: {a['candidate']} -> {a['verdict']}"
                         f"{f' ({rc})' if rc else ''}")
    for k, v in report.get("artifacts", {}).items():
        if v:
            lines.append(f"artifact {k}: {v}")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
