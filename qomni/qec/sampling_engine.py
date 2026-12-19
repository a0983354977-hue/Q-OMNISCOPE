"""Phase 5: Sinter batch sampling engine."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from ._deps import DependencyUnavailable, require


class SamplingEngineError(RuntimeError):
    def __init__(self, code: str, message: str, *, unsupported: bool = False):
        self.code = code
        self.unsupported = unsupported
        super().__init__(message)


def read_resume_csv(path: str | Path) -> dict[str, int]:
    """Read and strictly validate a Sinter resume CSV."""
    path = Path(path)
    if not path.exists():
        raise SamplingEngineError("artifact_missing", f"resume CSV not found: {path}")
    try:
        shots = 0
        errors = 0
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fieldnames = [name.strip() for name in (reader.fieldnames or [])]
            if "shots" not in fieldnames or "errors" not in fieldnames:
                raise ValueError("missing shots/errors header")
            for row in reader:
                normalized = {str(k).strip(): v for k, v in row.items() if k is not None}
                if "shots" not in normalized or "errors" not in normalized:
                    raise ValueError("malformed resume row")
                shots += int(str(normalized["shots"]).strip())
                errors += int(str(normalized["errors"]).strip())
        return {"actual_shots": shots, "actual_errors": errors}
    except SamplingEngineError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SamplingEngineError("record_corrupted", f"resume CSV is corrupted: {type(exc).__name__}: {exc}") from exc


def run_sinter_sampling(
    circuit: Any,
    spec: dict[str, Any],
    *,
    resume_path: str | Path,
    max_shots: int | None = None,
    stop_after_shots: int | None = None,
) -> dict[str, Any]:
    """Run a real Sinter collect() batch experiment with a resume file."""
    try:
        sinter = require("sinter")
        require("pymatching")
    except DependencyUnavailable as exc:
        raise SamplingEngineError(f"{exc.module}_unavailable", str(exc), unsupported=True) from exc

    requested = int(spec["requested_shots"])
    shots_target = requested if max_shots is None else int(max_shots)
    if stop_after_shots is not None:
        shots_target = min(shots_target, int(stop_after_shots))

    max_errors = spec.get("maximum_errors")
    metadata = {
        "experiment_id": spec["experiment_id"],
        "schema_version": spec["schema_version"],
        "source_type": "REAL_SIMULATION",
        "backend": "stim+sinter",
        "code_family": spec["code_family"],
        "code_distance": spec["code_distance"],
        "rounds": spec["rounds"],
        "noise_model_id": spec["noise_model_id"],
        "decoder_name": spec["decoder_name"],
        "random_seed": spec["random_seed"],
    }
    task = sinter.Task(circuit=circuit, decoder="pymatching", json_metadata=metadata)
    resume_path = Path(resume_path)

    try:
        results = sinter.collect(
            num_workers=int(spec["worker_count"]),
            tasks=[task],
            max_shots=shots_target,
            max_errors=max_errors,
            save_resume_filepath=resume_path,
            print_progress=False,
        )
    except KeyboardInterrupt:
        if resume_path.exists():
            partial = read_resume_csv(resume_path)
            return {**partial, "interrupted": True}
        raise SamplingEngineError("sampling_interrupted", "Sinter sampling interrupted before any batch completed")
    except Exception as exc:  # noqa: BLE001
        if resume_path.exists():
            partial = read_resume_csv(resume_path)
            return {**partial, "interrupted": True, "error": f"{type(exc).__name__}: {exc}"}
        raise SamplingEngineError("sinter_sampling_failed", f"Sinter collect failed: {type(exc).__name__}: {exc}") from exc

    if len(results) != 1:
        raise SamplingEngineError("sinter_result_mismatch", f"Sinter returned {len(results)} task results, expected 1")
    stats = results[0]
    return {
        "actual_shots": int(stats.shots),
        "actual_errors": int(stats.errors),
        "discards": int(getattr(stats, "discards", 0)),
        "seconds": float(getattr(stats, "seconds", 0.0)),
        "interrupted": False,
    }
