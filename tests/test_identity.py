"""Phase 3B -- structural identity vs semantic identity vs proof.

The distinction is the whole point:

    structural_hash  exact recorded representation (phase included)
    semantic_key     normalised dedup identity (phase folded away)
    equivalence      what a verifier proved -- never inferred from a hash

Every test here asserts a *separation*. If a future change lets a hash stand
in for a proof, one of these fails.
"""

from __future__ import annotations

import math
import unittest

from qomni import identity
from qomni.ir import CircuitIR, Gate


def cir(gates=None, nq=1, nc=0, phase=0.0, meta=None) -> CircuitIR:
    return CircuitIR(num_qubits=nq, num_clbits=nc,
                     gates=list(gates or [Gate("h", [0])]),
                     global_phase=phase, meta=dict(meta or {}))


class StructuralHash(unittest.TestCase):
    def test_identical_circuits_match(self):
        self.assertEqual(identity.structural_hash(cir()),
                         identity.structural_hash(cir()))

    def test_phase_changes_structural_hash(self):
        self.assertNotEqual(identity.structural_hash(cir(phase=0.0)),
                            identity.structural_hash(cir(phase=math.pi / 4)))

    def test_parameters_are_not_quantised(self):
        a = cir([Gate("rz", [0], params={"theta": 0.1234567891})])
        b = cir([Gate("rz", [0], params={"theta": 0.1234567892})])
        self.assertNotEqual(identity.structural_hash(a),
                            identity.structural_hash(b))

    def test_gate_order_matters(self):
        a = cir([Gate("h", [0]), Gate("t", [0])])
        b = cir([Gate("t", [0]), Gate("h", [0])])
        self.assertNotEqual(identity.structural_hash(a),
                            identity.structural_hash(b))

    def test_identity_gate_changes_structure(self):
        a = cir([Gate("h", [0])])
        b = cir([Gate("id", [0]), Gate("h", [0])])
        self.assertNotEqual(identity.structural_hash(a),
                            identity.structural_hash(b))


class SemanticKey(unittest.TestCase):
    def test_global_phase_is_folded_away(self):
        self.assertEqual(identity.semantic_key(cir(phase=0.0)),
                         identity.semantic_key(cir(phase=math.pi / 4)))

    def test_two_pi_is_identity(self):
        self.assertEqual(identity.semantic_key(cir(phase=0.0)),
                         identity.semantic_key(cir(phase=2 * math.pi)))

    def test_identity_gates_are_dropped(self):
        a = cir([Gate("h", [0])])
        b = cir([Gate("id", [0]), Gate("h", [0])])
        self.assertEqual(identity.semantic_key(a), identity.semantic_key(b))

    def test_barrier_is_dropped(self):
        a = cir([Gate("h", [0])])
        b = cir([Gate("h", [0]), Gate("barrier", [0])])
        self.assertEqual(identity.semantic_key(a), identity.semantic_key(b))

    def test_real_gate_change_differs(self):
        a = cir([Gate("h", [0])])
        b = cir([Gate("x", [0])])
        self.assertNotEqual(identity.semantic_key(a), identity.semantic_key(b))

    def test_parameter_change_differs(self):
        a = cir([Gate("rz", [0], params={"theta": 0.5})])
        b = cir([Gate("rz", [0], params={"theta": 0.9})])
        self.assertNotEqual(identity.semantic_key(a), identity.semantic_key(b))

    def test_gate_order_matters(self):
        a = cir([Gate("h", [0]), Gate("t", [0])])
        b = cir([Gate("t", [0]), Gate("h", [0])])
        self.assertNotEqual(identity.semantic_key(a), identity.semantic_key(b))

    def test_qubit_count_is_part_of_the_key(self):
        self.assertNotEqual(identity.semantic_key(cir(nq=1)),
                            identity.semantic_key(cir(nq=2)))


class TheSeparationItself(unittest.TestCase):
    def test_phase_only_difference_is_structural_not_semantic(self):
        a = cir(phase=0.0)
        b = cir(phase=0.5)
        self.assertNotEqual(identity.structural_hash(a),
                            identity.structural_hash(b))
        self.assertEqual(identity.semantic_key(a),
                         identity.semantic_key(b))
        self.assertTrue(identity.phase_only_difference(a, b))

    def test_phase_only_difference_requires_actually_different_phases(self):
        a = cir(phase=0.0)
        self.assertFalse(identity.phase_only_difference(a, cir(phase=0.0)))

    def test_phase_only_difference_rejects_different_gates(self):
        a = cir([Gate("h", [0])])
        b = cir([Gate("x", [0])], phase=0.5)
        self.assertFalse(identity.phase_only_difference(a, b))


class IdentityRecord(unittest.TestCase):
    def test_record_disclaims_equivalence(self):
        data = identity.identify(cir()).to_dict()
        self.assertFalse(data["proves_equivalence"])
        self.assertEqual(data["structural_hash_scope"],
                         "exact_recorded_representation")
        self.assertEqual(data["semantic_key_scope"], "dedup_heuristic_only")

    def test_record_reports_phase_facts(self):
        data = identity.identify(cir(phase=0.5)).to_dict()
        self.assertAlmostEqual(data["global_phase"], 0.5)
        self.assertFalse(data["phase_negligible"])

    def test_phase_loose_is_surfaced(self):
        data = identity.identify(cir(meta={"phase_loose": True})).to_dict()
        self.assertTrue(data["phase_loose"])


class Compare(unittest.TestCase):
    def test_identical_representation_is_still_not_a_proof(self):
        out = identity.compare(cir(), cir())
        self.assertTrue(out["structural_equal"])
        self.assertFalse(out["proven"])
        self.assertEqual(out["read_as"], "identical_representation")

    def test_same_semantic_key_is_unproven(self):
        out = identity.compare(cir(phase=0.0), cir(phase=0.5))
        self.assertFalse(out["structural_equal"])
        self.assertTrue(out["semantic_equal"])
        self.assertFalse(out["proven"])
        self.assertEqual(out["read_as"], "same_semantic_key_unproven")

    def test_different_circuits_are_unproven(self):
        out = identity.compare(cir([Gate("h", [0])]),
                               cir([Gate("x", [0])]))
        self.assertFalse(out["semantic_equal"])
        self.assertFalse(out["proven"])
        self.assertEqual(out["read_as"], "unproven")

    def test_a_proof_overrides_the_heuristics(self):
        out = identity.compare(cir([Gate("h", [0])]),
                               cir([Gate("x", [0])]),
                               verified_relation="equivalent")
        self.assertFalse(out["semantic_equal"])
        self.assertTrue(out["proven"])
        self.assertEqual(out["read_as"], "equivalent")

    def test_up_to_global_phase_is_reported_verbatim(self):
        out = identity.compare(cir(), cir(), verified_relation=
                               "equivalent_up_to_global_phase")
        self.assertEqual(out["read_as"], "equivalent_up_to_global_phase")


class PoolDedup(unittest.TestCase):
    def test_pool_merges_by_semantic_key(self):
        from qomni import candidate_manager
        proposals = [
            ("a", "e1", cir(phase=0.0)),
            ("b", "e2", cir(phase=0.3)),
            ("c", "e3", cir([Gate("x", [0])])),
        ]
        pool = candidate_manager.collect(proposals, "balanced")
        self.assertEqual(len(pool), 2)

    def test_merged_candidate_keeps_a_structural_hash(self):
        from qomni import candidate_manager
        pool = candidate_manager.collect([("a", "e", cir())], "balanced")
        self.assertEqual(len(pool[0].structural), 64)

    def test_brief_declares_dedup_scope(self):
        from qomni import candidate_manager
        pool = candidate_manager.collect([("a", "e", cir())], "balanced")
        brief = pool[0].brief()
        self.assertEqual(brief["identity_scope"], "dedup_heuristic_only")
        self.assertIn("structural", brief)


class PipelineReport(unittest.TestCase):
    def test_report_names_the_dedup_basis(self):
        import json
        from tempfile import TemporaryDirectory
        from pathlib import Path

        from qomni.pipeline import run_pipeline

        sample = Path(__file__).resolve().parent.parent / "samples" / "clifford_t.qasm"
        with TemporaryDirectory() as tmp:
            report = run_pipeline(str(sample), verify=False, out_dir=tmp)
            data = json.loads(Path(report["artifacts"]["candidates"]).read_text())
        self.assertEqual(data["dedup"], "semantic_key")
        self.assertEqual(data["identity_scope"], "dedup_heuristic_only")
        self.assertIn("proposed", data)
        self.assertIn("kept", data)
        self.assertLessEqual(data["kept"], data["proposed"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
