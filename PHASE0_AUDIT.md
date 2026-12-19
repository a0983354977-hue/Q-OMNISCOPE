# Q-OMNISCOPE Phase 0 — 現況稽核報告

日期：2026-12-19
範圍：本儲存庫目前 `main` 內容（未修改任何程式碼）
分類定義：
- **A. REAL** — 有實際執行邏輯與測試。
- **B. HEURISTIC** — 公式、估算或啟發式，不是實測結果。
- **C. MOCK** — 固定回傳、假資料或模擬回應。
- **D. UNAVAILABLE** — 未實作、未串接或缺少依賴。

## 0. 環境與升級前基準

| 項目 | 結果 |
|---|---|
| `python3 --version` | 3.12.3 |
| Python 套件（`importlib.util.find_spec`） | 本沙箱未安裝 `numpy`、`pyzx`、`qiskit`、`mqt`、`z3`、`gudhi`、`stim`、`pymatching`、`sinter`（`mqt` 匯入直接 `ModuleNotFoundError`） |
| `cargo --version` | 本沙箱找不到 `cargo`（無法在此編譯/測試 Rust workspace） |
| `node --version` | v24.22.1 |
| `python3 -m unittest discover -s tests -v` | **FAILED (errors=1)**：`tests/test_v02.py` 匯入 `numpy` 失敗，0 個測試實際執行 |
| `requirements.txt` | 無 `stim`、`pymatching`、`sinter`；無版本鎖定檔（只用 `>=`） |
| `qomni-core/Cargo.lock` | 存在 |
| `qomniscope-studio/package-lock.json` | 存在 |

結論：本輪無法取得可執行的升級前基準測試數據。依 README 記載，完整測試需安裝 `requirements.txt`、Rust 工具鏈與 `protoc`。Phase 1 前必須先建立可執行基準。

## 1. 模組清冊

### 1.1 Python 前端與最佳化

| 模組 | 入口 | 實際函式 | 輸入 → 輸出 | 依賴 | 錯誤處理 | 測試 | 分類 | 依據與限制 |
|---|---|---|---|---|---|---|---|---|
| `qomni/ir.py` | `load_qasm_file`、`Ir`/`CircuitIR` | QASM2 parser、IR、`to_qasm`、`routing_estimate` | QASM2 → IR/gates/stats | 標準庫 | 丟例外拒絕不支援語法 | `tests/test_v02.py`（未執行） | A | 實際解析與匯出邏輯；`routing_estimate` 是估算 |
| `qomni/qasm3_subset.py` | `run_pipeline`、`is_openqasm3` | 展開迴圈、靜態島改寫 | QASM3 子集 → 部分報告/QASM | QCEC（可選） | 未證明時保留原樣並標 `partial` | `test_v02.py` | A | 僅有限 QASM3；動態流程不證明等價 |
| `qomni/engines/pyzx_engine.py` | `reduce_unitary`、`load_qasm` | PyZX 圖改寫 | IR → IR | `pyzx` | 非 trailing measurement/reset 由 pipeline 擋下 | `test_v02.py` | A | 需 PyZX；本沙箱未安裝 |
| `qomni/engines/quartz_engine.py` | `search`、`binary_candidates` | 內建規則重寫 + 可選外部 `QUARTZ_BIN` | IR → 候選清單 | 無（原生）；外部執行檔可選 | 外部不可用時不使用該路徑 | `test_v02.py` | A（原生規則為實際改寫，非 Quartz 本體） | 原生搜尋是啟發式規則，不是 Quartz 編譯器；候選仍須 QCEC |
| `qomni/engines/qiskit_engine.py` | `compile_for_backend` | IR↔Qiskit、後端轉譯 | IR → IR | `qiskit` | 缺套件時 `available()==False`、回報 skipped/錯誤 | `test_v02.py` | A | 需 Qiskit；本沙箱未安裝 |
| `qomni/engines/qcec_engine.py` | `verify_equivalent` | MQT QCEC 等價性檢查（含分段） | 兩份 IR → verdict | `mqt-qcec`（可選）、Qiskit（可選） | 缺套件時回傳不可用/略過；不假裝通過 | `test_v02.py` | A | 本沙箱未安裝 |
| `qomni/engines/eqsat_engine.py` | `saturate` | 呼叫 Rust `qomni-eqsat` | IR → IR | Rust 核心 | 核心不可用時回報錯誤 | `test_v02.py` | A | 需編譯 Rust DLL/so |
| `qomni/engines/z3_engine.py` | `solve`、`solve_with_noise` | Z3 Optimize 候選限制 | pool → 排序/選擇 | `z3-solver` | 缺套件回報不可用 | `test_v02.py` | `solve` A；`solve_with_noise` **D/C** | `solve_with_noise` 目前忽略 `noise`，直接呼叫 `solve`（假 noise-aware，見 §2） |
| `qomni/engines/lean_engine.py` | `check` | 呼叫 Rust verifier 跑 Lean | Lean 檔 → 結果 | Rust 核心 + Lean 4 | 缺少時回報不可用 | — | A（需工具鏈） | 本沙箱無 Rust/Lean |
| `qomni/engines/topology_engine.py` | `features`、`compare` | GUDHI 持續同調 | IR → 特徵 | `gudhi` | 缺套件時回報不可用 | — | A（需套件） | 本沙箱未安裝 |
| `qomni/candidate_manager.py` | `score`、`collect`、`best` | 成本模型、去重、排序 | 候選 → 排名 | 標準庫 | 無 | `test_v02.py` | A | `routing` 為估算（註解已明示 estimated） |
| `qomni/pipeline.py` | `run_pipeline`、`main` | 串接探索→選擇→編譯→QCEC | QASM → JSON 報告/產物 | 上述引擎、`rust_core` | 各階段記錄 ok/skipped/error；QCEC 失敗回退候選 | `test_v02.py` | A | **完全沒有 QEC 階段** |
| `qomni/rust_core.py` | `call`、`available` | ctypes 載入 `qomni_core` 函式庫 | 文字協定 → JSON | Rust 函式庫 | 不可用時明確回報原因 | `test_v02.py` | A | 無 QEC op |
| `qomni/hardware_telemetry.py` | `create_connector`、`dynamic_reroute` | IBM/Braket 遙測連接器、`MockConnector` | backend → `NoiseTopology` | 網路 API / `grpc` | 自訂例外 | — | `MockConnector` **C**；其餘依外部服務，未在此驗證 **D** | `MockConnector` 明確標示僅 CI；`MOCK` 可由名稱前綴建立 |
| `qomni/cluster_client.py` | `ClusterClient` | gRPC 客戶端（含 JSON fallback） | 請求 → 回應 | `grpc` + proto stub | 缺套件時例外 | — | D/C | proto stub 尚未接上，註解「先用 json-based fallback」 |
| `qomni/cloud_providers/__init__.py` | `get_provider` | 僅 `LocalProvider` 殼 | 名稱 → provider | 標準庫 | — | — | D | 未見實際啟動叢集實作 |

### 1.2 Rust 核心（`qomni-core/`）

| Crate | 實際內容 | 依賴 | 測試數 | 分類 | 限制 |
|---|---|---|---|---|---|
| `qomni-parser` | QASM2 parser / IR / features | 無 | 4 | A | 與 Python parser 各自獨立實作 |
| `qomni-cost` | 成本特徵、topology | 無 | 4 | A | routing 為估算 |
| `qomni-scheduler` | 平行候選排序 | qomni-parser/cost | 4 | A | — |
| `qomni-eqsat` | egglog 風格重寫 | qomni-parser | 0 | A | 無單元測試 |
| `qomni-verifier` | 呼叫 Lean | — | 0 | A（需 Lean） | — |
| `qomni-bridge` | C ABI、ops: version/features/rank/eqsat/lean | 多 crate | 6 | A + **C/D** | `cluster_submit/status`、`hardware_probe` 只是回傳固定狀態的 stub；**沒有 `qec_status` 或任何 QEC op** |
| `qomni-cli` | CLI 包裝 | bridge 等 | 0 | A | 無 QEC 子命令 |
| `qomni-grpc` | proto/tonic 型別與 stub | tonic/prost | 4 | D（stub） | 檔頭自稱「無模擬」，實際為生成 stub |
| `qomni-partitioner` | 電路分割 | parser | 5 | A | — |
| `qomni-dht` | frontier 同步 | 無 | 9 | A | 單機邏輯，無實際網路 gossip |
| `qomni-coordinator` / `qomni-cluster-worker` | gRPC 守護進程骨架 | grpc | 0 | D | 未見完整端到端驗證 |
| `qomni-ftqc` | 表面碼參數、魔術態工廠、`logical_code_distance`、成本估算 | parser/cost | 10 | **B. HEURISTIC** | `p_threshold=0.01`、`p_out = 35*(p/p_th)^(...)`、`116-1` 等皆為教科書估算，不是模擬結果；不可宣稱是實測邏輯錯誤率 |
| `qomni-runtime` | `NoiseTopology`、`dynamic_reroute`、熱點偵測 | parser/cost/serde | 11 | A（核心演算法） + C（`NoiseTopology::mock` 測試資料） | 無網路 I/O；`mock()` 只供測試 |
| `qomni-lattice` | `synthesise` 晶格手術排程（greedy 單趟） | ftqc/parser | 13 | A（啟發式排程） | 檔頭自稱 greedy；非最佳排程 |
| `qomni-mcts` | MCTS 超最佳化 | parser/cost | 13 | A | 測試用到 `NoiseTopology::mock` |
| `qomni-dynamic` | 動態電路 CFG、lift、timing | parser | 18 | A | — |
| **`qomni-qec`** | 見下節 | parser/cost/ftqc/lattice | 20 | **主要為 B + C + D 串接** | 未接進 bridge/CLI/Python/Studio |

### 1.3 `qomni-qec`（現有 QEC 模組，v0.9）

入口：`qomni-core/qomni-qec/src/lib.rs`。無二進位、無 FFI op、無 Python 呼叫端。

| 項目 | 實際函式 | 輸入 → 輸出 | 分類 | 問題 |
|---|---|---|---|---|
| `SpaceTimeHypergraph::from_schedule` | 依排程節點與 `p_phys` 建圖 | schedule, p_phys → 圖 | B | 只是把每個 Merge/MagicInject 的節點加上固定 `p_phys` 權重，不是電路錯誤取樣 |
| `PauliErrorMatrix` | `cx`、`t_gate`、`propagate` | 機率向量 → 向量 | A（數學表） | 僅硬編碼兩個閘的固定矩陣 |
| `SyndromeExtractor` | `extract`、`min_sed`、`defect_islands` | 圖 → `Vec<Syndrome>` | **B/C 冒充** | `extract` 用 `node.weight >= detection_threshold` 過濾固定權重節點，不是真實 syndrome extraction；`min_sed`/`defect_islands` 是幾何啟發式 |
| `MwpmDecoder` | `decode` | syndrome → corrections | **B，名實不符** | 實際是 greedy nearest-neighbour pairing（O(n²)），型別/名稱與 `name()` 叫 `mwpm-greedy`，違反「不得把 Greedy 叫 MWPM」 |
| `MockDecoder` | `decode` | syndrome → corrections | **C** | 固定 Z 修正；測試用 |
| `DecoderFriendlinessScore` / `compile_aware_schedule` | heuristic 評分與標記 | schedule → score/schedule | B | 沒有真正重排；以 `spacetime_volume = u64::MAX` 當旗標 |
| `ClosedLoopResult::run` | 執行 extract→decode→統計 | 圖/排程 → 結果 | **B/C 冒充** | `logical_failure_rate = p_phys.powf(d/2)`（`unwrap_or(3)`）；`decoding_latency_us = syndromes.len()*0.1`。皆為公式估算，不是實測或量測 |

### 1.4 Tauri Studio 與 CLI

| 模組 | 實際內容 | 分類 | 依據 |
|---|---|---|---|
| `qomniscope-studio/src-tauri/src/engine_bridge.rs` | `mock_response` 回傳固定 JSON：`version`、`rank`、`lattice_schedule`、`noise_topology`、**`qec_status`（`logical_failure_rate: 0.000031`、`decoding_latency_us: 1.4`、假 syndromes 陣列）** | **C. MOCK** | 所有 `call_qomni_core` 呼叫都回傳 mock；註解明示 DLL 未接入 |
| `qomniscope-studio/src-tauri/src/commands.rs` | `get_latest_run`（真實讀 `%LOCALAPPDATA%\Q-OMNISCOPE\latest-run.json`）、`get_version/compile_circuit/get_lattice_schedule/get_candidates/get_noise_topology/get_qec_status`（全部走 mock bridge） | `get_latest_run` A；其餘 C | 只有讀取 CLI 報告是真的 |
| `qomniscope-studio/src/App.tsx` | 只 `invoke("get_latest_run")`；QEC 面板顯示明文空狀態 | A（顯示）/ UI 未呼叫任何 QEC 命令 | 尚未接 `get_qec_status` |
| `qomniscope-studio/src/components/QECInspector.tsx` | 顯示 QCEC 等價性，不是 QEC 解碼結果；明確說明不含解碼指標 | A | 名稱容易誤解，內容誠實 |
| `cli/qomni.nim` | `cluster submit/status/cancel/list/workers` 等 | **C/D** | `clusterCancel` 直接回固定 JSON；`clusterList/Workers` 回空陣列；`clusterSubmit` 打進 bridge stub；無 QEC 指令 |
| `Q-OMNISCOPE.ps1` | 啟動器、呼叫 `python -m qomni`、寫 `latest-run.json` | A | 無 QEC 流程 |
| `qomni/__main__.py` | CLI 入口 | A | 無 QEC 子命令 |

## 2. 全部 Mock / 假資料 / 固定假數值 / 無聲 fallback 清單

1. **`qomniscope-studio/src-tauri/src/engine_bridge.rs`**：整個 `mock_response`，包含正式的 `qec_status` 假 `logical_failure_rate: 0.000031` 與 `decoding_latency_us: 1.4`。→ **正式 QEC 路徑必須移除/改為回報 UNAVAILABLE。**
2. **`qomni-core/qomni-qec/src/lib.rs`**：
   - `ClosedLoopResult::run`：`p_phys.powf(d/2.0)` 固定公式；`unwrap_or(3)` 預設距離；`syndromes.len() * 0.1` 延遲估算。
   - `MwpmDecoder`：greedy nearest-neighbour，卻命名為 MWPM。
   - `SyndromeExtractor::extract`：以固定節點權重閾值生成 syndrome，不是電路 syndrome。
   - `MockDecoder`：固定修正。
   - `compile_aware_schedule`：用 `u64::MAX` 當旗標，無真正重寫。
3. **`qomni/engines/z3_engine.py::solve_with_noise`**：接收 `noise` 但完全忽略，直接呼叫 `solve`（假 noise-aware）。
4. **`qomni/hardware_telemetry.py::MockConnector`**：固定 5-qubit 資料（有明確 CI 註記，但可經由 `create_connector("mock...")` 呼叫）。
5. **`qomni-core/qomni-bridge/src/lib.rs`**：`cluster_submit`、`cluster_status`、`hardware_probe` 回傳固定狀態，非真實執行。
6. **`qomni-core/qomni-runtime`**：`NoiseTopology::mock()`（僅測試使用）。
7. **`cli/qomni.nim`**：`clusterCancel`、`clusterList`、`clusterWorkers` 固定回應。
8. **`qomni/cluster_client.py`**：proto stub 未啟用，「先用 json-based fallback」。
9. **`qomni-core/qomni-ftqc`**：所有 `p_out`、`p_threshold` 常數為公式估算（屬 HEURISTIC，不得標為實驗結果）。

## 3. 未串接模組清單

- `qomni-qec` 整個 crate：未被 `qomni-bridge`、`qomni-cli`、Python pipeline、Nim CLI、Tauri 呼叫。
- `qomni-ftqc`、`qomni-lattice`、`qomni-runtime`、`qomni-mcts`、`qomni-dynamic`：僅 crate 內部與測試；未經 bridge/CLI/Studio 對外使用。
- Tauri `get_version` / `compile_circuit` / `get_lattice_schedule` / `get_candidates` / `get_noise_topology` / `get_qec_status` 均未接真 Rust 核心。
- `qomni/hardware_telemetry.py`、`qomni/cluster_client.py`、`qomni/cloud_providers` 未被 pipeline 匯入。
- 專案中**不存在** `qomni/qec/`、`stim`、`pymatching`、`sinter` 相關程式碼或依賴。

## 4. 需要保留 / 改名 / 替換 / 移除 的決策建議

### 保留（不破壞既有功能）
- `qomni/ir.py`、`qasm3_subset.py`、`candidate_manager.py`、`pipeline.py`、`rust_core.py` 與 8 個既有 engine。
- Rust 既有 parser/cost/scheduler/eqsat/verifier/bridge 的 rank/features/eqsat/lean 路徑。
- `qomni-ftqc`、`qomni-lattice`、`qomni-runtime`、`qomni-dynamic`、`qomni-mcts`（研究價值；需在報告標明 HEURISTIC / 非實測）。
- Studio `get_latest_run` 與現有 QCEC 顯示面板。

### 改名（保留 API 相容性需一併更新引用）
- `qomni-qec::MwpmDecoder` → 改名為 `GreedyDecoder`；`name()` 回 `"greedy-nearest-neighbour"`；文件與測試同步。
- `ClosedLoopResult::logical_failure_rate` → 例如 `heuristic_rate_estimate`；`decoding_latency_us` → `estimated_latency_us`，或在資料結構加入 `source_type: HEURISTIC`。
- `SyndromeExtractor` 文件與欄位標明「節點閾值擷取，不是電路 syndrome extraction」。

### 替換
- Studio `qec_status` mock → 改為讀真實 QEC report artifact；讀不到就回 `UNAVAILABLE` 及原因，不回假數字。
- `z3_engine.py::solve_with_noise`：要嘛真正實作 noise 約束，要嘛移除/回傳 UNSUPPORTED（Phase 6 處理）。

### 移除（或隔離）
- 正式路徑的 `engine_bridge::mock_response`（至少移除 `qec_status` 及所有用於正式 UI 的假資料；若保留開發模式需明確 flag 且 UI 顯示 MOCK）。
- `qomni-qec` 內假稱 MWPM / 實測率的欄位與行為（以新 pipeline 取代，舊原型可保留為明確標示的研究模組，不得進入正式報告）。
- `hardware_telemetry.MockConnector` 只留在測試，不在正式 selector 可達路徑。

### 新增（Phase 1+，尚未做）
- `qomni/qec/` Python 套件與 Experiment Specification schema（Python/Rust 共用 golden fixtures）。
- 固定版本依賴：`stim`、`pymatching`、`sinter`（需寫入 `requirements.txt` 並鎖版）。
- Rust 端實驗規格/狀態結構（僅資料契約與協調，不重寫模擬器）。

## 5. Phase 1 必要條件與風險

1. 先安裝 `requirements.txt`（含鎖定版本）與 Rust 工具鏈，取得可執行舊測試基準；本沙箱目前無法跑任何基準測試。
2. 確認 `stim`/`pymatching`/`sinter` 在目標 Python 版本的可用版本並鎖定；此輪未安裝任何套件。
3. 決定舊 `qomni-qec` 的處理方式（保留隔離研究模組 vs. 全面替換），此決策需使用者確認。
4. Studio 正式 QEC 頁面目前不存在，只有 mock 命令；Phase 6 才處理，Phase 1 先只定義 schema 與資料契約。
5. 專案版本號不一致（Python 0.6.0、Rust/Studio 0.9.0），需決定是否納入本次升級統一。

## 6. Phase 0 驗收對照

- [x] 完成完整模組清冊（§1）
- [x] 所有 QEC 輸出有明確資料來源分類（§1.3）
- [x] 找出全部 Mock fallback（§2）
- [x] 找出所有固定假數值（§2：0.000031、1.4、powf、0.1 等）
- [x] 找出所有尚未串接模組（§3）
- [x] 未修改程式碼、未將未完成功能宣稱為真實能力
- [!] 升級前測試基準：因缺少依賴與工具鏈，本輪無法取得；列為 Phase 1 前置工作
