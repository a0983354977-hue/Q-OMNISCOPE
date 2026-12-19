"""Phase 6/8: QEC pipeline orchestration with structured stages and evidence.

Order: specification -> validation -> Stim circuit -> DEM -> PyMatching ->
Stim direct verification sampling -> Sinter batch sampling -> statistics ->
evidence report. A failed stage stops all dependent stages.
"""

from __future__ import annotations

import copy
import csv
import time
from pathlib import Path
from typing import Any

from . import (
    circuit_validator,
    dem_artifact,
    dem_engine,
    dem_validator,
    decoder_engine,
    evidence,
    experiment,
    sampling_engine,
    statistics,
    stim_builder,
    stim_engine,
)

ARTIFACT_NAMES = [
    "experiment.json",
    "configuration.json",
    "circuit.stim",
    "circuit.dem",
    "sampling.csv",
    "sinter_resume.csv",
    "report.json",
    "execution.log",
    "dependency_versions.json",
]

VERIFICATION_SHOT_CAP = 256
CONFIDENCE_LEVEL = 0.95


class _StageFailure(Exception):
    def __init__(self, code: str, message: str, *, unsupported: bool = False):
        self.code = code
        self.message = message
        self.unsupported = unsupported
        super().__init__(message)


def _run_stage(stages: list[dict[str, Any]], name: str, fn) -> Any:
    t0 = time.perf_counter()
    try:
        value, detail = fn()
    except _StageFailure as exc:
        stages.append({
            "stage": name,
            "status": "unsupported" if exc.unsupported else "failed",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            "error_code": exc.code,
            "message": exc.message,
        })
        raise
    stages.append({
        "stage": name,
        "status": "ok",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        **(detail or {}),
    })
    return value


def _write_sampling_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fields = [
        "shot_index",
        "batch",
        "actual_observables",
        "predicted_observables",
        "mismatch",
        "logical_failure",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _finalize(
    out_dir: Path,
    spec: dict[str, Any],
    report: dict[str, Any],
) -> dict[str, Any]:
    artifacts: dict[str, str] = {}
    for name in ARTIFACT_NAMES:
        candidate = out_dir / name
        if candidate.exists():
            artifacts[name] = str(candidate)
    report["artifacts"] = artifacts
    evidence.write_json(out_dir / "report.json", report)
    artifacts["report.json"] = str(out_dir / "report.json")
    report["artifacts"] = artifacts
    # checksums cover every artifact that exists (including report.json).
    evidence.write_checksums(out_dir, [n for n in ARTIFACT_NAMES if (out_dir / n).exists()])
    return report


def _base_report(spec: Any, status: str) -> dict[str, Any]:
    return {
        "report_version": "1.0.0",
        "schema_version": experiment.SCHEMA_VERSION,
        "status": status,
        "source_type": spec.get("source_type") if isinstance(spec, dict) else None,
        "backend": spec.get("backend") if isinstance(spec, dict) else None,
        "data_source_note": (
            "Stim and Sinter are stabilizer-circuit simulators. These are simulation results, "
            "not measurements from quantum hardware."
        ),
        "hardware_measurement": False,
        "experiment": spec,
        "stages": [],
        "failure_reason": None,
        "direct_decode": None,
        "statistics": None,
        "dependency_versions": None,
        "seed_note": (
            "random_seed controls direct Stim verification sampling. Sinter's public collect() API "
            "does not accept a seed; batch sampling uses its own randomness and is not bit-reproducible."
        ),
    }


def _fail(out_dir: Path | None, spec: Any, report: dict[str, Any], code: str, message: str,
          *, unsupported: bool = False) -> dict[str, Any]:
    report["status"] = "UNSUPPORTED" if unsupported else "FAILED"
    report["failure_reason"] = {"code": code, "message": message}
    if isinstance(spec, dict):
        spec["completion_status"] = report["status"]
    if out_dir is not None:
        evidence.append_log(out_dir / "execution.log", f"{report['status']}: {code}: {message}")
        if isinstance(spec, dict):
            experiment.write_experiment_json(out_dir / "experiment.json", spec)
        report = _finalize(out_dir, spec, report)
    return report


def run_experiment(
    spec_input: Any,
    *,
    out_dir: str | Path | None = None,
    stop_after_shots: int | None = None,
    base_dir: str | Path | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Execute the full QEC workflow and return a structured report."""
    out_path: Path | None = Path(out_dir) if out_dir is not None else None
    if out_path is not None:
        out_path.mkdir(parents=True, exist_ok=True)
        if not resume:
            # Start with a clean evidence directory for a fresh experiment run.
            (out_path / "execution.log").write_text("", encoding="utf-8")
            # Do not reuse a resume file from a different experiment.
            resume_existing = out_path / "sinter_resume.csv"
            if resume_existing.exists():
                resume_existing.unlink()

    spec = copy.deepcopy(spec_input)
    stages: list[dict[str, Any]] = []
    report = _base_report(spec, "VALIDATING")
    report["stages"] = stages

    def log(message: str) -> None:
        if out_path is not None:
            evidence.append_log(out_path / "execution.log", message)

    if isinstance(spec, dict):
        spec["completion_status"] = "VALIDATING"

    if out_path is not None:
        log("experiment resumed" if resume else "experiment started")

    # ---- 1. Specification validation -------------------------------------
    issues = experiment.validate_spec(spec)
    if issues:
        for issue in issues:
            stages.append({
                "stage": "specification_validation",
                "status": "failed",
                "error_code": issue["code"],
                "field": issue["field"],
                "message": issue["message"],
                "unsupported": issue.get("severity") == "unsupported",
            })
        unsupported = experiment.has_unsupported(issues)
        first = issues[0]
        return _fail(
            out_path, spec, report, first["code"],
            "; ".join(f"{i['field']}: {i['message']}" for i in issues),
            unsupported=unsupported,
        )
    stages.append({"stage": "specification_validation", "status": "ok"})
    log("specification validated")

    if out_path is not None:
        evidence.write_json(out_path / "configuration.json", spec)
        evidence.write_json(out_path / "dependency_versions.json", evidence.dependency_versions())
        report["dependency_versions"] = evidence.dependency_versions()
        experiment.write_experiment_json(out_path / "experiment.json", spec)

    def ensure_out_dir() -> Path:
        if out_path is None:
            raise _StageFailure("output_directory_required", "an out_dir is required for evidence artifacts")
        return out_path

    # ---- 2. Stim circuit construction & validation ------------------------
    circuit: Any = None
    try:
        def build_circuit():
            try:
                built = stim_builder.build_circuit_from_spec(spec, base_dir=base_dir)
            except stim_builder.CircuitBuildError as exc:
                raise _StageFailure(exc.code, str(exc), unsupported=exc.unsupported) from exc
            info = circuit_validator.validate_circuit(
                built,
                expected_detectors=spec.get("detector_count"),
                expected_observables=spec.get("observable_count"),
            )
            actual_hash = experiment.sha256_text(stim_builder.circuit_text(built))
            declared_hash = spec.get("circuit_hash")
            if declared_hash is not None and declared_hash != actual_hash:
                raise _StageFailure(
                    "circuit_hash_mismatch",
                    f"specification circuit_hash {declared_hash} does not match built circuit {actual_hash}",
                )
            spec["detector_count"] = info["detector_count"]
            spec["observable_count"] = info["observable_count"]
            spec["circuit_hash"] = actual_hash
            stim_builder_path = ensure_out_dir()
            (stim_builder_path / "circuit.stim").write_text(
                stim_builder.circuit_text(built) + "\n", encoding="utf-8"
            )
            return built, {
                "detector_count": info["detector_count"],
                "observable_count": info["observable_count"],
                "circuit_hash": actual_hash,
            }

        circuit = _run_stage(stages, "stim_circuit", build_circuit)
    except _StageFailure as exc:
        return _fail(out_path, spec, report, exc.code, exc.message, unsupported=exc.unsupported)

    # ---- 3. Detector Error Model -----------------------------------------
    dem: Any = None
    try:
        def build_dem():
            decompose = bool(spec["decomposition_configuration"]["decompose_errors"])
            try:
                generated, meta = dem_engine.generate_dem(circuit, decompose_errors=decompose)
                report_dem = dem_validator.validate_dem(
                    generated,
                    expected_detectors=spec["detector_count"],
                    expected_observables=spec["observable_count"],
                    require_graphlike=True,
                )
            except dem_engine.DemGenerationError as exc:
                raise _StageFailure(exc.code, str(exc), unsupported=exc.unsupported) from exc
            except dem_validator.DemValidationError as exc:
                raise _StageFailure(exc.code, str(exc), unsupported=exc.unsupported) from exc
            out = ensure_out_dir()
            text = dem_artifact.dem_text(generated)
            digest = dem_artifact.write_dem(out / "circuit.dem", generated)
            spec["matching_graph_hash"] = digest
            return generated, {
                "decompose_errors": meta["decompose_errors"],
                "matching_graph_hash": digest,
                "num_detectors": report_dem["num_detectors"],
                "num_observables": report_dem["num_observables"],
                "num_error_mechanisms": report_dem["num_error_mechanisms"],
                "graphlike": report_dem["graphlike"],
            }

        dem = _run_stage(stages, "detector_error_model", build_dem)
    except _StageFailure as exc:
        return _fail(out_path, spec, report, exc.code, exc.message, unsupported=exc.unsupported)

    # ---- 4. PyMatching decoder -------------------------------------------
    decoder = None
    try:
        def build_decoder():
            try:
                dec = decoder_engine.PyMatchingDecoder(dem, spec)
            except (decoder_engine.DecoderEngineError,
                    decoder_engine.decoder_validator.DecoderValidationError) as exc:
                raise _StageFailure(exc.code, str(exc), unsupported=getattr(exc, "unsupported", False)) from exc
            return dec, {"decoder_name": spec["decoder_name"], "decoder_version": spec["decoder_version"],
                         **dec.graph_info}

        decoder = _run_stage(stages, "pymatching_decoder", build_decoder)
    except _StageFailure as exc:
        return _fail(out_path, spec, report, exc.code, exc.message, unsupported=exc.unsupported)

    # ---- 5. Direct Stim sampling + PyMatching decode verification --------
    try:
        def direct_decode():
            out = ensure_out_dir()
            verify_shots = min(int(spec["requested_shots"]), VERIFICATION_SHOT_CAP)
            batch_size = int(spec["batch_size"])
            engine = stim_engine.StimEngine(circuit)
            rows: list[dict[str, Any]] = []
            failures = 0
            shots_done = 0
            batch_index = 0
            while shots_done < verify_shots:
                n = min(batch_size, verify_shots - shots_done)
                seed = int(spec["random_seed"]) + batch_index
                try:
                    dets, obs = engine.sample(n, seed=seed)
                    comparison = decoder.compare(dets, obs, shot_offset=shots_done, batch_index=batch_index)
                except (stim_engine.StimExecutionError,
                        decoder_engine.DecoderEngineError,
                        decoder_engine.decoder_validator.DecoderValidationError) as exc:
                    raise _StageFailure(exc.code, str(exc), unsupported=getattr(exc, "unsupported", False)) from exc
                rows.extend(comparison["rows"])
                failures += comparison["logical_failures"]
                shots_done += n
                batch_index += 1
            _write_sampling_csv(out / "sampling.csv", rows)
            return {
                "rows": rows,
                "verification_shots": shots_done,
                "logical_failures": failures,
                "mismatch_shots": failures,
                "logical_failure_rate": failures / shots_done if shots_done else 0.0,
            }, {"verification_shots": shots_done, "logical_failures": failures}

        direct = _run_stage(stages, "stim_sampling_pymatching_decode", direct_decode)
        report["direct_decode"] = {
            "shots": direct["verification_shots"],
            "logical_failures": direct["logical_failures"],
            "mismatch_shots": direct["mismatch_shots"],
            "logical_failure_rate": direct["logical_failure_rate"],
            "seed_base": spec["random_seed"],
            "seed_rule": "batch i uses seed = random_seed + i",
            "sampling_csv": str((out_path / "sampling.csv")) if out_path else None,
        }
    except _StageFailure as exc:
        return _fail(out_path, spec, report, exc.code, exc.message, unsupported=exc.unsupported)

    # ---- 6. Sinter batch statistics --------------------------------------
    try:
        def sinter_stage():
            out = ensure_out_dir()
            try:
                result = sampling_engine.run_sinter_sampling(
                    circuit,
                    spec,
                    resume_path=out / "sinter_resume.csv",
                    stop_after_shots=stop_after_shots,
                )
            except sampling_engine.SamplingEngineError as exc:
                raise _StageFailure(exc.code, str(exc), unsupported=exc.unsupported) from exc
            return result, {
                "actual_shots": result["actual_shots"],
                "actual_errors": result["actual_errors"],
                "interrupted": result.get("interrupted", False),
            }

        sinter_result = _run_stage(stages, "sinter_batch_statistics", sinter_stage)
    except _StageFailure as exc:
        return _fail(out_path, spec, report, exc.code, exc.message, unsupported=exc.unsupported)

    if "error" in sinter_result:
        log(f"sinter interruption detail: {sinter_result['error']}")

    # ---- 7. Statistics ----------------------------------------------------
    try:
        def compute_stats():
            try:
                stats = statistics.compute_statistics(
                    sinter_result["actual_errors"],
                    sinter_result["actual_shots"],
                    confidence_level=CONFIDENCE_LEVEL,
                )
            except statistics.StatisticsError as exc:
                raise _StageFailure("statistics_failed", str(exc)) from exc
            spec["actual_shots"] = stats["actual_shots"]
            spec["actual_errors"] = stats["actual_errors"]
            spec["logical_error_rate"] = stats["logical_error_rate"]
            spec["confidence_interval"] = stats["confidence_interval"]
            spec["confidence_level"] = stats["confidence_level"]
            spec["statistical_method"] = stats["statistical_method"]
            return stats, {"actual_shots": stats["actual_shots"], "actual_errors": stats["actual_errors"]}

        stats = _run_stage(stages, "statistics", compute_stats)
        report["statistics"] = stats
    except _StageFailure as exc:
        return _fail(out_path, spec, report, exc.code, exc.message, unsupported=exc.unsupported)

    # ---- 8. Completion status --------------------------------------------
    reached_error_limit = (
        spec.get("maximum_errors") is not None
        and sinter_result["actual_errors"] >= int(spec["maximum_errors"])
    )
    shots_complete = sinter_result["actual_shots"] >= int(spec["requested_shots"])
    interrupted_mid_run = bool(sinter_result.get("interrupted")) and not shots_complete and not reached_error_limit
    if interrupted_mid_run:
        final_status = "INCOMPLETE"
    elif shots_complete or reached_error_limit:
        final_status = "COMPLETED"
    else:
        # Sinter returned fewer shots than requested without hitting an error cap.
        final_status = "INCOMPLETE"

    if final_status == "INCOMPLETE":
        stages.append({
            "stage": "sinter_batch_statistics",
            "status": "incomplete",
            "message": (
                f"collected {sinter_result['actual_shots']} of requested {spec['requested_shots']} shots; "
                "experiment can be resumed with the identical specification"
            ),
        })
    spec["completion_status"] = final_status
    report["status"] = final_status
    if final_status == "INCOMPLETE":
        report["failure_reason"] = None
        report["incomplete_reason"] = {
            "code": "sampling_incomplete",
            "message": (
                f"collected {sinter_result['actual_shots']} of requested {spec['requested_shots']} shots"
            ),
        }

    if out_path is not None:
        # Recompute configuration/experiment with results bound.
        evidence.write_json(out_path / "configuration.json", spec)
        experiment.write_experiment_json(out_path / "experiment.json", spec)
        log(f"experiment finished with status {final_status}")

    report = _finalize(out_path, spec, report) if out_path is not None else report
    return report


def run_and_verify_evidence(
    spec_input: Any,
    *,
    out_dir: str | Path,
    stop_after_shots: int | None = None,
    base_dir: str | Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run an experiment and verify its checksum manifest."""
    report = run_experiment(
        spec_input, out_dir=out_dir, stop_after_shots=stop_after_shots, base_dir=base_dir
    )
    verification = evidence.verify_checksums(out_dir)
    return report, verification
