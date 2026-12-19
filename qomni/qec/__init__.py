"""Q-OMNISCOPE QEC engine (real Stim / PyMatching / Sinter pipeline)."""

from .experiment import (
    SCHEMA_VERSION,
    STATUSES,
    SOURCE_TYPES,
    SpecValidationError,
    create_experiment_spec,
    load_spec_file,
    validate_spec,
)
from .experiment_runner import run_experiment, run_and_verify_evidence
from .experiment_resume import ResumeError, resume_experiment, verify_experiment_evidence
from .statistics import compute_statistics

__all__ = [
    "SCHEMA_VERSION",
    "STATUSES",
    "SOURCE_TYPES",
    "SpecValidationError",
    "create_experiment_spec",
    "load_spec_file",
    "validate_spec",
    "run_experiment",
    "run_and_verify_evidence",
    "ResumeError",
    "resume_experiment",
    "verify_experiment_evidence",
    "compute_statistics",
]
