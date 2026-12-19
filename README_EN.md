# Q-OMNISCOPE

[繁體中文](README.md) | **English**

Q-OMNISCOPE is a quantum-circuit optimization prototype that accepts OpenQASM 2.0 circuits and a limited OpenQASM 3 subset, combining Python quantum/scientific tooling, Rust core modules, a Nim CLI, Lean 4 proofs, and a Tauri/React visualization shell. OpenQASM 3 symbolic parameters and dynamic control flow are preserved, but this does not prove whole-circuit equivalence. This repository contains components at different stages of development; it is not a product validated for execution on physical quantum hardware.

> **Please note:** Terminal optimization results flow into Studio; QEC experiment reports are produced by a real Stim / PyMatching / Sinter pipeline and displayed in Studio from `latest-qec-report.json`. The Tauri Rust core IPC bridge does not bundle the core library yet; calls return an explicit UNAVAILABLE error instead of mock values. Stim/Sinter are stabilizer circuit simulators; results are not quantum hardware measurements. Component versions are not aligned: the Rust workspace and Studio declare `0.9.0`, while the Python package and Nim CLI source declare `0.6.0`.

## What changed in this update: real QEC integration with Stim / PyMatching / Sinter

This update adds a real quantum error correction (QEC) simulation pipeline and removes fake results and mock responses:

- **New `qomni/qec/` real pipeline**: builds repeated syndrome-extraction circuits with Stim and samples them, generates and validates the DEM, decodes with PyMatching, runs batched sampling and resume with Sinter, computes Wilson intervals and the rule-of-three bound, and writes evidence artifacts such as `checksums.json` and `dependency_versions.json`.
- **New CLI**: `qomni qec run`, `validate`, `resume`, and `verify-evidence`. `report.json` distinguishes `REAL_SIMULATION`, `REAL_HARDWARE`, `HEURISTIC`, `MOCK`, and `UNAVAILABLE`; Stim/Sinter are simulators and results are not claimed to be quantum hardware measurements.
- **Shared Python / Rust contract**: adds `schemas/qec_experiment.schema.json`, Rust `spec.rs`, golden fixtures in `tests/fixtures/qec/`, and a `qec_validate` op in `qomni-bridge`.
- **Removed fake data**: Rust `MwpmDecoder` is renamed to `GreedyDecoder` and marked as heuristic; `z3_engine.solve_with_noise` now explicitly returns `unsupported`; all `mock_response` code in Tauri `engine_bridge.rs` is removed and returns `UNAVAILABLE`; cluster and hardware ops in `qomni-bridge` and the Nim CLI return explicit unavailable errors.
- **Studio reads real reports**: adds the `get_latest_qec_report` command; the QEC panel shows experiment parameters, statistics, decoder results, stages, artifacts, and dependency versions from the real `latest-qec-report.json`. It shows an empty state without a report and does not present non-formal sources as formal results.
- **New documents**: `PHASE0_AUDIT.md` (status audit and mock inventory) and `PHASE_COMPLETION_REPORT.md` (changed files, test results, and limits).

## Contents

- [What changed in this update: real QEC integration with Stim / PyMatching / Sinter](#what-changed-in-this-update-real-qec-integration-with-stim--pymatching--sinter)
- [Features and data flow](#features-and-data-flow)
- [Repository layout](#repository-layout)
- [Requirements](#requirements)
- [Installation and setup](#installation-and-setup)
- [Using the optimizer](#using-the-optimizer)
- [Using Studio](#using-studio)
- [Rust core, Nim CLI, and Lean](#rust-core-nim-cli-and-lean)
- [Tests and builds](#tests-and-builds)
- [Troubleshooting and limitations](#troubleshooting-and-limitations)
- [License and acknowledgments](#license-and-acknowledgments)

## Features and data flow

- Parses OpenQASM 2.0 circuits into the project's unified IR; a limited OpenQASM 3 subset is handled by loop unrolling and partial verification.
- Generates circuit candidates using PyZX and the built-in Quartz rule search; Rust egglog EqSat can be enabled when available.
- Ranks candidates by gate count, T-count, depth, and routing cost; falls back to Python when the Rust core is unavailable.
- Optionally uses Qiskit for backend transpilation, Z3 for candidate constraints, GUDHI for topology analysis, and Lean 4 to check gate identities.
- Can verify candidate equivalence with MQT QCEC; the optimization flow can try another ranked candidate if verification fails.
- Emits a JSON report and can write IR, QASM, and report artifacts to a selected directory.

```mermaid
flowchart LR
    A[OpenQASM 2.0] --> B[Python parser / Unified IR]
    B --> C[PyZX candidate]
    B --> D[Quartz native search<br/>optional external Quartz]
    B --> E[Optional Rust egglog EqSat]
    C --> F[Candidate selection<br/>cost model / optional Z3]
    D --> F
    E --> F
    F --> G[Optional Qiskit transpile]
    G --> H[Optional MQT QCEC verification]
    H -->|verified / retry candidate| I[JSON report and artifacts]
    J3[OpenQASM 3 subset] --> K3[Unroll loops / preserve symbols and dynamic blocks]
    K3 --> L3[PyZX static islands / QCEC proof]
    L3 --> M3[Partial report; dynamic flow not fully verified]
    B -. optional analysis .-> J[GUDHI topology / Lean 4 checks]
    K[Tauri / React Studio<br/>CLI report + unavailable live-data panels] -. separate UI .-> L[Four visualization panels]
```

Studio reads the latest CLI optimization report and the latest QEC experiment report from local JSON files written by the Python pipeline; Studio does not submit circuits directly to the Python/Rust pipeline.

## Repository layout

| Path | Purpose |
|---|---|
| `qomni/` | Python unified IR, optimization pipeline, candidate management, and engine integration |
| `qomni/qec/` | Real QEC pipeline: experiment specification, Stim, DEM, PyMatching, Sinter, statistics, and evidence artifacts |
| `schemas/` | Shared Python / Rust QEC Experiment Specification JSON schema |
| `qomni/engines/` | Adapters for PyZX, Quartz, Qiskit, MQT QCEC, Z3, Lean, GUDHI, and EqSat |
| `qomni/lean/` | Lean 4 gate identities |
| `qomni-core/` | Rust workspace: parser, cost, scheduler, EqSat, verifier, bridge, CLI, gRPC, partitioner, cluster, FTQC, runtime, lattice, dynamic, and QEC crates |
| `cli/qomni.nim` | Nim command-line shell |
| `qomniscope-studio/` | React/Vite frontend and Tauri 2 desktop wrapper |
| `proto/` | gRPC Protocol Buffers definitions |
| `samples/` | OpenQASM example circuits |
| `tests/` | Python `unittest` tests |
| `requirements.txt` | Python engine dependencies and optional integrations |

## Requirements

The current workspace was checked in a Windows environment; full support on other operating systems has not been confirmed.

- Python 3.10 or newer (the code uses Python 3.10+ syntax; this workspace uses Python 3.12.9).
- Rust stable and Cargo (the workspace uses the Rust 2021 edition).
- Node.js and npm (this workspace uses Node.js 24.16.0 and npm 11.13.0).
- `protoc` must be available on `PATH` to build the Rust gRPC crate and run the complete Rust workspace tests.
- Nim is required for the CLI and must be available on `PATH`.
- Lean 4 is required for proof checks and must be available on `PATH`.
- Building the Tauri desktop application requires Rust and the platform-specific Tauri build prerequisites.

## Installation and setup

### Python engine

Run from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`requirements.txt` includes PyZX and integrations such as Qiskit, MQT QCEC, NumPy, Z3 solver, and GUDHI, and pins the QEC engine versions: `stim==1.16.0`, `pymatching==2.4.0`, `sinter==1.16.0`, `numpy==2.5.5`. Quartz's built-in rule search does not require an external Quartz binary. If you have a compatible Quartz executable, set `QUARTZ_BIN`; the executable must accept three arguments: input QASM, output QASM, and objective name.

```powershell
$env:QUARTZ_BIN = "C:\path\to\quartz-wrapper.exe"
```

### Studio frontend

```powershell
Set-Location qomniscope-studio
npm ci
```

`package-lock.json` is checked in; `npm ci` installs the locked dependency versions.

### Rust workspace

Install the Protocol Buffers compiler and confirm `protoc --version` works, then run:

```powershell
Set-Location qomni-core
cargo test --workspace --all-targets
```

## Using the optimizer

### Interactive terminal interface

From the repository root, start the menu in PowerShell:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\Q-OMNISCOPE.ps1
```

The interactive menu and run summary are in Traditional Chinese. Choose **最佳化 OpenQASM 電路並驗證**, enter a `.qasm` path (press Enter to use `samples\bell.qasm`), then select a cost objective and candidate engines. Equivalence verification is enabled by default. Choose to open Studio and the result will appear in the app. The menu can also list sample circuits, reopen Studio, or show tool status.

PowerShell invokes the existing Python pipeline to optimize the QASM and run QCEC equivalence verification, then saves the report to `%LOCALAPPDATA%\Q-OMNISCOPE\latest-run.json`. Studio polls this report every 1.5 seconds, so an already-open window updates as well; full IR/QASM artifacts are stored under `out\runs\`. This passes results from PowerShell to Studio; Studio does not submit circuits directly to the pipeline.

Launch the PowerShell script with `.\Q-OMNISCOPE.ps1`. To type `Q-OMNISCOPE` directly in the current PowerShell session, define an alias:

```powershell
Set-Alias Q-OMNISCOPE (Join-Path (Get-Location) "Q-OMNISCOPE.ps1")
Q-OMNISCOPE
```

If Studio has not been built yet, run:

```powershell
.\build-studio.ps1
```

### Python command line

You can also use the Python CLI directly from the repository root:

```powershell
python -m qomni --help
python -m qomni optimize samples\bell.qasm --json --out-dir out\bell-run
```

Example using a different objective and optional analyses:

```powershell
python -m qomni optimize samples\clifford_t.qasm `
  --objective tcount `
  --engines pyzx,quartz,eqsat `
  --solver z3 --max-gates 100 `
  --topology --lean `
  --json --out-dir out\optimized
```

### QEC experiment commands

```powershell
python -m qomni qec run --basis z --distance 3 --rounds 3 --p 0.005 --shots 1000 --batch-size 64 --workers 2 --seed 7 --out-dir out\qec\d3r3 --latest-report "%LOCALAPPDATA%\Q-OMNISCOPE\latest-qec-report.json" --json
python -m qomni qec validate --spec experiment.json
python -m qomni qec resume --experiment-dir out\qec\d3r3
python -m qomni qec verify-evidence --experiment-dir out\qec\d3r3
```

Each run writes `experiment.json`, `configuration.json`, `circuit.stim`, `circuit.dem`, `sampling.csv`, `sinter_resume.csv`, `report.json`, `execution.log`, `dependency_versions.json`, and `checksums.json` to `--out-dir`. `--stop-after-shots` marks the experiment `INCOMPLETE`, and `resume` continues it. Zero errors use a rule-of-three upper bound; non-zero errors use a Wilson interval.

### `optimize` options

| Option | Description |
|---|---|
| `input` | Input `.qasm` file |
| `--engines` | Comma-separated candidate engines: `pyzx`, `quartz`, `eqsat`, `input`; defaults to `pyzx,quartz` |
| `--objective` | Candidate cost objective: `balanced`, `gate`, `tcount`, or `depth` |
| `--backend` | Qiskit backend name, such as a supported fake backend |
| `--opt-level` | Qiskit optimization level from `0` to `3`; defaults to `3` |
| `--eqsat-iters` | EqSat saturation iterations; defaults to `8` |
| `--solver z3` | Enable Z3 candidate constraints |
| `--max-t`, `--max-depth`, `--max-gates`, `--max-two-qubit`, `--max-swaps` | Set candidate constraints; use with `--solver z3` |
| `--topology` | Enable GUDHI topology analysis |
| `--lean` | Check the Lean 4 gate-identity library |
| `--verify-timeout SECONDS` | Timeout for each QCEC verification attempt |
| `--no-verify` | Skip equivalence verification; do not treat output as proven equivalent |
| `--out-dir DIR` | Write reports, IR, QASM, and other artifacts |
| `--json` | Print the full JSON report |

Engines can be skipped or report errors if their dependencies or external tools are unavailable. Use the stage statuses in each run's report as the source of truth. A successful build or candidate-generation stage does not mean that QCEC verification passed.

## Using Studio

From `qomniscope-studio/`:

```powershell
npm run dev
```

Vite starts the development server. To type-check and build the frontend:

```powershell
npm run build
```

To run the desktop development app or build a desktop bundle with Tauri:

```powershell
npm run tauri -- dev
npm run tauri -- build
```

Studio's interface is in Traditional Chinese. It displays the CLI pipeline's circuit metrics, ranked candidates, QCEC verification, and the latest terminal summary. Click a candidate card to highlight it; new CLI runs appear automatically.

Studio's "量子錯誤修正實驗報告 (QEC)" panel reads `latest-qec-report.json` (written by `qomni qec run --latest-report`) and shows Experiment ID, Backend, Source Type, Code Distance, Rounds, Noise Model, Actual Shots, Logical Errors, Logical Error Rate, Confidence Interval, Decoder, Completion Status, Artifact Location, and Failure Reason. Without a report it shows an empty state; results whose source is not `REAL_SIMULATION` / `REAL_HARDWARE` are not shown as formal results. Other Tauri Rust core IPC commands return `UNAVAILABLE` until the core library is bundled and do not return mock responses.

## Rust core, Nim CLI, and Lean

### Rust

`qomni-core/` is the Rust workspace. Build and test it with:

```powershell
Set-Location qomni-core
cargo build --release
cargo test --workspace --all-targets
```

The gRPC build script invokes the Protocol Buffers compiler; install `protoc` first. Nim CLI `core` commands need a loadable Rust core dynamic library. If it is outside the expected search locations, set `QOMNI_CORE_LIB` to its path.

### Nim CLI

Build from the repository root with an installed Nim compiler:

```powershell
nim c -d:release -o:qomni.exe cli\qomni.nim
```

Basic commands:

```powershell
python -m qomni --help
python -m qomni optimize --help
.\qomni.exe
.\qomni.exe optimize samples\bell.qasm --json
.\qomni.exe core-info
.\qomni.exe core rank samples\bell.qasm
```

Running `.\qomni.exe` is the Nim command-line program, not the interactive menu. Running it without arguments prints Nim CLI usage (and exits with a non-zero status); `--help` is not a root command. Its `optimize` subcommand invokes `python -m qomni`; `core-info` and other `core` operations require the Rust core library. Cluster and hardware command behavior depends on their implementations and external services; do not assume that a live cluster or quantum device is connected.

### Lean 4

Check the formalization from the repository root:

```powershell
lean qomni\lean\Identities.lean
```

The current file covers a subset of gate identities represented with Gaussian integers; it does not formalize every quantum gate or a complete circuit.

## Tests and builds

| Area | Command | Purpose |
|---|---|---|
| Python | `python -m unittest discover -s tests -v` | Run Python pipeline and core tests; pytest is not required |
| Rust | From `qomni-core/`, run `cargo test --workspace --all-targets` | Compile and test the Rust workspace; requires `protoc` |
| Nim | `nim check cli\qomni.nim` | Check the Nim CLI |
| Lean | `lean qomni\lean\Identities.lean` | Check the Lean proof file |
| Studio | From `qomniscope-studio/`, run `npm run build` | TypeScript check and Vite production build |
| Tauri | From `qomniscope-studio/`, run `npm run tauri -- build --no-bundle` | Build the desktop app without creating an installer |

## Troubleshooting and limitations

- **Cargo cannot find `protoc`:** Install the Protocol Buffers compiler, add it to `PATH`, and confirm `protoc --version` succeeds.
- **Python cannot find the `qomni` module:** Run `python -m qomni ...` from the repository root and verify that the virtual environment with installed dependencies is active.
- **OpenQASM 3 reports partial completion:** The supported subset includes constants, floating-point `input`, the indexed `qubit[N] q` register, range `for` loops, measurements, and `if` blocks. Loops are unrolled; numeric unitary islands are adopted only after QCEC proves them equivalent. Symbolic parameters and measurement/control-flow blocks are preserved but excluded from the whole-circuit proof; `partial` must not be treated as fully verified.
- **An engine is skipped or fails:** Check its Python package, Lean/Nim/Rust toolchain, or `QUARTZ_BIN`; inspect the `stages` in the JSON report and do not count a skipped stage as a pass.
- **Nim `core` cannot load the library:** Build the Rust core from `qomni-core/`, then place the library in a searched location or configure `QOMNI_CORE_LIB`.
- **Studio values look live:** Circuit metrics, candidate rankings, QCEC results, and the terminal summary come from the latest CLI report. The QEC panel comes from `latest-qec-report.json`, generated by the real Stim / PyMatching / Sinter pipeline. Lattice-surgery schedules and live hardware telemetry have no live data source. Other Tauri engine bridge commands return `UNAVAILABLE` and do not call the real Rust core.
- **Version and license metadata:** Component versions are currently inconsistent. The Rust workspace metadata declares MIT, but there is no root `LICENSE` text file. Maintainers should confirm and align release version and license files before publishing.
- **Platform support:** Validation in this workspace was performed on Windows; other platforms need their own builds and tests.

## License and acknowledgments

The Rust workspace Cargo metadata declares MIT. The repository currently has no root `LICENSE` file, so confirm the intended license before distributing or relicensing the complete project. Third-party dependencies include PyZX, Qiskit, MQT QCEC, Z3, GUDHI, egglog, Lean 4, React, and Tauri; each project remains subject to its own license terms.

This README was prepared with AI assistance based on the current workspace; this statement does not make claims about project authorship, code provenance, or other AI contributions. Acknowledge third-party projects and research tools according to their official documentation and license terms.
