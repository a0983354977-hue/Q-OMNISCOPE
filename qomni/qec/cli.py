"""CLI entry for the real QEC workflow: python -m qomni qec ..."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import evidence
from .experiment import (
    SpecValidationError,
    create_experiment_spec,
    load_spec_file,
    validate_spec,
)
from .experiment_resume import ResumeError, resume_experiment, verify_experiment_evidence
from .experiment_runner import run_experiment

EXIT_CODES = {"COMPLETED": 0, "FAILED": 1, "UNSUPPORTED": 2, "INCOMPLETE": 3}


def _summary(report: dict[str, Any]) -> str:
    exp = report.get("experiment") or {}
    lines = [
        f"QEC status: {report.get('status')}",
        f"experiment_id: {exp.get('experiment_id')}",
        f"source_type: {report.get('source_type')}  backend: {report.get('backend')}",
        f"code: distance={exp.get('code_distance')} rounds={exp.get('rounds')} "
        f"detectors={exp.get('detector_count')} observables={exp.get('observable_count')}",
        f"noise: {exp.get('noise_model_id')}",
        f"decoder: {exp.get('decoder_name')} {exp.get('decoder_version')}",
        f"shots: actual={exp.get('actual_shots')} errors={exp.get('actual_errors')}",
        f"logical_error_rate: {exp.get('logical_error_rate')}",
        f"confidence_interval: {exp.get('confidence_interval')} "
        f"({exp.get('statistical_method')}, level={exp.get('confidence_level')})",
        "stages:",
    ]
    for stage in report.get("stages", []):
        detail = stage.get("error_code") or stage.get("message") or ""
        lines.append(f"  [{stage.get('status'):>10}] {stage.get('stage')} {detail}")
    if report.get("failure_reason"):
        lines.append(f"failure_reason: {report['failure_reason']}")
    if report.get("incomplete_reason"):
        lines.append(f"incomplete_reason: {report['incomplete_reason']}")
    if report.get("artifacts"):
        lines.append("artifacts:")
        for name, path in report["artifacts"].items():
            lines.append(f"  {name}: {path}")
    return "\n".join(lines)


def _emit(report: dict[str, Any], as_json: bool) -> int:
    if as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_summary(report))
    return EXIT_CODES.get(str(report.get("status")), 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="qomni qec", description="Q-OMNISCOPE QEC experiment workflow")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run a rotated surface code memory experiment")
    p_run.add_argument("--basis", choices=["x", "z"], default="z")
    p_run.add_argument("--distance", type=int, required=True)
    p_run.add_argument("--rounds", type=int, required=True)
    p_run.add_argument("--p", type=float, required=True, help="circuit-level Pauli error probability")
    p_run.add_argument("--shots", type=int, required=True)
    p_run.add_argument("--max-errors", type=int, default=None)
    p_run.add_argument("--batch-size", type=int, default=64)
    p_run.add_argument("--workers", type=int, default=1)
    p_run.add_argument("--seed", type=int, default=0)
    p_run.add_argument("--experiment-id", default=None)
    p_run.add_argument("--experiment-name", default="rotated_surface_code_memory")
    p_run.add_argument("--out-dir", default=None)
    p_run.add_argument("--latest-report", default=None,
                       help="also write the report JSON to this path (used by Studio)")
    p_run.add_argument("--stop-after-shots", type=int, default=None,
                       help="stop after this many shots and mark the experiment INCOMPLETE")
    p_run.add_argument("--json", action="store_true")

    p_validate = sub.add_parser("validate", help="validate a specification JSON file")
    p_validate.add_argument("--spec", required=True)

    p_resume = sub.add_parser("resume", help="resume an INCOMPLETE experiment directory")
    p_resume.add_argument("--experiment-dir", required=True)
    p_resume.add_argument("--stop-after-shots", type=int, default=None)
    p_resume.add_argument("--latest-report", default=None)
    p_resume.add_argument("--json", action="store_true")

    p_verify = sub.add_parser("verify-evidence", help="verify artifact checksums")
    p_verify.add_argument("--experiment-dir", required=True)
    p_verify.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.command == "validate":
        try:
            spec = load_spec_file(args.spec)
        except SpecValidationError as exc:
            print(json.dumps({"valid": False, "issues": exc.issues}, indent=2))
            return 1
        issues = validate_spec(spec)
        print(json.dumps({"valid": not issues, "issues": issues}, indent=2))
        return 0 if not issues else 1

    if args.command == "run":
        experiment_id = args.experiment_id or (
            f"qec-{args.basis}-d{args.distance}-r{args.rounds}-p{args.p}-s{args.seed}"
        )
        try:
            spec = create_experiment_spec(
                experiment_id=experiment_id,
                experiment_name=args.experiment_name,
                basis=args.basis,
                distance=args.distance,
                rounds=args.rounds,
                p=args.p,
                requested_shots=args.shots,
                maximum_errors=args.max_errors,
                batch_size=args.batch_size,
                worker_count=args.workers,
                random_seed=args.seed,
            )
        except SpecValidationError as exc:
            report = {
                "status": "UNSUPPORTED" if any(i.get("severity") == "unsupported" for i in exc.issues) else "FAILED",
                "failure_reason": {"code": "specification_invalid", "message": str(exc)},
                "issues": exc.issues,
            }
            print(json.dumps(report, indent=2))
            return EXIT_CODES.get(report["status"], 1)
        except Exception as exc:  # noqa: BLE001 - circuit construction failure
            unsupported = bool(getattr(exc, "unsupported", False))
            report = {
                "status": "UNSUPPORTED" if unsupported else "FAILED",
                "failure_reason": {"code": getattr(exc, "code", type(exc).__name__), "message": str(exc)},
            }
            print(json.dumps(report, indent=2))
            return EXIT_CODES.get(report["status"], 1)

        out_dir = Path(args.out_dir) if args.out_dir else Path("out") / "qec" / experiment_id
        report = run_experiment(spec, out_dir=out_dir, stop_after_shots=args.stop_after_shots)
        if args.latest_report:
            latest = Path(args.latest_report)
            latest.parent.mkdir(parents=True, exist_ok=True)
            evidence.write_json(latest, report)
        return _emit(report, args.json)

    if args.command == "resume":
        try:
            report = resume_experiment(args.experiment_dir, stop_after_shots=args.stop_after_shots)
        except ResumeError as exc:
            payload = {
                "status": "FAILED",
                "failure_reason": {"code": exc.code, "message": exc.message},
            }
            print(json.dumps(payload, indent=2))
            return 1
        if args.latest_report:
            latest = Path(args.latest_report)
            latest.parent.mkdir(parents=True, exist_ok=True)
            evidence.write_json(latest, report)
        return _emit(report, args.json)

    if args.command == "verify-evidence":
        result = verify_experiment_evidence(args.experiment_dir)
        print(json.dumps(result, indent=2))
        return 0 if result.get("valid") else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
