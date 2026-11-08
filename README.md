# Q-OMNISCOPE

**繁體中文** | [English](README_EN.md)

Q-OMNISCOPE 是一個以 OpenQASM 2.0 電路及有限 OpenQASM 3 子集為輸入的量子電路最佳化原型，結合 Python 科學計算與量子工具、Rust 核心模組、Nim CLI、Lean 4 證明，以及 Tauri/React 視覺化介面。OpenQASM 3 的符號參數與動態控制流程只會保留，整體等價性不會因此獲得證明。此儲存庫包含多個仍在演進中的元件；它不是已驗證可連接實體量子硬體的產品。

> **請先閱讀：** 終端機最佳化結果現在會傳到 Studio，但 Tauri 核心運算命令仍使用 mock bridge；Studio 沒有直接提交電路至 Rust 核心。QEC decoder、surface-code 排程與硬體遙測目前沒有真實資料來源，因此會清楚標示未提供。元件版本尚未一致：Rust workspace 與 Studio 宣告為 `0.9.0`，Python 套件與 Nim CLI 原始碼宣告為 `0.6.0`。

## 目錄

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

`requirements.txt` 包含 PyZX，以及 Qiskit、MQT QCEC、NumPy、Z3 solver、GUDHI 等引擎依賴。Quartz 的內建規則搜尋不需要外部 Quartz；若有相容的 Quartz 執行檔，可設定 `QUARTZ_BIN`，該執行檔需接受輸入 QASM、輸出 QASM 與目標名稱三個參數。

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

晶格手術排程、解碼器指標與即時硬體遙測尚未由 CLI 報告提供，Studio 不會用假數字填補。Tauri 的其他核心 IPC 命令仍使用 mock 回應。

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
- **Studio 數據看似即時：** 電路指標、候選排名、QCEC 結果與終端機摘要來自最近一次 CLI 報告；解碼器、晶格手術排程及硬體遙測沒有即時資料來源。其他 Tauri engine bridge 命令仍使用 mock 回應，尚未呼叫真正的 Rust core。
- **版本與授權資訊：** 元件版本目前不一致；Rust workspace metadata 宣告 MIT，但根目錄未找到 `LICENSE` 授權全文。正式發佈前請維護者確認並補齊一致的版本及授權文件。
- **平台支援：** 此工作區的驗證是在 Windows 進行，其他平台仍需依其工具鏈重新建置及測試。

## 授權與致謝

Rust workspace 的 Cargo metadata 宣告 MIT；由於儲存庫根目錄目前沒有 `LICENSE` 檔，散佈或重新授權前請先確認正式授權。第三方依賴包括 PyZX、Qiskit、MQT QCEC、Z3、GUDHI、egglog、Lean 4、React 與 Tauri；各專案仍適用其自身授權條款。

本 README 由 AI 協助根據目前工作區內容整理；此說明不代表對專案作者、程式碼來源或其他 AI 貢獻的主張。第三方專案與研究工具的使用應依其官方文件及授權條款致謝。
