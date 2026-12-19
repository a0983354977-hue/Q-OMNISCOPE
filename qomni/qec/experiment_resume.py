"""Phase 5: resumable experiment records.

Resume requires:
- experiment.json and configuration.json exist and match on all input fields
- schema version matches the current schema
- the resume CSV exists and is readable (corruption is reported, never ignored)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import evidence, experiment, experiment_runner, sampling_engine


class ResumeError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _read_json(path: Path, name: str) -> dict[str, Any]:
    if not path.exists():
        raise ResumeError("artifact_missing", f"required artifact is missing: {name}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ResumeError("record_corrupted", f"{name} is not valid JSON: {type(exc).__name__}: {exc}") from exc
    if not isinstance(data, dict):
        raise ResumeError("record_corrupted", f"{name} must contain a JSON object")
    return data


def resume_experiment(
    experiment_dir: str | Path,
    *,
    stop_after_shots: int | None = None,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Resume an interrupted or incomplete experiment from its artifact directory."""
    directory = Path(experiment_dir)
    if not directory.exists():
        raise ResumeError("artifact_missing", f"experiment directory does not exist: {directory}")

    experiment_doc = _read_json(directory / "experiment.json", "experiment.json")
    configuration_doc = _read_json(directory / "configuration.json", "configuration.json")

    if experiment_doc.get("schema_version") != experiment.SCHEMA_VERSION or \
            configuration_doc.get("schema_version") != experiment.SCHEMA_VERSION:
        raise ResumeError(
            "schema_version_incompatible",
            f"stored schema version does not match current schema {experiment.SCHEMA_VERSION}",
        )

    issues = experiment.validate_spec(experiment_doc)
    if issues:
        raise ResumeError(
            "record_corrupted",
            "stored experiment specification is invalid: " + ", ".join(i["code"] for i in issues),
        )

    if experiment.spec_fingerprint(experiment_doc) != experiment.spec_fingerprint(configuration_doc):
        raise ResumeError(
            "record_corrupted",
            "experiment.json and configuration.json disagree on experiment parameters",
        )

    resume_csv = directory / "sinter_resume.csv"
    if not resume_csv.exists():
        raise ResumeError("artifact_missing", "sinter_resume.csv is missing; cannot resume")
    try:
        sampling_engine.read_resume_csv(resume_csv)
    except sampling_engine.SamplingEngineError as exc:
        raise ResumeError(exc.code, str(exc)) from exc

    status_before = experiment_doc.get("completion_status")
    if status_before == "COMPLETED":
        report_path = directory / "report.json"
        if not report_path.exists():
            raise ResumeError("artifact_missing", "report.json is missing for a completed experiment")
        try:
            return json.loads(report_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ResumeError("record_corrupted", f"report.json is invalid: {exc}") from exc

    # Re-run with the same specification; Sinter accumulates into the resume CSV.
    return experiment_runner.run_experiment(
        experiment_doc,
        out_dir=directory,
        stop_after_shots=stop_after_shots,
        base_dir=base_dir,
        resume=True,
    )


def verify_experiment_evidence(experiment_dir: str | Path) -> dict[str, Any]:
    return evidence.verify_checksums(experiment_dir)
