"""Phase 5 statistics: logical error rate and confidence intervals.

- Non-zero errors: Wilson score interval (closed form, no external dependency).
- Zero errors: rule of three one-sided upper bound (-ln(alpha)/N; ~3/N at 95%).
  Zero observed errors is never reported as zero risk.
"""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Any


class StatisticsError(ValueError):
    pass


def validate_counts(errors: int, shots: int) -> None:
    if isinstance(errors, bool) or not isinstance(errors, int):
        raise StatisticsError("errors must be an integer")
    if isinstance(shots, bool) or not isinstance(shots, int):
        raise StatisticsError("shots must be an integer")
    if shots < 1:
        raise StatisticsError("shots must be >= 1")
    if errors < 0 or errors > shots:
        raise StatisticsError(f"errors={errors} is outside [0, shots={shots}]")


def logical_error_rate(errors: int, shots: int) -> float:
    validate_counts(errors, shots)
    return errors / shots


def wilson_interval(errors: int, shots: int, confidence_level: float = 0.95) -> tuple[float, float]:
    validate_counts(errors, shots)
    if not (0.0 < confidence_level < 1.0):
        raise StatisticsError("confidence_level must be in (0, 1)")
    z = NormalDist().inv_cdf(1.0 - (1.0 - confidence_level) / 2.0)
    phat = errors / shots
    denom = 1.0 + z * z / shots
    center = (phat + z * z / (2.0 * shots)) / denom
    half = z * math.sqrt((phat * (1.0 - phat) + z * z / (4.0 * shots)) / shots) / denom
    return max(0.0, center - half), min(1.0, center + half)


def rule_of_three_upper(shots: int, confidence_level: float = 0.95) -> float:
    """One-sided upper bound for zero observed errors: -ln(alpha) / N."""
    if isinstance(shots, bool) or not isinstance(shots, int) or shots < 1:
        raise StatisticsError("shots must be an integer >= 1")
    if not (0.0 < confidence_level < 1.0):
        raise StatisticsError("confidence_level must be in (0, 1)")
    alpha = 1.0 - confidence_level
    return min(1.0, -math.log(alpha) / shots)


def compute_statistics(
    errors: int,
    shots: int,
    *,
    confidence_level: float = 0.95,
) -> dict[str, Any]:
    validate_counts(errors, shots)
    if not (0.0 < confidence_level < 1.0):
        raise StatisticsError("confidence_level must be in (0, 1)")
    rate = errors / shots
    if errors == 0:
        upper = rule_of_three_upper(shots, confidence_level)
        return {
            "actual_shots": shots,
            "actual_errors": errors,
            "logical_error_rate": rate,
            "confidence_interval": [0.0, upper],
            "confidence_level": confidence_level,
            "statistical_method": "rule_of_three",
            "zero_errors": True,
            "higher_bound_only": True,
            "note": (
                "Zero observed logical failures. The true error rate is not zero; "
                f"the one-sided {confidence_level * 100:.1f}% upper bound is {upper:.6g}."
            ),
        }
    low, high = wilson_interval(errors, shots, confidence_level)
    return {
        "actual_shots": shots,
        "actual_errors": errors,
        "logical_error_rate": rate,
        "confidence_interval": [low, high],
        "confidence_level": confidence_level,
        "statistical_method": "wilson",
        "zero_errors": False,
        "higher_bound_only": False,
        "note": f"Two-sided {confidence_level * 100:.1f}% Wilson score interval.",
    }


def recompute_from_resume_csv(path: str) -> dict[str, Any]:
    """Recompute shots/errors directly from the Sinter resume CSV artifact."""
    from .sampling_engine import SamplingEngineError, read_resume_csv

    try:
        return read_resume_csv(path)
    except SamplingEngineError as exc:
        raise StatisticsError(str(exc)) from exc
