# Q-OMNISCOPE

**繁體中文** | [English](README_EN.md)

Q-OMNISCOPE 是一個以 OpenQASM 2.0 電路及有限 OpenQASM 3 子集為輸入的量子電路最佳化原型，結合 Python 科學計算與量子工具、Rust 核心模組、Nim CLI、Lean 4 證明，以及 Tauri/React 視覺化介面。OpenQASM 3 的符號參數與動態控制流程只會保留，整體等價性不會因此獲得證明。此儲存庫包含多個仍在演進中的元件；它不是已驗證可連接實體量子硬體的產品。

> **請先閱讀：** 終端機最佳化結果會傳到 Studio；QEC 實驗報告由真實 Stim / PyMatching / Sinter pipeline 產生，並由 Studio 讀取 `latest-qec-report.json` 顯示。Tauri 的 Rust 核心 IPC bridge 尚未打包核心函式庫，呼叫時會回傳明確的 UNAVAILABLE 錯誤，不再回傳 mock 數值。Stim/Sinter 是穩定子電路模擬器，結果不是量子硬體測量。元件版本尚未一致：Rust workspace 與 Studio 宣告為 `0.9.0`，Python 套件與 Nim CLI 原始碼宣告為 `0.6.0`。

## 本次更新：Stim / PyMatching / Sinter 真實 QEC 整合

本次更新加入真實量子錯誤修正（QEC）模擬流程，並移除原本冒充結果的假資料與 mock 回應：

- **新增 `qomni/qec/` 真實 pipeline**：以 Stim 建構重複 syndrome 擷取電路並取樣、產生並驗證 DEM、以 PyMatching 解碼、以 Sinter 進行批次取樣與接續、計算 Wilson 區間與 rule of three 上界，最後輸出 `checksums.json`、`dependency_versions.json` 等證據產物。
- **新增 CLI**：`qomni qec run`、`validate`、`resume`、`verify-evidence`。`report.json` 會區分 `REAL_SIMULATION`、`REAL_HARDWARE`、`HEURISTIC`、`MOCK`、`UNAVAILABLE`；Stim/Sinter 是模擬器，結果不宣稱為量子硬體測量。
- **Python 與 Rust 共用契約**：新增 `schemas/qec_experiment.schema.json`、Rust `spec.rs` 與 `tests/fixtures/qec/` golden fixtures，並在 `qomni-bridge` 新增 `qec_validate` op。
- **移除假資料**：Rust `MwpmDecoder` 改名為 `GreedyDecoder` 並標明為 heuristic；`z3_engine.solve_with_noise` 改為明確回傳 `unsupported`；Tauri `engine_bridge.rs` 的 `mock_response` 全部移除，改回傳 `UNAVAILABLE`；`qomni-bridge` 與 Nim CLI 的 cluster／hardware 操作改為明確 unavailable。
- **Studio 接入真實報告**：新增 `get_latest_qec_report` 指令，QEC 面板顯示真實 `latest-qec-report.json` 的實驗參數、統計、解碼結果、stages、artifacts 與依賴版本；沒有報告時顯示空狀態，非正式來源不顯示為正式結果。
- **新增文件**：`PHASE0_AUDIT.md`（現況稽核與 mock 清單）、`PHASE_COMPLETION_REPORT.md`（修改檔案、測試結果與限制）。

## 目錄

- [本次更新：Stim / PyMatching / Sinter 真實 QEC 整合](#本次更新stim--pymatching--sinter-真實-qec-整合)
- [功能與資料流程](#功能與資料流程)
- [專案結構](#專案結構)
- [需求](#需求)
- [安裝與設定](#安裝與設定)
- [使用最佳化引擎](#使用最佳化引擎)
- [使用 Studio](#使用-studio)
- [Rust 核心、Nim CLI 與 Lean](#rust-核心nim-cli-與-lean)
- [測試與建置](#測試與建置)
- [疑難排解與限制](#疑難排解與限制)
- [授權與致謝](#授權與致謝)

## 功能與資料流程

- 讀取 OpenQASM 2.0 電路並轉換為專案的統一 IR；有限 OpenQASM 3 子集則會展開迴圈並以部分驗證流程處理。
- 以 PyZX 及內建 Quartz 規則搜尋產生候選電路；可選擇啟用 Rust egglog EqSat。
- 根據 gate 數、T-count、深度及路由成本排序候選；Rust 核心無法使用時會回退至 Python。
- 可選擇使用 Qiskit 做後端轉譯、Z3 套用候選限制、GUDHI 做拓樸分析，以及 Lean 4 檢查閘極恆等式。
- 可透過 MQT QCEC 驗證候選等價性；最佳化流程可在候選未通過時嘗試其他排序候選。
- 輸出 JSON 報告，並可將 IR、QASM 及報告寫入指定資料夾。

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

圖中的 Studio 是獨立的展示介面；目前沒有從 Studio 到 Python/Rust pipeline 的資料連線。

## 專案結構

| 路徑 | 用途 |
|---|---|
| `qomni/` | Python 統一 IR、最佳化 pipeline、候選管理及引擎整合 |
| `qomni/qec/` | 真實 QEC pipeline：實驗規格、Stim、DEM、PyMatching、Sinter、統計、證據產物 |
| `schemas/` | Python / Rust 共用的 QEC Experiment Specification JSON schema |
| `qomni/engines/` | PyZX、Quartz、Qiskit、MQT QCEC、Z3、Lean、GUDHI 與 EqSat adapters |
| `qomni/lean/` | Lean 4 閘極恆等式 |
| `qomni-core/` | Rust workspace：parser、cost、scheduler、EqSat、verifier、bridge、CLI、gRPC、partitioner、cluster、FTQC、runtime、lattice、dynamic 與 QEC crates |
| `cli/qomni.nim` | Nim 命令列控制程式 |
| `qomniscope-studio/` | React/Vite 前端及 Tauri 2 桌面包裝 |
| `proto/` | gRPC Protocol Buffers 定義 |
| `samples/` | OpenQASM 範例電路 |
| `tests/` | Python `unittest` 測試 |
| `requirements.txt` | Python 引擎及其選用依賴 |

## 需求

目前工作區是在 Windows 環境檢查；未確認其他作業系統的完整支援狀態。

- Python 3.10 或更新版本（程式使用 Python 3.10+ 語法；此工作區使用 Python 3.12.9）。
- Rust stable 與 Cargo（workspace 使用 Rust 2021 edition）。
- Node.js 與 npm（此工作區使用 Node.js 24.16.0、npm 11.13.0）。
- 建置 Rust gRPC crate 及執行完整 Rust workspace 測試需要 `protoc`，並且必須可從 `PATH` 呼叫。
- Nim CLI 需要安裝 Nim，並將 `nim` 加入 `PATH`。
- Lean 檢查需要安裝 Lean 4，並將 `lean` 加入 `PATH`。
- 建置 Tauri 桌面程式需要 Rust 及目標平台所需的 Tauri 建置工具。

## 安裝與設定

### Python 引擎

在專案根目錄執行：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`requirements.txt` 包含 PyZX，以及 Qiskit、MQT QCEC、NumPy、Z3 solver、GUDHI 等引擎依賴，並鎖定 QEC 引擎版本：`stim==1.16.0`、`pymatching==2.4.0`、`sinter==1.16.0`、`numpy==2.5.5`。Quartz 的內建規則搜尋不需要外部 Quartz；若有相容的 Quartz 執行檔，可設定 `QUARTZ_BIN`，該執行檔需接受輸入 QASM、輸出 QASM 與目標名稱三個參數。

```powershell
$env:QUARTZ_BIN = "C:\path\to\quartz-wrapper.exe"
```

### Studio 前端

```powershell
Set-Location qomniscope-studio
npm ci
```

`package-lock.json` 已提供，建議使用 `npm ci` 安裝鎖定版本的依賴。

### Rust workspace

安裝 Protocol Buffers compiler，並確認 `protoc --version` 可正常執行後：

```powershell
Set-Location qomni-core
cargo test --workspace --all-targets
```

## 使用最佳化引擎

### 互動操作介面

在專案根目錄用 PowerShell 啟動：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\Q-OMNISCOPE.ps1
```

互動選單及執行摘要使用繁體中文。選擇「最佳化 OpenQASM 電路並驗證」，輸入 `.qasm` 路徑（直接按 Enter 使用 `samples\bell.qasm`），再選擇成本目標與候選引擎。pipeline 預設執行等價性驗證；選擇開啟 Studio 後，結果會出現在介面。選單也可列出內建範例、重開 Studio 或查看工具狀態。

PowerShell 會呼叫現有 Python pipeline 執行 QASM 最佳化與 QCEC 等價性驗證，再把報告存至 `%LOCALAPPDATA%\Q-OMNISCOPE\latest-run.json`。Studio 每 1.5 秒讀取該報告，因此已開啟的視窗也會更新；完整 IR/QASM 產物存於 `out\runs\`。這是 PowerShell 至 Studio 的結果傳遞；Studio 尚未直接提交電路至 pipeline。

要啟動 PowerShell 腳本，請使用 `.\Q-OMNISCOPE.ps1`。若想在 PowerShell 直接輸入 `Q-OMNISCOPE`，可在目前視窗建立命令別名：

```powershell
Set-Alias Q-OMNISCOPE (Join-Path (Get-Location) "Q-OMNISCOPE.ps1")
Q-OMNISCOPE
```

如果 Studio 尚未建置，先執行：

```powershell
.\build-studio.ps1
```

### Python 命令列

也可以從專案根目錄直接使用 Python CLI：

```powershell
python -m qomni --help
python -m qomni optimize samples\bell.qasm --json --out-dir out\bell-run
```

使用其他目標函數與選用分析的範例：

```powershell
python -m qomni optimize samples\clifford_t.qasm `
  --objective tcount `
  --engines pyzx,quartz,eqsat `
  --solver z3 --max-gates 100 `
  --topology --lean `
  --json --out-dir out\optimized
```

### QEC 實驗命令

```powershell
python -m qomni qec run --basis z --distance 3 --rounds 3 --p 0.005 --shots 1000 --batch-size 64 --workers 2 --seed 7 --out-dir out\qec\d3r3 --latest-report "%LOCALAPPDATA%\Q-OMNISCOPE\latest-qec-report.json" --json
python -m qomni qec validate --spec experiment.json
python -m qomni qec resume --experiment-dir out\qec\d3r3
python -m qomni qec verify-evidence --experiment-dir out\qec\d3r3
```

每次執行會在 `--out-dir` 儲存 `experiment.json`、`configuration.json`、`circuit.stim`、`circuit.dem`、`sampling.csv`、`sinter_resume.csv`、`report.json`、`execution.log`、`dependency_versions.json` 與 `checksums.json`。`--stop-after-shots` 會把實驗標記為 `INCOMPLETE`，可用 `resume` 接續。零錯誤時使用 rule of three 上界，非零錯誤使用 Wilson 區間。

### `optimize` 參數

| 參數 | 說明 |
|---|---|
| `input` | 輸入 `.qasm` 檔案 |
| `--engines` | 以逗號分隔候選引擎：`pyzx`、`quartz`、`eqsat`、`input`；預設為 `pyzx,quartz` |
| `--objective` | 候選成本目標：`balanced`、`gate`、`tcount` 或 `depth` |
| `--backend` | Qiskit backend 名稱，例如支援的 fake backend |
| `--opt-level` | Qiskit 最佳化等級 `0` 至 `3`，預設 `3` |
| `--eqsat-iters` | EqSat 飽和迭代次數，預設 `8` |
| `--solver z3` | 啟用 Z3 候選限制求解 |
| `--max-t`、`--max-depth`、`--max-gates`、`--max-two-qubit`、`--max-swaps` | 設定候選限制；需搭配 `--solver z3` |
| `--topology` | 啟用 GUDHI 拓樸分析 |
| `--lean` | 檢查 Lean 4 閘極恆等式庫 |
| `--verify-timeout SECONDS` | 每次 QCEC 驗證的逾時秒數 |
| `--no-verify` | 跳過等價性驗證；使用時不可將輸出視為已證明等價 |
| `--out-dir DIR` | 輸出報告、IR 與 QASM 等產物 |
| `--json` | 輸出完整 JSON 報告 |

不同引擎可能因未安裝相依套件或缺少外部工具而略過或回報錯誤；請以每次執行報告中的 stage 狀態為準。成功完成建置或產生候選，不等同於 QCEC 驗證通過。

## 使用 Studio

在 `qomniscope-studio/` 目錄：

```powershell
npm run dev
```

Vite 會啟動開發伺服器。檢查與建置前端：

```powershell
npm run build
```

以 Tauri 啟動桌面開發模式或建置桌面包：

```powershell
npm run tauri -- dev
npm run tauri -- build
```

Studio 介面使用繁體中文，顯示命令列 pipeline 的電路指標、候選排名、QCEC 驗證和最近一次終端機摘要。可點選候選卡片切換反白項目；有新 CLI 執行結果時，畫面會自動更新。

Studio 的「量子錯誤修正實驗報告 (QEC)」面板讀取 `latest-qec-report.json`（由 `qomni qec run --latest-report` 寫入），顯示 Experiment ID、Backend、Source Type、Code Distance、Rounds、Noise Model、Actual Shots、Logical Errors、Logical Error Rate、Confidence Interval、Decoder、Completion Status、Artifact Location 與 Failure Reason。沒有報告時顯示空狀態；來源不是 `REAL_SIMULATION` / `REAL_HARDWARE` 時不顯示為正式結果。Tauri 的其他 Rust 核心 IPC 命令在核心函式庫打包前會回傳 `UNAVAILABLE`，不回傳 mock 回應。

## Rust 核心、Nim CLI 與 Lean

### Rust

`qomni-core/` 是 Rust workspace。一般建置：

```powershell
Set-Location qomni-core
cargo build --release
cargo test --workspace --all-targets
```

gRPC build script 會呼叫 Protocol Buffers compiler；請先安裝 `protoc`。Nim CLI 的 `core` 子命令需要可載入的 Rust 核心動態函式庫；若不在程式預期位置，可用 `QOMNI_CORE_LIB` 指定路徑。

### Nim CLI

在專案根目錄使用已安裝的 Nim 編譯器建置：

```powershell
nim c -d:release -o:qomni.exe cli\qomni.nim
```

基本命令：

```powershell
python -m qomni --help
python -m qomni optimize --help
.\qomni.exe
.\qomni.exe optimize samples\bell.qasm --json
.\qomni.exe core-info
.\qomni.exe core rank samples\bell.qasm
```

`.\qomni.exe` 是 Nim 命令列程式，不是互動選單；不帶參數時會列出 Nim CLI 用法（並以非零狀態結束），`--help` 不是根命令。它的 `optimize` 子命令會呼叫 `python -m qomni`；`core-info` 與 `core` 操作需要 Rust 核心函式庫。Cluster 與 hardware 子命令的可用行為取決於各自實作與外部服務，不應假設已連接真實叢集或量子硬體。

### Lean 4

在專案根目錄執行形式化檔案檢查：

```powershell
lean qomni\lean\Identities.lean
```

目前檔案涵蓋以 Gaussian integer 表示的部分閘極恆等式；不是所有量子閘或完整電路都已在 Lean 中形式化。

## 測試與建置

| 範圍 | 命令 | 用途 |
|---|---|---|
| Python | `python -m unittest discover -s tests -v` | 執行 Python pipeline 與核心測試；不需要 pytest |
| Rust | 在 `qomni-core/` 執行 `cargo test --workspace --all-targets` | 編譯並測試整個 Rust workspace；需要 `protoc` |
| Nim | `nim check cli\qomni.nim` | 檢查 Nim CLI |
| Lean | `lean qomni\lean\Identities.lean` | 檢查 Lean 證明檔 |
| Studio | 在 `qomniscope-studio/` 執行 `npm run build` | TypeScript 型別檢查及 Vite production build |
| Tauri | 在 `qomniscope-studio/` 執行 `npm run tauri -- build --no-bundle` | 建置桌面程式但不產生安裝包 |

## 疑難排解與限制

- **Cargo 找不到 `protoc`：** 安裝 Protocol Buffers compiler，將它加入 `PATH`，再確認 `protoc --version` 可執行。
- **`qomni` 找不到模組：** 從專案根目錄執行 `python -m qomni ...`，並確認已啟用安裝依賴的虛擬環境。
- **OpenQASM 3 執行結果為部分完成：** 目前僅支援常數宣告、浮點 `input`、單一 `qubit[N] q` 暫存器、索引量測、`for` 範圍迴圈及 `if` 條件。迴圈會展開；數值閘的靜態區段只有在 QCEC 證明等價後才採用改寫。符號參數與量測/條件回饋會原樣保留，但不納入整體等價性證明；報告會標示 `partial`，不可視為完整驗證。
- **部分引擎略過或失敗：** 確認相應 Python 套件、Lean/Nim/Rust 工具鏈或 `QUARTZ_BIN` 已設定；查看 JSON 報告中的 `stages`，不要把略過視為通過。
- **Nim `core` 命令無法載入函式庫：** 先在 `qomni-core/` 建置 Rust 核心，並確認 DLL 位於搜尋路徑或設定 `QOMNI_CORE_LIB`。
- **Studio 數據看似即時：** 電路指標、候選排名、QCEC 結果與終端機摘要來自最近一次 CLI 報告；QEC 面板來自 `latest-qec-report.json`，由真實 Stim / PyMatching / Sinter pipeline 產生；晶格手術排程及硬體遙測沒有即時資料來源。其他 Tauri engine bridge 命令會回傳 `UNAVAILABLE`，不呼叫真正的 Rust core。
- **版本與授權資訊：** 元件版本目前不一致；Rust workspace metadata 宣告 MIT，但根目錄未找到 `LICENSE` 授權全文。正式發佈前請維護者確認並補齊一致的版本及授權文件。
- **平台支援：** 此工作區的驗證是在 Windows 進行，其他平台仍需依其工具鏈重新建置及測試。

## 授權與致謝

Rust workspace 的 Cargo metadata 宣告 MIT；由於儲存庫根目錄目前沒有 `LICENSE` 檔，散佈或重新授權前請先確認正式授權。第三方依賴包括 PyZX、Qiskit、MQT QCEC、Z3、GUDHI、egglog、Lean 4、React 與 Tauri；各專案仍適用其自身授權條款。

本 README 由 AI 協助根據目前工作區內容整理；此說明不代表對專案作者、程式碼來源或其他 AI 貢獻的主張。第三方專案與研究工具的使用應依其官方文件及授權條款致謝。
