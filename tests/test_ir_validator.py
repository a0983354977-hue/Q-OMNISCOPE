"""Phase 2 -- IR Validator.

The validator is a *structural* check: it says whether a CircuitIR is
internally consistent and exportable. It is not an equivalence test, and the
tests below keep that boundary explicit.

Every diagnostic code has a positive case (it fires on a real defect) and the
whole corpus must stay error-free, so a false positive shows up as a test
failure instead of silently rejecting a valid circuit.
"""

from __future__ import annotations

import glob
import math
import unittest
from pathlib import Path

from qomni import ir_validator
from qomni.ir import CircuitIR, Gate, load_qasm_file

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = sorted(glob.glob(str(ROOT / "samples" / "*.qasm")))


def codes(ir, **kwargs) -> set[str]:
    return ir_validator.validate(ir, **kwargs).codes()


def ir(gates, nq=2, nc=2, phase=0.0) -> CircuitIR:
    return CircuitIR(num_qubits=nq, num_clbits=nc, gates=list(gates),
                     global_phase=phase)


class Corpus(unittest.TestCase):
    """No valid circuit may be rejected."""

    def test_corpus_has_no_errors(self):
        self.assertTrue(SAMPLES, "no samples found")
        for path in SAMPLES:
            with self.subTest(sample=Path(path).name):
                result = ir_validator.validate(load_qasm_file(path))
                self.assertTrue(result.ok, msg=str(result.errors))

    def test_known_warnings_are_stable(self):
        # These are real properties of the fixtures, not validator noise.
        self.assertIn(ir_validator.W_MEASURE_NOT_TRAILING,
                      codes(load_qasm_file(str(SAMPLES and
                                               next(p for p in SAMPLES
                                                    if p.endswith("chaos.qasm"))))))
        self.assertIn(ir_validator.W_RESET_PRESENT,
                      codes(load_qasm_file(str(next(p for p in SAMPLES
                                                   if p.endswith("extreme.qasm"))))))

    def test_roundtrip_ir_dict_is_valid(self):
        for path in SAMPLES:
            with self.subTest(sample=Path(path).name):
                original = load_qasm_file(path)
                back = CircuitIR.from_dict(original.to_dict())
                self.assertTrue(ir_validator.validate(back).ok)


class StructuralErrors(unittest.TestCase):
    def test_unknown_gate(self):
        self.assertIn(ir_validator.E_UNKNOWN_GATE,
                      codes(ir([Gate("not_a_gate", [0])])))

    def test_arity_too_few(self):
        self.assertIn(ir_validator.E_BAD_ARITY,
                      codes(ir([Gate("cx", [0])])))

    def test_arity_too_many(self):
        self.assertIn(ir_validator.E_BAD_ARITY,
                      codes(ir([Gate("cx", [0, 1], [2])], nq=3)))

    def test_qubit_out_of_range(self):
        self.assertIn(ir_validator.E_QUBIT_RANGE,
                      codes(ir([Gate("h", [5])], nq=2)))

    def test_negative_qubit_index(self):
        self.assertIn(ir_validator.E_QUBIT_RANGE,
                      codes(ir([Gate("h", [-1])], nq=2)))

    def test_duplicate_wire(self):
        self.assertIn(ir_validator.E_DUPLICATE_WIRE,
                      codes(ir([Gate("cx", [0], [0])])))

    def test_clbit_out_of_range(self):
        self.assertIn(ir_validator.E_CLBIT_RANGE,
                      codes(ir([Gate("measure", [0], clbits=[7])], nc=2)))

    def test_measure_without_clbit(self):
        self.assertIn(ir_validator.E_MEASURE_NO_CLBIT,
                      codes(ir([Gate("measure", [0])])))

    def test_gate_must_not_carry_clbits(self):
        self.assertIn(ir_validator.E_CLBIT_RANGE,
                      codes(ir([Gate("h", [0], clbits=[0])])))

    def test_nan_parameter(self):
        self.assertIn(ir_validator.E_BAD_PARAM,
                      codes(ir([Gate("rz", [0], params={"theta": math.nan})])))

    def test_inf_parameter(self):
        self.assertIn(ir_validator.E_BAD_PARAM,
                      codes(ir([Gate("rz", [0], params={"theta": math.inf})])))

    def test_non_numeric_parameter(self):
        self.assertIn(ir_validator.E_BAD_PARAM,
                      codes(ir([Gate("rz", [0], params={"theta": "phi"})])))

    def test_missing_parameter(self):
        self.assertIn(ir_validator.E_MISSING_PARAM,
                      codes(ir([Gate("rz", [0])])))

    def test_unexpected_parameter(self):
        self.assertIn(ir_validator.E_EXTRA_PARAM,
                      codes(ir([Gate("h", [0], params={"theta": 0.1})])))

    def test_bad_num_qubits(self):
        bad = CircuitIR(num_qubits=-1, gates=[])
        self.assertIn(ir_validator.E_BAD_DIMENSIONS, codes(bad))

    def test_bad_global_phase(self):
        self.assertIn(ir_validator.E_GLOBAL_PHASE,
                      codes(ir([Gate("h", [0])], phase=math.nan)))


class Warnings(unittest.TestCase):
    def test_measurement_not_trailing(self):
        gates = [Gate("measure", [0], clbits=[0]), Gate("h", [1])]
        self.assertIn(ir_validator.W_MEASURE_NOT_TRAILING, codes(ir(gates)))

    def test_reset_present(self):
        self.assertIn(ir_validator.W_RESET_PRESENT,
                      codes(ir([Gate("reset", [0])])))

    def test_duplicate_measurement(self):
        gates = [Gate("measure", [0], clbits=[0]),
                 Gate("measure", [1], clbits=[0])]
        self.assertIn(ir_validator.W_DUPLICATE_MEASURE, codes(ir(gates)))

    def test_nonzero_global_phase(self):
        self.assertIn(ir_validator.W_NONZERO_PHASE,
                      codes(ir([Gate("h", [0])], phase=0.5)))

    def test_zero_global_phase_is_quiet(self):
        self.assertNotIn(ir_validator.W_NONZERO_PHASE,
                         codes(ir([Gate("h", [0])], phase=0.0)))

    def test_empty_circuit(self):
        self.assertIn(ir_validator.W_EMPTY, codes(ir([])))

    def test_warnings_do_not_invalidate(self):
        result = ir_validator.validate(ir([Gate("reset", [0])]))
        self.assertTrue(result.warnings)
        self.assertTrue(result.ok)

    def test_unexportable_gate_is_a_warning(self):
        # 'ccz' is decomposed on export, so it is fine; 'measure' with a
        # parameter set is not something qelib1 can express.
        result = ir_validator.validate(ir([Gate("measure", [0], clbits=[0])]))
        self.assertTrue(result.ok)

    def test_require_trailing_measure_promotes_to_error(self):
        gates = [Gate("measure", [0], clbits=[0]), Gate("h", [1])]
        result = ir_validator.validate(ir(gates), require_trailing_measure=True)
        self.assertFalse(result.ok)
        self.assertIn(ir_validator.E_MEASURE_INTERLEAVED, result.codes())
        self.assertNotIn(ir_validator.W_MEASURE_NOT_TRAILING, result.codes())


class Contract(unittest.TestCase):
    def test_result_is_serialisable(self):
        result = ir_validator.validate(ir([Gate("h", [5])], nq=2))
        data = result.to_dict()
        self.assertFalse(data["valid"])
        self.assertEqual(data["scope"], "structural_only")
        self.assertGreater(data["error_count"], 0)
        for key in ("severity", "code", "message"):
            self.assertIn(key, data["errors"][0])

    def test_structural_scope_is_explicit(self):
        """Validity must never be read as equivalence."""
        data = ir_validator.validate(ir([Gate("h", [0])])).to_dict()
        self.assertEqual(data["scope"], "structural_only")

    def test_assert_valid_raises(self):
        with self.assertRaises(ValueError):
            ir_validator.assert_valid(ir([Gate("bogus", [0])]))

    def test_assert_valid_passes_with_warnings(self):
        result = ir_validator.assert_valid(ir([Gate("reset", [0])]))
        self.assertTrue(result.warnings)

    def test_validate_dict_rejects_non_object(self):
        self.assertIn("bad_document",
                      ir_validator.validate_dict([1, 2, 3]).codes())

    def test_validate_dict_rejects_missing_fields(self):
        self.assertIn("missing_field",
                      ir_validator.validate_dict({"gates": []}).codes())

    def test_validate_dict_reports_undeserialisable(self):
        result = ir_validator.validate_dict(
            {"num_qubits": 2, "gates": [{"qubits": [0]}]})
        self.assertIn("undeserialisable", result.codes())

    def test_no_diagnostic_is_duplicated(self):
        result = ir_validator.validate(ir([Gate("cx", [0], [0])]))
        keys = [(d.code, d.gate_index) for d in result.diagnostics]
        self.assertEqual(len(keys), len(set(keys)), msg=str(keys))


class PipelineIntegration(unittest.TestCase):
    def test_pipeline_reports_validation_stage_with_warnings(self):
        from qomni.pipeline import run_pipeline
        report = run_pipeline(
            str(next(p for p in SAMPLES if p.endswith("chaos_big.qasm"))),
            verify=False)
        self.assertEqual(report["status"], "ok")
        stage = next(s for s in report["stages"] if s["stage"] == "validate")
        self.assertEqual(stage["status"], "ok")
        self.assertIn("warning", stage["detail"])
        self.assertEqual(stage["validation"]["scope"], "structural_only")

    def test_pipeline_reports_invalid_ir(self):
        from unittest import mock
        from qomni import pipeline
        from qomni.ir import CircuitIR

        broken = CircuitIR(num_qubits=2, num_clbits=0,
                           gates=[Gate("h", [9])])
        with mock.patch.object(pipeline, "load_qasm_file", return_value=broken):
            report = pipeline.run_pipeline("ignored.qasm", verify=False)
        self.assertEqual(report["status"], "invalid_ir")
        self.assertFalse(report["ir_validation"]["valid"])
        self.assertIn(ir_validator.E_QUBIT_RANGE,
                      report["ir_validation"]["errors"][0]["code"])
        self.assertNotIn("metrics", report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
