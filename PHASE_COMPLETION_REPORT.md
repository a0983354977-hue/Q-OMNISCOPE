# Q-OMNISCOPE QEC 整合完成報告（Phase 0–9）

日期：2026-12-19

## 1. 修改檔案清單

- `qomni/__main__.py` — 新增 `qec` 子命令入口。
- `qomni/engines/z3_engine.py` — `solve_with_noise` 改為明確回傳 `unsupported`，不再忽略 noise 參數冒充 noise-aware。
- `requirements.txt` — 鎖定 `stim==1.16.0`、`pymatching==2.4.0`、`sinter==1.16.0`、`numpy==2.5.5`。
- `qomni-core/qomni-qec/src/lib.rs` — `MwpmDecoder` 改名 `GreedyDecoder`；`ClosedLoopResult` 欄位改名 `heuristic_logical_failure_rate`、`estimated_decoding_latency_us`；`SyndromeExtractor` 文件標明不是電路 syndrome extraction；掛載 `spec` 模組。
- `qomni-core/qomni-qec/Cargo.toml` — 新增 `serde`、`serde_json`。
- `qomni-core/qomni-bridge/src/lib.rs` — 新增 `qec_validate` op；`cluster_submit` / `cluster_status` / `hardware_probe` 改為明確 unavailable 錯誤；移除 mock 成功回應。
- `qomni-core/qomni-bridge/Cargo.toml` — 新增 `qomni-qec` 相依。
- `qomni-core/Cargo.lock` — 由 cargo 更新。
- `cli/qomni.nim` — `clusterCancel` / `clusterList` / `clusterWorkers` 改為明確 unavailable。
- `qomniscope-studio/src-tauri/src/engine_bridge.rs` — 移除全部 `mock_response`，改為回傳 `UNAVAILABLE` 錯誤。
- `qomniscope-studio/src-tauri/src/commands.rs` — 新增 `get_latest_qec_report`；新增測試。
- `qomniscope-studio/src-tauri/src/lib.rs` — 註冊 `get_latest_qec_report`。
- `qomniscope-studio/src/App.tsx` — QEC 面板顯示真實 `latest-qec-report.json` 欄位；無資料顯示空狀態；非正式來源不顯示數據。
- `README.md` — 更新 QEC 說明與命令。

## 2. 新增檔案清單

- `schemas/qec_experiment.schema.json` — Python / Rust 共用 experiment schema。
- `qomni/qec/__init__.py`
- `qomni/qec/_deps.py`
- `qomni/qec/experiment.py`
- `qomni/qec/circuit_validator.py`
- `qomni/qec/stim_builder.py`
- `qomni/qec/stim_engine.py`
- `qomni/qec/dem_engine.py`
- `qomni/qec/dem_validator.py`
- `qomni/qec/dem_artifact.py`
- `qomni/qec/matching_adapter.py`
- `qomni/qec/decoder_validator.py`
- `qomni/qec/decoder_engine.py`
- `qomni/qec/statistics.py`
- `qomni/qec/sampling_engine.py`
- `qomni/qec/experiment_runner.py`
- `qomni/qec/experiment_resume.py`
- `qomni/qec/evidence.py`
- `qomni/qec/cli.py`
- `qomni-core/qomni-qec/src/spec.rs` — Rust schema structs / validation / golden fixture 測試。
- `tests/test_qec.py` — 41 個 QEC 測試。
- `tests/fixtures/qec/*.json` — Python / Rust 共用 golden fixtures。
- `PHASE0_AUDIT.md`

## 3. 刪除檔案清單

- 無。

## 4. 真實依賴與版本

- Python 3.12.3（沙箱）
- `stim==1.16.0`
- `pymatching==2.4.0`
- `sinter==1.16.0`
- `numpy==2.5.5`
- 既有依賴 `pyzx`、`qiskit`、`mqt-qcec`、`z3-solver`、`gudhi` 已安裝於 `.venv`。
- Rust stable 1.100.1（透過 rustup 安裝於本環境）。

## 5. 執行測試與結果

| 命令 | 結果 |
|---|---|
| `.venv/bin/python -m unittest tests.test_qec -v` | 41 passed |
| `.venv/bin/python -m unittest tests.test_v02` | 33 passed |
| `.venv/bin/python -m unittest discover -s tests` | 74 passed（連續兩次 OK；更早一次曾出現 1 個 legacy 測試短暫失敗，之後未重現） |
| `cargo test -p qomni-qec -p qomni-bridge` | 27 + 7 passed |
| `cargo test`（13 個非 gRPC crate） | 全部 passed |
| `npm ci && npm run build`（Studio） | tsc + vite build 成功 |
| benchmark 矩陣：`x`/`z` × d={3,5,7} × r={3,5,7} × p={0.001,0.005}（64 shots） | 36/36 COMPLETED，完整證據存於 `out/qec/benchmark/<id>/` |
| `python -m qomni qec verify-evidence --experiment-dir out/qec/benchmark/qec-z-d7-r7-p0.005` | `valid: true` |

## 6. 尚未完成 / 已明確標示的限制

- Tauri Rust 桌面 crate 無法在此 Linux 沙箱完成 `cargo check`：缺少系統套件 `glib-2.0`（`glib-2.0.pc`）。前端 TypeScript/Vite build 已通過；Tauri 後端命令未經編譯驗證。
- Sinter `collect()` 公開 API 不接受 seed；`random_seed` 控制直接 Stim 驗證取樣，Sinter 批次統計使用其自身隨機性，不宣稱逐位元可重現（報告 `seed_note` 已記錄）。
- 完整 Rust workspace（含 `qomni-grpc`、cluster crates）需 `protoc`，本環境未安裝，因此僅測試 13 個非 gRPC crate。
- 舊 `qomni-qec` crate 保留為研究原型；內部 `GreedyDecoder`、`MockDecoder`、節點閾值 `SyndromeExtractor` 與 heuristic 估算已標明，且不進入正式 QEC 報告流程。
- 最佳化前後電路 QEC 比較未實作；QCEC 仍只負責等價性，QEC 統計只負責模擬表現，兩者未互相取代。
