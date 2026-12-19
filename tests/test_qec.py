"""Phase 7 verification tests for the QEC engine (real Stim / PyMatching / Sinter)."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qomni.qec import (
    SCHEMA_VERSION,
    STATUSES,
    SpecValidationError,
    compute_statistics,
    create_experiment_spec,
    dem_artifact,
    dem_engine,
    dem_validator,
    evidence,
    experiment,
    experiment_resume,
    experiment_runner,
    matching_adapter,
    sampling_engine,
    statistics,
    stim_builder,
    stim_engine,
)
from qomni.qec.circuit_validator import CircuitValidationError, validate_circuit
from qomni.qec.decoder_engine import DecoderEngineError, PyMatchingDecoder
from qomni.qec.decoder_validator import DecoderValidationError
from qomni.qec.matching_adapter import MatchingGraphError
from qomni.qec._deps import DependencyUnavailable

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "qec"


def make_spec(**overrides):
    params = dict(
        experiment_id="qec-test",
        experiment_name="rotated_surface_code_memory",
        basis="z",
        distance=3,
        rounds=3,
        p=0.005,
        requested_shots=40,
        maximum_errors=None,
        batch_size=16,
        worker_count=1,
        random_seed=7,
    )
    params.update(overrides)
    return create_experiment_spec(**params)


class SpecTests(unittest.TestCase):
    def test_valid_fixture_passes_python_validator(self):
        spec = experiment.load_spec_file(FIXTURES / "valid_experiment.json")
        self.assertEqual(experiment.validate_spec(spec), [])

    def test_schema_required_fields_match_python_contract(self):
        schema = json.loads((ROOT / "schemas" / "qec_experiment.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["required"], list(experiment.REQUIRED_FIELDS))
        self.assertEqual(schema["properties"]["schema_version"]["const"], SCHEMA_VERSION)
        self.assertEqual(set(schema["properties"]["completion_status"]["enum"]) - {None}, set(STATUSES))

    def test_missing_field_fixture_fails(self):
        spec = experiment.load_spec_file(FIXTURES / "invalid_missing_seed.json")
        issues = experiment.validate_spec(spec)
        self.assertTrue(any(i["code"] == "missing_field" and i["field"] == "random_seed" for i in issues))

    def test_schema_version_fixture_is_unsupported(self):
        spec = experiment.load_spec_file(FIXTURES / "invalid_schema_version.json")
        issues = experiment.validate_spec(spec)
        self.assertTrue(any(i["code"] == "schema_version_incompatible" and i["severity"] == "unsupported" for i in issues))

    def test_noise_probability_fixture_fails(self):
        spec = experiment.load_spec_file(FIXTURES / "invalid_noise_probability.json")
        issues = experiment.validate_spec(spec)
        self.assertTrue(any(i["code"] == "invalid_probability" for i in issues))

    def test_unsupported_channel_fixture_is_unsupported(self):
        spec = experiment.load_spec_file(FIXTURES / "invalid_unsupported_channel.json")
        issues = experiment.validate_spec(spec)
        self.assertTrue(any(i["code"] == "unsupported_noise_channel" and i["severity"] == "unsupported" for i in issues))

    def test_invalid_json_spec_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(SpecValidationError) as ctx:
                experiment.load_spec_file(path)
            self.assertEqual(ctx.exception.issues[0]["code"], "invalid_json")

    def test_even_distance_and_unknown_decoder_rejected(self):
        spec = make_spec()
        bad_distance = copy.deepcopy(spec)
        bad_distance["code_distance"] = 4
        issues = experiment.validate_spec(bad_distance)
        self.assertTrue(any(i["code"] == "invalid_distance" for i in issues))

        bad_decoder = copy.deepcopy(spec)
        bad_decoder["decoder_name"] = "greedy"
        issues = experiment.validate_spec(bad_decoder)
        self.assertTrue(any(i["code"] == "unsupported_decoder" for i in issues))

    def test_create_spec_derives_real_circuit_values(self):
        spec = make_spec()
        self.assertEqual(experiment.validate_spec(spec, require_circuit_binding=True), [])
        self.assertGreater(spec["detector_count"], 0)
        self.assertEqual(spec["observable_count"], 1)
        self.assertEqual(len(spec["circuit_hash"]), 64)
        self.assertEqual(spec["source_type"], "REAL_SIMULATION")
        self.assertEqual(spec["completion_status"], "CREATED")
        again = make_spec()
        self.assertEqual(spec["circuit_hash"], again["circuit_hash"])

    def test_missing_important_parameter_is_not_defaulted(self):
        spec = make_spec()
        del spec["random_seed"]
        with self.assertRaises(SpecValidationError) as ctx:
            experiment.assert_valid(spec)
        self.assertEqual(ctx.exception.issues[0]["field"], "random_seed")


class StimTests(unittest.TestCase):
    def test_build_and_validate_real_rotated_memory_x_and_z(self):
        for source in ("builtin:rotated_memory_x", "builtin:rotated_memory_z"):
            spec = make_spec()
            spec["circuit_source"] = source
            spec["detector_count"] = None
            spec["observable_count"] = None
            spec["circuit_hash"] = None
            circuit = stim_builder.build_circuit_from_spec(spec)
            info = validate_circuit(circuit)
            self.assertEqual(info["observable_count"], 1)
            self.assertGreater(info["detector_count"], 0)

    def test_non_clifford_t_gate_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t_gate.stim"
            path.write_text("H 0\nT 0\nM 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]\n", encoding="utf-8")
            spec = experiment.load_spec_file(FIXTURES / "valid_experiment.json")
            spec["circuit_source"] = f"file:{path}"
            spec["detector_count"] = None
            spec["observable_count"] = None
            spec["circuit_hash"] = None
            with self.assertRaises(stim_builder.CircuitBuildError) as ctx:
                stim_builder.build_circuit_from_spec(spec)
            self.assertTrue(ctx.exception.unsupported)
            self.assertIn(ctx.exception.code, ("invalid_circuit", "unsupported_non_clifford_gate"))

    def test_circuit_without_detectors_is_rejected(self):
        stim = __import__("stim")
        circuit = stim.Circuit("H 0\nM 0\nOBSERVABLE_INCLUDE(0) rec[-1]")
        with self.assertRaises(CircuitValidationError) as ctx:
            validate_circuit(circuit)
        self.assertEqual(ctx.exception.code, "invalid_detector_declaration")

    def test_detector_count_mismatch_is_rejected(self):
        spec = make_spec()
        spec["detector_count"] = spec["detector_count"] + 1
        spec["circuit_hash"] = None
        with self.assertRaises(stim_builder.CircuitBuildError) as ctx:
            stim_builder.build_circuit_from_spec(spec)
        self.assertEqual(ctx.exception.code, "detector_count_mismatch")

    def test_sampling_is_seeded_and_shapes_match(self):
        spec = make_spec(p=0.05, requested_shots=10)
        circuit, _ = stim_builder.build_circuit_with_hash(spec)
        engine = stim_engine.StimEngine(circuit)
        dets_a, obs_a = engine.sample(20, seed=123)
        dets_b, obs_b = engine.sample(20, seed=123)
        dets_c, _ = engine.sample(20, seed=124)
        import numpy as np
        self.assertEqual(dets_a.shape, (20, circuit.num_detectors))
        self.assertEqual(obs_a.shape, (20, circuit.num_observables))
        self.assertEqual(dets_a.dtype, np.bool_)
        self.assertTrue(np.array_equal(dets_a, dets_b))
        self.assertTrue(np.array_equal(obs_a, obs_b))
        self.assertFalse(np.array_equal(dets_a, dets_c))

    def test_missing_stim_returns_unsupported(self):
        spec = make_spec()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("qomni.qec.stim_builder.require",
                            side_effect=DependencyUnavailable("stim")):
                report = experiment_runner.run_experiment(spec, out_dir=tmp)
            self.assertEqual(report["status"], "UNSUPPORTED")
            self.assertEqual(report["failure_reason"]["code"], "stim_unavailable")


class DemTests(unittest.TestCase):
    def test_valid_dem_counts_hash_and_roundtrip(self):
        spec = make_spec()
        circuit, _ = stim_builder.build_circuit_with_hash(spec)
        dem, meta = dem_engine.generate_dem(circuit, decompose_errors=True)
        self.assertTrue(meta["decompose_errors"])
        report = dem_validator.validate_dem(
            dem,
            expected_detectors=spec["detector_count"],
            expected_observables=spec["observable_count"],
        )
        self.assertTrue(report["graphlike"])
        self.assertGreater(report["num_error_mechanisms"], 0)
        text = dem_artifact.dem_text(dem)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "circuit.dem"
            h1 = dem_artifact.write_dem(path, dem)
            loaded = dem_artifact.load_dem(path)
            h2 = dem_artifact.hash if False else dem_artifact.dem_hash(dem_artifact.dem_text(loaded))
            self.assertEqual(h1, h2)
            self.assertEqual(h1, dem_artifact.dem_hash(text))

    def test_invalid_dem_syntax_fails(self):
        with self.assertRaises(dem_validator.DemValidationError) as ctx:
            dem_validator.parse_dem_text("this is not a detector error model !!!")
        self.assertEqual(ctx.exception.code, "invalid_dem_syntax")

    def test_dem_count_mismatches_fail(self):
        spec = make_spec()
        circuit, _ = stim_builder.build_circuit_with_hash(spec)
        dem, _ = dem_engine.generate_dem(circuit, decompose_errors=True)
        with self.assertRaises(dem_validator.DemValidationError) as ctx:
            dem_validator.validate_dem(dem, expected_detectors=spec["detector_count"] + 1)
        self.assertEqual(ctx.exception.code, "dem_detector_count_mismatch")
        with self.assertRaises(dem_validator.DemValidationError) as ctx:
            dem_validator.validate_dem(dem, expected_observables=spec["observable_count"] + 1)
        self.assertEqual(ctx.exception.code, "dem_observable_count_mismatch")

    def test_hyperedge_is_detected_and_reported_unsupported(self):
        stim = __import__("stim")
        dem = stim.DetectorErrorModel("error(0.1) D0 D1 D2 L0")
        with self.assertRaises(dem_validator.DemValidationError) as ctx:
            dem_validator.validate_dem(dem, require_graphlike=True)
        exc = ctx.exception
        self.assertEqual(exc.code, "hyperedge_error_mechanism")
        self.assertTrue(exc.unsupported)
        self.assertTrue(exc.diagnostics)
        self.assertEqual(exc.diagnostics[0]["detectors"], [0, 1, 2])


class DecoderTests(unittest.TestCase):
    def test_real_pymatching_decoding_and_comparison(self):
        spec = make_spec(p=0.02)
        circuit, _ = stim_builder.build_circuit_with_hash(spec)
        dem, _ = dem_engine.generate_dem(circuit, decompose_errors=True)
        decoder = PyMatchingDecoder(dem, spec)
        self.assertEqual(decoder.graph_info["num_nodes"], circuit.num_detectors)
        engine = stim_engine.StimEngine(circuit)
        dets, obs = engine.sample(50, seed=11)
        result = decoder.compare(dets, obs)
        self.assertEqual(result["shots"], 50)
        import numpy as np
        expected_failures = int((np.asarray(result["predicted"], dtype=bool) != np.asarray(obs, dtype=bool)).any(axis=1).sum())
        self.assertEqual(result["logical_failures"], expected_failures)
        self.assertEqual(len(result["rows"]), 50)
        first = result["rows"][0]
        self.assertIn("actual_observables", first)
        self.assertIn("predicted_observables", first)

    def test_syndrome_dimension_mismatch_rejected(self):
        spec = make_spec()
        circuit, _ = stim_builder.build_circuit_with_hash(spec)
        dem, _ = dem_engine.generate_dem(circuit, decompose_errors=True)
        decoder = PyMatchingDecoder(dem, spec)
        import numpy as np
        bad = np.zeros((4, circuit.num_detectors + 1), dtype=bool)
        with self.assertRaises(DecoderValidationError) as ctx:
            decoder.decode(bad)
        self.assertEqual(ctx.exception.code, "syndrome_dimension_mismatch")

    def test_observable_dimension_mismatch_rejected(self):
        spec = make_spec()
        circuit, _ = stim_builder.build_circuit_with_hash(spec)
        dem, _ = dem_engine.generate_dem(circuit, decompose_errors=True)
        decoder = PyMatchingDecoder(dem, spec)
        import numpy as np
        dets = np.zeros((4, circuit.num_detectors), dtype=bool)
        with self.assertRaises(DecoderValidationError) as ctx:
            decoder.compare(dets, np.zeros((4, 2), dtype=bool))
        self.assertEqual(ctx.exception.code, "observable_dimension_mismatch")

    def test_invalid_matching_graph_rejected(self):
        with self.assertRaises(MatchingGraphError) as ctx:
            matching_adapter.build_matching("not a detector error model", enable_correlations=False)
        self.assertEqual(ctx.exception.code, "decoder_incompatible_dem")

    def test_missing_pymatching_returns_unsupported(self):
        spec = make_spec()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("qomni.qec.matching_adapter.require",
                            side_effect=DependencyUnavailable("pymatching")):
                report = experiment_runner.run_experiment(spec, out_dir=tmp)
            self.assertEqual(report["status"], "UNSUPPORTED")
            self.assertEqual(report["failure_reason"]["code"], "pymatching_unavailable")


class StatisticsTests(unittest.TestCase):
    def test_wilson_interval(self):
        stats = compute_statistics(5, 100)
        self.assertEqual(stats["statistical_method"], "wilson")
        self.assertEqual(stats["logical_error_rate"], 0.05)
        low, high = stats["confidence_interval"]
        self.assertLess(low, 0.05)
        self.assertGreater(high, 0.05)
        self.assertAlmostEqual(low, 0.0215, delta=0.001)
        self.assertAlmostEqual(high, 0.1118, delta=0.001)

    def test_zero_errors_uses_rule_of_three_not_zero_risk(self):
        stats = compute_statistics(0, 1000)
        self.assertTrue(stats["zero_errors"])
        self.assertEqual(stats["statistical_method"], "rule_of_three")
        self.assertEqual(stats["confidence_interval"][0], 0.0)
        self.assertGreater(stats["confidence_interval"][1], 0.0)
        self.assertAlmostEqual(stats["confidence_interval"][1], 3.0 / 1000, delta=1e-5)

    def test_more_shots_shrinks_zero_error_upper_bound(self):
        small = compute_statistics(0, 100)["confidence_interval"][1]
        large = compute_statistics(0, 400)["confidence_interval"][1]
        self.assertLess(large, small)

    def test_invalid_counts_raise(self):
        with self.assertRaises(statistics.StatisticsError):
            compute_statistics(2, 1)
        with self.assertRaises(statistics.StatisticsError):
            compute_statistics(0, 0)


class SinterTests(unittest.TestCase):
    def test_normal_sampling_and_error_limit(self):
        spec = make_spec(requested_shots=50, maximum_errors=None)
        circuit, _ = stim_builder.build_circuit_with_hash(spec)
        with tempfile.TemporaryDirectory() as tmp:
            resume = Path(tmp) / "resume.csv"
            result = sampling_engine.run_sinter_sampling(circuit, spec, resume_path=resume)
            self.assertEqual(result["actual_shots"], 50)
            self.assertFalse(result["interrupted"])
            reread = sampling_engine.read_resume_csv(resume)
            self.assertEqual(reread["actual_shots"], result["actual_shots"])
            self.assertEqual(reread["actual_errors"], result["actual_errors"])

        spec_err = make_spec(p=0.1, requested_shots=1000, maximum_errors=1)
        circuit_err, _ = stim_builder.build_circuit_with_hash(spec_err)
        with tempfile.TemporaryDirectory() as tmp:
            result = sampling_engine.run_sinter_sampling(
                circuit_err, spec_err, resume_path=Path(tmp) / "resume.csv"
            )
            self.assertGreaterEqual(result["actual_errors"], 1)
            self.assertLess(result["actual_shots"], 1000)

    def test_missing_sinter_returns_unsupported(self):
        spec = make_spec(requested_shots=10)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("qomni.qec.sampling_engine.require",
                            side_effect=DependencyUnavailable("sinter")):
                report = experiment_runner.run_experiment(spec, out_dir=tmp)
            self.assertEqual(report["status"], "UNSUPPORTED")
            self.assertEqual(report["failure_reason"]["code"], "sinter_unavailable")

    def test_interruption_and_resume_preserve_parameters(self):
        spec = make_spec(requested_shots=80, random_seed=21)
        with tempfile.TemporaryDirectory() as tmp:
            report = experiment_runner.run_experiment(spec, out_dir=tmp, stop_after_shots=30)
            self.assertEqual(report["status"], "INCOMPLETE")
            self.assertEqual(report["experiment"]["actual_shots"], 30)
            stored = json.loads((Path(tmp) / "experiment.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["completion_status"], "INCOMPLETE")

            resumed = experiment_resume.resume_experiment(tmp)
            self.assertEqual(resumed["status"], "COMPLETED")
            self.assertEqual(resumed["experiment"]["actual_shots"], 80)
            self.assertEqual(resumed["experiment"]["requested_shots"], 80)
            self.assertEqual(resumed["experiment"]["random_seed"], 21)
            recomputed = statistics.recompute_from_resume_csv(str(Path(tmp) / "sinter_resume.csv"))
            self.assertEqual(recomputed["actual_shots"], resumed["experiment"]["actual_shots"])
            self.assertEqual(recomputed["actual_errors"], resumed["experiment"]["actual_errors"])
            self.assertTrue(evidence.verify_checksums(tmp)["valid"])


class FaultInjectionTests(unittest.TestCase):
    def test_wrong_detector_and_observable_counts_fail(self):
        spec = make_spec()
        bad_det = copy.deepcopy(spec)
        bad_det["detector_count"] = spec["detector_count"] + 1
        bad_det["circuit_hash"] = None
        with tempfile.TemporaryDirectory() as tmp:
            report = experiment_runner.run_experiment(bad_det, out_dir=tmp)
            self.assertEqual(report["status"], "FAILED")
            self.assertEqual(report["failure_reason"]["code"], "detector_count_mismatch")
        bad_obs = copy.deepcopy(spec)
        bad_obs["observable_count"] = 2
        bad_obs["circuit_hash"] = None
        with tempfile.TemporaryDirectory() as tmp:
            report = experiment_runner.run_experiment(bad_obs, out_dir=tmp)
            self.assertEqual(report["status"], "FAILED")
            self.assertEqual(report["failure_reason"]["code"], "observable_count_mismatch")

    def test_schema_version_incompatible_fixture_as_experiment_unsupported(self):
        spec = experiment.load_spec_file(FIXTURES / "invalid_schema_version.json")
        with tempfile.TemporaryDirectory() as tmp:
            report = experiment_runner.run_experiment(spec, out_dir=tmp)
            self.assertEqual(report["status"], "UNSUPPORTED")
            self.assertEqual(report["failure_reason"]["code"], "schema_version_incompatible")

    def test_invalid_stim_file_fails_experiment(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.stim"
            bad.write_text("H 0\nT 0\nM 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]\n", encoding="utf-8")
            spec = make_spec()
            spec["circuit_source"] = f"file:{bad}"
            spec["detector_count"] = None
            spec["observable_count"] = None
            spec["circuit_hash"] = None
            report = experiment_runner.run_experiment(spec, out_dir=Path(tmp) / "run")
            self.assertEqual(report["status"], "UNSUPPORTED")
            self.assertEqual(report["failure_reason"]["code"], "invalid_circuit")

    def test_corrupted_record_and_missing_artifacts(self):
        spec = make_spec(requested_shots=30)
        with tempfile.TemporaryDirectory() as tmp:
            report = experiment_runner.run_experiment(spec, out_dir=tmp, stop_after_shots=10)
            self.assertEqual(report["status"], "INCOMPLETE")
            config_path = Path(tmp) / "configuration.json"
            original = config_path.read_text(encoding="utf-8")
            corrupted = json.loads(original)
            corrupted["random_seed"] = 999
            config_path.write_text(json.dumps(corrupted), encoding="utf-8")
            with self.assertRaises(experiment_resume.ResumeError) as ctx:
                experiment_resume.resume_experiment(tmp)
            self.assertEqual(ctx.exception.code, "record_corrupted")
            config_path.write_text(original, encoding="utf-8")

            resume_path = Path(tmp) / "sinter_resume.csv"
            saved_resume = resume_path.read_text(encoding="utf-8")
            resume_path.write_text("garbage\n1,2,3\n", encoding="utf-8")
            with self.assertRaises(experiment_resume.ResumeError) as ctx:
                experiment_resume.resume_experiment(tmp)
            self.assertEqual(ctx.exception.code, "record_corrupted")
            resume_path.write_text(saved_resume, encoding="utf-8")

            resume_path.unlink()
            with self.assertRaises(experiment_resume.ResumeError) as ctx:
                experiment_resume.resume_experiment(tmp)
            self.assertEqual(ctx.exception.code, "artifact_missing")
            resume_path.write_text(saved_resume, encoding="utf-8")

            dem_file = Path(tmp) / "circuit.dem"
            dem_file.write_text("tampered", encoding="utf-8")
            verification = evidence.verify_checksums(tmp)
            self.assertFalse(verification["valid"])
            self.assertTrue(any(i["code"] == "checksum_mismatch" and i["file"] == "circuit.dem"
                                for i in verification["issues"]))


class EndToEndTests(unittest.TestCase):
    def test_noiseless_experiment_has_zero_errors_with_upper_bound(self):
        spec = make_spec(p=0.0, requested_shots=60)
        with tempfile.TemporaryDirectory() as tmp:
            report = experiment_runner.run_experiment(spec, out_dir=tmp)
            self.assertEqual(report["status"], "COMPLETED")
            self.assertEqual(report["direct_decode"]["logical_failures"], 0)
            self.assertEqual(report["statistics"]["actual_errors"], 0)
            self.assertTrue(report["statistics"]["zero_errors"])
            self.assertEqual(report["statistics"]["statistical_method"], "rule_of_three")
            self.assertGreater(report["statistics"]["confidence_interval"][1], 0.0)
            self.assertEqual(report["experiment"]["completion_status"], "COMPLETED")

    def test_noise_trend_and_cross_module_consistency(self):
        low_spec = make_spec(experiment_id="low-p", p=0.001, requested_shots=300)
        high_spec = make_spec(experiment_id="high-p", p=0.03, requested_shots=300)
        with tempfile.TemporaryDirectory() as tmp:
            low = experiment_runner.run_experiment(low_spec, out_dir=Path(tmp) / "low")
            high = experiment_runner.run_experiment(high_spec, out_dir=Path(tmp) / "high")
            self.assertEqual(low["status"], "COMPLETED")
            self.assertEqual(high["status"], "COMPLETED")
            self.assertGreater(high["experiment"]["actual_errors"], low["experiment"]["actual_errors"])

            for report, directory in ((low, Path(tmp) / "low"), (high, Path(tmp) / "high")):
                exp = report["experiment"]
                # Cross-module dimensions: DEM detector count == circuit == spec.
                stim_text = (directory / "circuit.stim").read_text(encoding="utf-8")
                stim = __import__("stim")
                self.assertEqual(stim.Circuit(stim_text).num_detectors, exp["detector_count"])
                self.assertEqual(stim.Circuit(stim_text).num_observables, exp["observable_count"])
                # Direct decode shots/rows agree with report (capped verification shots).
                self.assertEqual(report["direct_decode"]["shots"], min(exp["requested_shots"], 256))
                rows = (directory / "sampling.csv").read_text(encoding="utf-8").strip().splitlines()
                self.assertEqual(len(rows) - 1, report["direct_decode"]["shots"])
                # Statistics recomputable from resume CSV.
                recomputed = statistics.recompute_from_resume_csv(str(directory / "sinter_resume.csv"))
                self.assertEqual(recomputed["actual_shots"], exp["actual_shots"])
                self.assertEqual(recomputed["actual_errors"], exp["actual_errors"])
                self.assertTrue(evidence.verify_checksums(directory)["valid"])

    def test_benchmark_distances_and_rounds_baseline(self):
        cases = [
            ("x", 3, 3, 0.001), ("z", 3, 3, 0.005),
            ("z", 5, 5, 0.005), ("z", 7, 7, 0.005),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for basis, distance, rounds, p in cases:
                spec = make_spec(
                    experiment_id=f"bench-{basis}-d{distance}-r{rounds}-p{p}",
                    basis=basis, distance=distance, rounds=rounds, p=p,
                    requested_shots=16, batch_size=8,
                )
                report = experiment_runner.run_experiment(spec, out_dir=Path(tmp) / spec["experiment_id"])
                self.assertEqual(report["status"], "COMPLETED", report.get("failure_reason"))
                self.assertEqual(report["source_type"], "REAL_SIMULATION")
                self.assertEqual(report["experiment"]["code_distance"], distance)
                self.assertEqual(report["experiment"]["rounds"], rounds)
                self.assertEqual(report["experiment"]["actual_shots"], 16)

    def test_cli_end_to_end_and_evidence_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "run"
            latest = Path(tmp) / "latest-qec-report.json"
            proc = subprocess.run(
                [
                    sys.executable, "-m", "qomni", "qec", "run",
                    "--basis", "z", "--distance", "3", "--rounds", "3",
                    "--p", "0.005", "--shots", "32", "--batch-size", "16",
                    "--workers", "1", "--seed", "5",
                    "--out-dir", str(out_dir), "--latest-report", str(latest), "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["status"], "COMPLETED")
            self.assertEqual(report["source_type"], "REAL_SIMULATION")
            exp = report["experiment"]
            for field in ("experiment_id", "code_distance", "rounds", "noise_model_id",
                          "decoder_name", "actual_shots", "actual_errors",
                          "logical_error_rate", "confidence_interval", "completion_status"):
                self.assertIn(field, exp)
            self.assertIsNotNone(exp["logical_error_rate"])
            self.assertIsNotNone(exp["confidence_interval"])
            for name in ("experiment.json", "configuration.json", "circuit.stim", "circuit.dem",
                         "sampling.csv", "sinter_resume.csv", "report.json", "execution.log",
                         "dependency_versions.json", "checksums.json"):
                self.assertTrue((out_dir / name).exists(), name)
            self.assertTrue(latest.exists())
            latest_doc = json.loads(latest.read_text(encoding="utf-8"))
            self.assertEqual(latest_doc["status"], "COMPLETED")

            verify = subprocess.run(
                [sys.executable, "-m", "qomni", "qec", "verify-evidence",
                 "--experiment-dir", str(out_dir), "--json"],
                cwd=str(ROOT), capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

            (out_dir / "circuit.stim").write_text("tampered\n", encoding="utf-8")
            verify_bad = subprocess.run(
                [sys.executable, "-m", "qomni", "qec", "verify-evidence",
                 "--experiment-dir", str(out_dir), "--json"],
                cwd=str(ROOT), capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(verify_bad.returncode, 1)

    def test_cli_rejects_invalid_distance(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [
                    sys.executable, "-m", "qomni", "qec", "run",
                    "--distance", "2", "--rounds", "3", "--p", "0.001", "--shots", "10",
                    "--out-dir", str(Path(tmp) / "run"), "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, timeout=60,
            )
            self.assertNotEqual(proc.returncode, 0)
            payload = json.loads(proc.stdout)
            self.assertIn(payload["status"], ("FAILED", "UNSUPPORTED"))
            self.assertEqual(payload["failure_reason"]["code"], "specification_invalid")


if __name__ == "__main__":
    unittest.main()
