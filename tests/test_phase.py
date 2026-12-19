"""Phase 3A -- global-phase semantics.

Three properties are pinned here:

1. An OpenQASM 2 export that drops a global phase *says so* in the artifact.
2. `equivalent` and `equivalent_up_to_global_phase` are different claims and
   the code never promotes the second to the first.
3. A ZX reduction records that its phase offset is unknown instead of
   writing a guessed number.
"""

from __future__ import annotations

import math
import unittest

from qomni import phase
from qomni.engines import pyzx_engine
from qomni.ir import CircuitIR, Gate, load_qasm_file

ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent


def circuit(phase_value: float = 0.0) -> CircuitIR:
    return CircuitIR(num_qubits=1, gates=[Gate("h", [0])],
                     global_phase=phase_value)


class Normalisation(unittest.TestCase):
    def test_fold_into_half_open_interval(self):
        self.assertAlmostEqual(phase.normalise(0.0), 0.0)
        self.assertAlmostEqual(phase.normalise(math.pi), math.pi)
        self.assertAlmostEqual(phase.normalise(math.pi + 0.1), -math.pi + 0.1)
        self.assertAlmostEqual(phase.normalise(2 * math.pi), 0.0)
        self.assertAlmostEqual(phase.normalise(-2 * math.pi), 0.0)

    def test_two_pi_is_physically_identity(self):
        self.assertTrue(phase.phases_equal(0.0, 2 * math.pi))
        self.assertTrue(phase.phases_equal(0.5, 0.5 + 4 * math.pi))

    def test_distinct_phases_are_not_equal(self):
        self.assertFalse(phase.phases_equal(0.0, 0.5))
        self.assertFalse(phase.phases_equal(math.pi / 4, math.pi / 2))

    def test_non_finite_rejected(self):
        with self.assertRaises(ValueError):
            phase.normalise(math.nan)
        self.assertFalse(phase.is_finite_phase("0.5"))
        self.assertFalse(phase.is_finite_phase(True))


class PhaseDelta(unittest.TestCase):
    def test_negligible_delta_is_equivalent(self):
        delta = phase.phase_delta(0.0, 1e-12)
        self.assertTrue(delta.is_negligible)
        self.assertEqual(delta.relation, phase.EQUIVALENT)

    def test_real_delta_is_up_to_global_phase(self):
        delta = phase.phase_delta(0.0, math.pi / 7)
        self.assertFalse(delta.is_negligible)
        self.assertEqual(delta.relation, phase.UP_TO_GLOBAL_PHASE)

    def test_two_pi_delta_is_negligible(self):
        self.assertTrue(phase.phase_delta(0.0, 2 * math.pi).is_negligible)

    def test_serialisable(self):
        data = phase.phase_delta(0.0, 0.5).to_dict()
        for key in ("before", "after", "delta", "relation", "negligible"):
            self.assertIn(key, data)


class ExportLoss(unittest.TestCase):
    def test_zero_phase_has_no_loss(self):
        self.assertIsNone(phase.export_loss(circuit(0.0)))
        self.assertIsNone(phase.export_phase_note(circuit(0.0)))

    def test_nonzero_phase_is_reported(self):
        loss = phase.export_loss(circuit(0.5))
        self.assertIsNotNone(loss)
        self.assertEqual(loss["relation"], phase.UP_TO_GLOBAL_PHASE)
        self.assertAlmostEqual(loss["folded"], 0.5)

    def test_qasm_artifact_records_the_drop(self):
        text = circuit(math.pi / 7).to_qasm()
        self.assertIn("global_phase dropped by OpenQASM 2 export", text)
        self.assertIn("qelib1.inc", text)

    def test_zero_phase_export_has_no_note(self):
        self.assertNotIn("global_phase", circuit(0.0).to_qasm())

    def test_exported_circuit_reparses(self):
        original = circuit(0.5)
        back = CircuitIR.from_qasm(original.to_qasm())
        # The phase is gone, the gates are not.
        self.assertAlmostEqual(back.global_phase, 0.0)
        self.assertEqual(back.gate_count(), original.gate_count())

    def test_summary_is_serialisable(self):
        data = phase.summary(circuit(0.5))
        self.assertFalse(data["exportable_by_qasm2"])
        self.assertFalse(data["negligible"])
        self.assertIsNotNone(data["folded"])


class EquivalenceClassification(unittest.TestCase):
    def test_exact_names(self):
        self.assertEqual(phase.classify_equivalence("equivalent"),
                         phase.EQUIVALENT)

    def test_global_phase_names(self):
        for name in ("equivalent_up_to_global_phase",
                     "equivalent_up_to_phase",
                     "equal_up_to_global_phase"):
            self.assertEqual(phase.classify_equivalence(name),
                             phase.UP_TO_GLOBAL_PHASE)

    def test_not_equivalent(self):
        self.assertEqual(phase.classify_equivalence("not_equivalent"),
                         phase.NOT_EQUIVALENT)

    def test_unknown_is_not_upgraded(self):
        self.assertEqual(phase.classify_equivalence("probably_equivalent"),
                         "unknown")
        self.assertEqual(phase.classify_equivalence(None), "unknown")

    def test_exact_equality_requires_phase_agreement(self):
        self.assertTrue(phase.requires_global_phase_agreement(phase.EQUIVALENT))
        self.assertFalse(
            phase.requires_global_phase_agreement(phase.UP_TO_GLOBAL_PHASE))


class Reconcile(unittest.TestCase):
    def test_conflicting_phases_downgrade_exact_claim(self):
        out = phase.reconcile(phase.EQUIVALENT, 0.0, 0.5)
        self.assertEqual(out["relation"], phase.UP_TO_GLOBAL_PHASE)
        self.assertEqual(out["downgraded_from"], phase.EQUIVALENT)
        self.assertIn("phase_delta", out)

    def test_matching_phases_keep_exact_claim(self):
        out = phase.reconcile(phase.EQUIVALENT, 0.5, 0.5)
        self.assertEqual(out["relation"], phase.EQUIVALENT)
        self.assertNotIn("downgraded_from", out)

    def test_already_loose_claim_is_left_alone(self):
        out = phase.reconcile(phase.UP_TO_GLOBAL_PHASE, 0.0, 0.5)
        self.assertEqual(out["relation"], phase.UP_TO_GLOBAL_PHASE)
        self.assertNotIn("downgraded_from", out)


class ZXRecordsUnknownPhase(unittest.TestCase):
    def test_reduction_does_not_invent_a_phase(self):
        source = ('OPENQASM 2.0; include "qelib1.inc"; qreg q[2];\n'
                  "h q[0]; cx q[0],q[1]; h q[0];\n")
        ir = CircuitIR.from_qasm(source)
        out = pyzx_engine.reduce_unitary(ir)
        self.assertTrue(out.meta.get("phase_loose"))
        self.assertEqual(out.meta.get("phase_scope"), "unknown_offset")
        # No fabricated number in the phase slot.
        self.assertEqual(out.global_phase, 0.0)


class MessageAgreement(unittest.TestCase):
    """`verified` still means 'operator proven equal' -- but the report must
    say which relation that is."""

    def test_qcec_verdict_carries_relation(self):
        from qomni.engines import qcec_engine

        class FakeEquiv:
            name = "equivalent_up_to_global_phase"

        class FakeResult:
            equivalence = FakeEquiv()

        before = CircuitIR(num_qubits=1, gates=[Gate("h", [0])], name="a")
        after = CircuitIR(num_qubits=1, gates=[Gate("h", [0])], name="b")
        out = qcec_engine._verdict(FakeResult(), before, after)
        self.assertEqual(out["status"], "verified")
        self.assertEqual(out["equivalence_relation"],
                         phase.UP_TO_GLOBAL_PHASE)

    def test_conflicting_declared_phases_are_flagged(self):
        from qomni.engines import qcec_engine

        class FakeEquiv:
            name = "equivalent"

        class FakeResult:
            equivalence = FakeEquiv()

        before = CircuitIR(num_qubits=1, gates=[Gate("h", [0])],
                           global_phase=0.0, name="a")
        after = CircuitIR(num_qubits=1, gates=[Gate("h", [0])],
                          global_phase=0.7, name="b")
        out = qcec_engine._verdict(FakeResult(), before, after)
        self.assertEqual(out["status"], "verified")
        self.assertEqual(out["equivalence_relation"],
                         phase.UP_TO_GLOBAL_PHASE)
        self.assertIn("phase_delta", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
