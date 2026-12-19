"""Phase 1 -- verification integrity and candidate identity.

These tests pin down the one rule the optimizer must never break: a circuit
is only reported as verified when a verifier explicitly proved it. Every other
outcome (unknown, timeout, error, skipped) leaves the input circuit in place.

The pipeline is exercised with `qcec_engine.verify_equivalent` patched, so the
state machine is tested independently of whether MQT QCEC is installed.
"""

from __future__ import annotations

import math
import unittest
from unittest import mock

from qomni import candidate_manager
from qomni.engines import qcec_engine
from qomni.ir import CircuitIR, Gate
from qomni.pipeline import run_pipeline

ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent
BELL = str(ROOT / "samples" / "bell.qasm")


def _v(status: str, reason_code: str | None = None, **extra) -> dict:
    return qcec_engine.verdict(status, reason_code=reason_code, **extra)


class VerdictContract(unittest.TestCase):
    """T01-T06 + the three skipped flavours."""

    def test_t01_verified_is_a_proof(self):
        v = _v("verified")
        self.assertTrue(v["verified"])
        self.assertIs(v["equivalent"], True)
        self.assertEqual(v["reason_code"], "proof_success")

    def test_t02_not_equivalent_is_a_counterexample(self):
        v = _v("not_equivalent")
        self.assertFalse(v["verified"])
        self.assertIs(v["equivalent"], False)
        self.assertEqual(v["reason_code"], "counterexample_found")

    def test_t03_unknown_is_not_a_proof(self):
        v = _v("unknown")
        self.assertFalse(v["verified"])
        self.assertIsNone(v["equivalent"])
        self.assertEqual(v["reason_code"], "inconclusive")

    def test_t04_timeout_is_not_a_proof(self):
        v = _v("timeout")
        self.assertFalse(v["verified"])
        self.assertIsNone(v["equivalent"])
        self.assertEqual(v["reason_code"], "time_limit")

    def test_t05_error_is_not_a_proof(self):
        v = _v("error")
        self.assertFalse(v["verified"])
        self.assertIsNone(v["equivalent"])
        self.assertEqual(v["reason_code"], "verifier_error")

    def test_t06a_skipped_disabled(self):
        v = qcec_engine.not_requested()
        self.assertEqual(v["status"], "skipped")
        self.assertEqual(v["reason_code"], "disabled")
        self.assertFalse(v["verified"])
        self.assertIsNone(v["equivalent"])

    def test_t06b_skipped_missing_dependency(self):
        with mock.patch.object(qcec_engine, "available", return_value=False):
            v = qcec_engine.verify_equivalent(
                CircuitIR(num_qubits=1), CircuitIR(num_qubits=1))
        self.assertEqual(v["status"], "skipped")
        self.assertEqual(v["reason_code"], "missing_dependency")
        self.assertFalse(v["verified"])

    def test_t06c_skipped_not_applicable(self):
        # Reserved flavour: nothing may invent it as a pass.
        v = _v("skipped", reason_code="not_applicable")
        self.assertEqual(v["reason_code"], "not_applicable")
        self.assertFalse(v["verified"])
        self.assertIsNone(v["equivalent"])

    def test_reason_codes_are_distinct(self):
        codes = {
            _v("verified")["reason_code"],
            _v("not_equivalent")["reason_code"],
            _v("unknown")["reason_code"],
            _v("timeout")["reason_code"],
            _v("error")["reason_code"],
            qcec_engine.not_requested()["reason_code"],
        }
        self.assertEqual(len(codes), 6)
        self.assertEqual(set(qcec_engine.SKIP_REASONS),
                         {"disabled", "missing_dependency", "not_applicable"})


class PipelineStateMachine(unittest.TestCase):
    """P01-P09: candidate acceptance driven by the patched verdict."""

    def _run(self, verdicts: list[dict], **kwargs) -> dict:
        """Run the pipeline with a scripted sequence of verdicts."""
        verdicts = list(verdicts)

        def fake(*_args, **_kw):
            return dict(verdicts.pop(0) if len(verdicts) > 1 else verdicts[0])

        with mock.patch.object(qcec_engine, "available", return_value=True), \
                mock.patch.object(qcec_engine, "verify_equivalent", side_effect=fake):
            return run_pipeline(BELL, **kwargs)

    def test_p01_first_verified_is_accepted(self):
        report = self._run([_v("verified")])
        self.assertEqual(report["verification_status"], "verified")
        self.assertEqual(report["candidate_acceptance"], "accepted")
        self.assertEqual(report["optimization_status"], "completed")
        self.assertEqual(report["status"], "ok")

    def test_p02_not_equivalent_then_verified(self):
        report = self._run([_v("not_equivalent"), _v("verified")])
        self.assertEqual(report["verification_status"], "verified")
        self.assertEqual(report["candidate_acceptance"], "accepted")
        # not_equivalent must not terminate the search.
        self.assertGreater(len(report["verification"]["attempts"]), 1)

    def test_p03_unknown_then_verified(self):
        report = self._run([_v("unknown"), _v("verified")])
        self.assertEqual(report["verification_status"], "verified")
        self.assertEqual(report["candidate_acceptance"], "accepted")
        self.assertGreater(len(report["verification"]["attempts"]), 1)

    def test_p04_all_unknown_keeps_original(self):
        report = self._run([_v("unknown")])
        self.assertEqual(report["verification_status"], "unverified")
        self.assertEqual(report["candidate_acceptance"], "fallback_original")
        self.assertEqual(report["selected"], "input")
        self.assertEqual(report["metrics"]["gates_after"],
                         report["metrics"]["gates_before"])

    def test_p05_all_not_equivalent_keeps_original(self):
        report = self._run([_v("not_equivalent")])
        self.assertEqual(report["verification_status"], "failed")
        self.assertEqual(report["candidate_acceptance"], "fallback_original")
        self.assertEqual(report["selected"], "input")
        self.assertEqual(report["status"], "verification_failed")

    def test_p06_no_verify_is_not_requested(self):
        report = self._run([_v("verified")], verify=False)
        self.assertEqual(report["verification_status"], "not_requested")
        self.assertEqual(report["verification"]["reason_code"], "disabled")
        self.assertEqual(report["candidate_acceptance"], "fallback_original")
        self.assertEqual(report["selected"], "input")
        self.assertFalse(report["verification"]["verified"])

    def test_p07_missing_qcec_is_unverified(self):
        with mock.patch.object(qcec_engine, "available", return_value=False):
            report = run_pipeline(BELL)
        self.assertEqual(report["verification_status"], "unverified")
        self.assertEqual(report["verification"]["reason_code"],
                         "missing_dependency")
        self.assertEqual(report["candidate_acceptance"], "fallback_original")
        # Unverified is neither a pass nor a proof of failure.
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["selected"], "input")

    def test_p08_cheap_unverified_candidate_is_not_accepted(self):
        report = self._run([_v("timeout")])
        self.assertEqual(report["verification_status"], "unverified")
        self.assertEqual(report["candidate_acceptance"], "fallback_original")
        # The cheapest candidate is still listed, but it is not the answer.
        self.assertLess(report["candidates"][0]["cost"],
                        report["candidates"][-1]["cost"])
        self.assertEqual(report["selected"], "input")

    def test_p09_error_is_recorded_not_accepted(self):
        report = self._run([_v("error")])
        self.assertEqual(report["verification_status"], "unverified")
        self.assertEqual(report["verification"]["status"], "error")
        self.assertEqual(report["candidate_acceptance"], "fallback_original")

    def test_all_three_status_fields_are_independent(self):
        report = self._run([_v("not_equivalent")])
        self.assertEqual(report["optimization_status"], "completed")
        self.assertEqual(report["verification_status"], "failed")
        self.assertEqual(report["candidate_acceptance"], "fallback_original")

    def test_exit_codes_match_status(self):
        import contextlib
        import io
        from qomni.pipeline import main

        cases = [
            ([_v("verified")], ["--no-verify"], 0),          # not_requested
            ([_v("unknown")], [], 3),                         # unverified
            ([_v("not_equivalent")], [], 1),                  # failed
        ]
        for verdicts, flags, expected in cases:
            buffer = io.StringIO()
            with mock.patch.object(qcec_engine, "available", return_value=True), \
                    mock.patch.object(qcec_engine, "verify_equivalent",
                                      side_effect=lambda *_a, **_k: dict(verdicts[0])), \
                    contextlib.redirect_stdout(buffer):
                code = main(["optimize", BELL, *flags])
            self.assertEqual(code, expected,
                             msg=f"{flags}: {buffer.getvalue()[:200]}")


class FingerprintIdentity(unittest.TestCase):
    """Global phase is preserved structurally and folded semantically.

    Two identities exist and the tests assert both, because collapsing them
    is what made the original fingerprint wrong:

      structural_hash  exact representation, phase included
      semantic_key     dedup identity, phase folded away
    """

    def _circuit(self, phase: float = 0.0) -> CircuitIR:
        return CircuitIR(num_qubits=1, gates=[Gate("h", [0])],
                         global_phase=phase)

    def test_zero_phase_matches_zero_float(self):
        self.assertEqual(candidate_manager.fingerprint(self._circuit(0.0)),
                         candidate_manager.fingerprint(self._circuit(0)))

    def test_phase_changes_structural_hash(self):
        self.assertNotEqual(
            candidate_manager.structural_fingerprint(self._circuit(0.0)),
            candidate_manager.structural_fingerprint(self._circuit(math.pi / 4)))

    def test_distinct_phases_differ_structurally(self):
        self.assertNotEqual(
            candidate_manager.structural_fingerprint(self._circuit(math.pi / 4)),
            candidate_manager.structural_fingerprint(self._circuit(math.pi / 2)))

    def test_phase_is_folded_out_of_the_semantic_key(self):
        # A global phase is physically unobservable: it must not split a
        # dedup class, or the pool keeps two copies of one operator.
        self.assertEqual(candidate_manager.fingerprint(self._circuit(0.0)),
                         candidate_manager.fingerprint(self._circuit(math.pi / 4)))

    def test_identical_circuits_match(self):
        self.assertEqual(candidate_manager.fingerprint(self._circuit(0.0)),
                         candidate_manager.fingerprint(self._circuit(0.0)))

    def test_parameter_changes_fingerprint(self):
        a = CircuitIR(num_qubits=1, gates=[Gate("rz", [0], params={"lambda": 0.5})])
        b = CircuitIR(num_qubits=1, gates=[Gate("rz", [0], params={"lambda": 0.6})])
        self.assertNotEqual(candidate_manager.fingerprint(a),
                            candidate_manager.fingerprint(b))

    def test_hash_width_is_sha256(self):
        self.assertEqual(len(candidate_manager.fingerprint(self._circuit())), 64)
        self.assertEqual(
            len(candidate_manager.structural_fingerprint(self._circuit())), 64)

    def test_phase_differing_candidates_merge_into_one_class(self):
        a = ("a", "eng", self._circuit(0.0))
        b = ("b", "eng", self._circuit(math.pi / 4))
        pool = candidate_manager.collect([a, b], "balanced")
        self.assertEqual(len(pool), 1)
        # The surviving class still records a structural hash for audit.
        self.assertEqual(len(pool[0].structural), 64)


if __name__ == "__main__":
    unittest.main(verbosity=2)
