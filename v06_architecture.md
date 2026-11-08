# Q-OMNISCOPE v0.6 戰略技術藍圖

> **分散式量子電路雲端合成叢集 · 即時硬體反饋閉環**
>
> 奠基於 v0.1–v0.5：Unified IR → 多重引擎候選 → Rust 平行排程 →
> egglog 等價飽和 → Z3 約束求解 → Lean 4 形式化驗證 → GUDHI 拓撲分析

---

## 目錄

1. [現狀分析：v0.5 的成就與單機極限](#1-現狀分析v05-的成就與單機極限)
2. [v0.6 核心技術突破](#2-v06-核心技術突破)
3. [分散式 E-graph 與平行等價飽和叢集](#3-分散式-e-graph-與平行等價飽和叢集)
4. [實體硬體即時反饋閉環](#4-實體硬體即時反饋閉環)
5. [系統架構擴充與多語言協作](#5-系統架構擴充與多語言協作)
6. [元件級實作路徑](#6-元件級實作路徑)
7. [API 規範與合約](#7-api-規範與合約)
8. [里程碑與路線圖](#8-里程碑與路線圖)
9. [附錄：檔案變更清單](#9-附錄檔案變更清單)

---

## 1. 現狀分析：v0.5 的成就與單機極限

### 1.1 已實現的完整基礎

| 層次 | 元件 | 狀態 | 說明 |
|------|------|------|------|
| **IR** | `qomni/ir.py` (878 行) | ✅ | 自建 OpenQASM 2.0 前端，支援 gate 定義、參數替換、pi 運算 |
| **Rust core** | 7 個 crate，C ABI `qomni_core.dll` | ✅ | parser / cost / scheduler / eqsat / verifier / bridge / cli |
| **引擎** | 8 個 Python engines | ✅ | pyzx / quartz / qiskit / eqsat / qcec / lean / topology / z3 |
| **等價飽和** | `qomni-eqsat` 自建 egglog E-graph | ✅ | Clifford+T 分段飽和，相位融合 64 條規則，最大 400 閘/段 |
| **形式化驗證** | `Identities.lean` + `qomni-verifier` | ✅ | 高斯整數矩陣，decide 策略零公理檢查 |
| **Z3 求解** | `z3_engine.py` 使用 z3.Optimize | ✅ | 硬體約束下的成本最優候選選取 |
| **成本模型** | Rust + Python 雙核心一致 | ✅ | gates / T-count / depth / swaps + routing 距離 |
| **驗證鏈** | MQT QCEC 裁判 | ✅ | 失敗自動回退下一候選 |
| **CLI** | Nim `qomni` + Rust `qomni-cli` | ✅ | optimize / core-info / core rank / core features |

### 1.2 單機極限 vs v0.6 目標

```
┌──────────────────────────────┬──────────────────────────────────────┐
│         v0.5 單機極限          │          v0.6 分散式目標              │
├──────────────────────────────┼──────────────────────────────────────┤
│ 唯一並行：std::thread::scope   │ 多節點 Ray/gRPC 叢集分散排程           │
│ 記憶體：單機 E-graph 易爆炸    │ 分散式 DHT 同步全域最優解邊界            │
│ 電路規模：百~千級閘            │ 萬~億級閘（容錯量子演算法）              │
│ 硬體感知：離線 coupling map    │ 即時 QPU Calibration Data 動態注入    │
│ 部署：單機 Python/ Rust 進程  │ 雲端容器化 + 叢集提交 + API Gateway    │
│ 語言互通：ctypes + Nim DLL   │ gRPC 服務間通訊 + REST 管理平面        │
│ 驗證：單線 QCEC + Lean       │ 分散式平行裁判 + 非同步形式化證明         │
└──────────────────────────────┴──────────────────────────────────────┘
```

---

## 2. v0.6 核心技術突破

```
                    ┌─────────────────────────────────────┐
                    │      Nim Distributed CLI Gateway      │
                    │   qomni cluster submit --nodes=64     │
                    └────────────┬────────────────────────┘
                                 │ 任務分割 (Circuit Partitioner)
                                 ▼
              ╔═══════════════════════════════════════════╗
              ║     Distributed Rust Ray Cluster          ║
              ║  (gRPC worker pool + DHT EqSat state)     ║
              ╚═══════════════════════════════════════════╝
                     │           │            │
            ┌────────┘    ┌──────┘    ┌───────┘
            ▼              ▼           ▼
      ┌──────────┐  ┌──────────┐ ┌──────────┐
      │ Worker 1 │  │ Worker 2 │ │ Worker N │  ← 平行 egglog 飽和
      │ 子圖 A   │  │ 子圖 B   │ │ 子圖 ... │
      └────┬─────┘  └────┬─────┘ └────┬─────┘
           │              │            │
           └──────────────┴────────────┘
                          │  DHT 合併全域最優解
                          ▼
              ╔═══════════════════════════════════════════╗
              ║  Real-time QPU Telemetry Injector         ║
              ║  IBM Runtime / AWS Braket / 自定義 API     ║
              ╚═══════════════════════════════════════════╝
                          │ 即時雜訊圖譜
                          ▼
              ╔═══════════════════════════════════════════╗
              ║  Z3 SMT + 硬體熱點約束求解                  ║
              ║  注入即時 error_rate, T1, T2, crosstalk    ║
              ╚═══════════════════════════════════════════╝
                          │ 避開熱點之路徑選擇
                          ▼
              ╔═══════════════════════════════════════════╗
              ║  分散式裁判：平行 QCEC + 非同步 Lean 4     ║
              ║  每條子電路獨立驗證，組合後全域等價證明     ║
              ╚═══════════════════════════════════════════╝
                          │
                          ▼
              ┌─────────────────────────────────────────┐
              │   Certified & Hardware-Optimized QASM   │
              │   + 形式化證明證書 (.lean / .json)        │
              └─────────────────────────────────────────┘
```

---

## 3. 分散式 E-graph 與平行等價飽和叢集

### 3.1 電路分割策略（Circuit Partitioner）

現有 `qomni-eqsat` 已將電路在 measurement/reset/barrier 處分段。
v0.6 擴充為多層次分割：

```rust
// 新 crate: qomni-partitioner
enum SplitStrategy {
    /// 在 measurement/reset 天然邊界分段（現有行為）
    ByWalls,
    /// 按邏輯量子位元數分塊（適用於多個獨立暫存器）
    ByQubitGroup { groups: Vec<Vec<u32>> },
    /// 按閘極深度均分（適用於長而連續的電路）
    ByDepthChunks { chunk_size: usize },
    /// 拓撲感知切割（最小化跨子圖通訊）
    TopologyAware { max_qubits_per_subcircuit: u32 },
}
```

**輸出**：`Vec<SubCircuit>`，每個包含：
- `id: UUID`
- `qasm: String`
- `metadata`: 原始位置、相依性列表、邊界閘

### 3.2 分散式 EqSat gRPC 協定

```
// proto/qomni_cluster.proto

service EqSatWorker {
    // 提交子圖進行等價飽和
    rpc SaturateSubCircuit(SaturateRequest) returns (SaturateResponse);

    // 同步全域 E-graph 邊界（DHT gossip）
    rpc SyncFrontier(FrontierDelta) returns (Ack);

    // Worker 健康狀態與負載
    rpc Heartbeat(WorkerStatus) returns (Ack);
}

service ClusterCoordinator {
    // Nim CLI / API Gateway 提交全域任務
    rpc SubmitJob(JobSpec) returns (JobHandle);

    // 查詢任務狀態
    rpc GetJobStatus(JobHandle) returns (JobStatus);

    // 取消任務
    rpc CancelJob(JobHandle) returns (Ack);
}

message SaturateRequest {
    string job_id = 1;
    string subcircuit_id = 2;
    string qasm = 3;
    uint32 iterations = 4;
    repeated string rewrite_rules = 5;
    string cost_objective = 6;
}
```

### 3.3 分散式雜湊表（DHT）全域最優解同步

```rust
// qomni-dht crate
struct FrontierEntry {
    hash: u64,         // 結構雜湊（現有 structural_hash）
    cost: f64,         // 該節點所知的最佳成本
    worker_id: String, // 擁有該最佳解的 worker
    timestamp: Instant,
}

struct DistributedFrontier {
    local: HashMap<u64, FrontierEntry>,
    gossip_peers: Vec<String>,  // gRPC 端點列表
    convergence_threshold: f64, // 全域收斂判定門檻
}
```

**收斂演算法**：
1. 每個 worker 完成區域飽和後，取其 `extract` 最小成本的 E-graph 節點
2. 透過 gossip 協定廣播 `(hash, cost, worker_id)` 到所有節點
3. 當所有節點的 frontier 在 `convergence_threshold` 內一致時，宣告全域收斂
4. Coordinator 從全域最低成本的 worker 提取最終 QASM

### 3.4 Rust crate 新增

| crate | 相依 | 功能 |
|-------|------|------|
| `qomni-partitioner` | qomni-parser | 電路分割策略 |
| `qomni-grpc` | tonic, prost, tokio | gRPC server/client |
| `qomni-dht` | (無外部相依) | 分散式 frontier 同步 |
| `qomni-cluster-worker` | qomni-eqsat, qomni-grpc, qomni-dht | 實際 worker 守護進程 |
| `qomni-coordinator` | qomni-grpc, qomni-dht, qomni-partitioner | 叢集協調器 |

---

## 4. 實體硬體即時反饋閉環

### 4.1 硬體遙測抽象層

```python
# qomni/hardware_telemetry.py — 新模組
"""
硬體即時遙測資料擷取與雜訊圖譜建構。

支援後端：
- IBM Quantum (IBM Runtime / qiskit-ibm-runtime)
- AWS Braket
- 本地模擬器 (MockNoiseModel for testing)
"""

@dataclass
class QubitCalibration:
    qubit_id: int
    t1_us: float               # 退相干時間 T1 (μs)
    t2_us: float               # 退相干時間 T2 (μs)
    readout_error: float       # 讀取錯誤率
    gate_error: float          # 單量子位元閘錯誤率 (mean)
    cx_error: float            # CNOT 錯誤率
    frequency_ghz: float       # 頻率 (GHz)
    anharmonicity_mhz: float   # 非諧性 (MHz)
    timestamp: datetime

@dataclass
class CrosstalkMatrix:
    """時序相關的串擾強度，用於 Z3 約束注入"""
    pairs: dict[tuple[int, int], float]  # (q_i, q_j) -> crosstalk_strength

@dataclass
class NoiseTopology:
    """即時雜訊圖譜：成本模型覆蓋的完整硬體狀態"""
    qubits: dict[int, QubitCalibration]
    crosstalk: CrosstalkMatrix
    coupling_map: list[tuple[int, int]]
    backend_name: str
    measured_at: datetime
```

### 4.2 即時雜訊注入管道

```
IBM Runtime API ──┐
AWS Braket API ───┤──> HardwareTelemetry.poll(target_backend)
自定義 QPU API ───┘
                          │
                          ▼
                  NoiseTopology 物件
                          │
               ┌──────────┼──────────┐
               ▼          ▼          ▼
        Rust 成本模型   Z3 約束     Qiskit 編譯
        (routing_cost  (max_error  (noise_adaptive
         + error_weight)  thresholds)   transpile)
```

### 4.3 Z3 硬體熱點約束擴充

現有 `z3_engine.py` 處理離線靜態約束。v0.6 擴充：

```python
# qomni/engines/z3_engine.py (擴充)
def solve_with_noise(
    pool: list[Candidate],
    noise: NoiseTopology,
    *,
    objective: str = "balanced",
    error_threshold: float = 0.01,  # 全域錯誤率上限
) -> dict:
    """
    將即時硬體雜訊直接編碼為 Z3 約束：
    - 避開 error_rate > threshold 的量子位元
    - 最小化在高串擾邊上的 CX 閘
    - 根據 T1/T2 對深度施加動態上限
    """
    # 為每個候選電路評估其對當前雜訊圖譜的適應度
    # 返回滿足即時硬體約束的最佳候選
```

### 4.4 動態繞道路徑重合成

當系統偵測到某個量子位元即時錯誤率過高時：

```python
# qomni/hardware_telemetry.py
def dynamic_reroute(
    original: CircuitIR,
    noise: NoiseTopology,
    hot_qubits: set[int],  # 即時錯誤率過高的位元
) -> CircuitIR:
    """
    1. 識別所有作用在 hot_qubits 上的閘
    2. 嘗試就地 SWAP 遷移到相鄰健康位元
    3. 重新合成避開熱點的等效電路
    4. 返回重新映射後的電路 + 遷移日誌
    """
```

---

## 5. 系統架構擴充與多語言協作

### 5.1 Nim CLI → 分散式叢集控制中樞

```nim
## cli/qomni.nim (擴充)

## 新增子命令：
##   qomni cluster submit <input.qasm> --nodes=64 --provider=aws/ibm/local
##   qomni cluster status <job_id>
##   qomni cluster cancel <job_id>
##   qomni cluster list
##   qomni cluster workers

## 新增子命令：
##   qomni hardware probe [--backend FakeSherbrooke]
##   qomni hardware monitor [--interval 10]
##     └─ 即時顯示量子位元錯誤率熱力圖

## 擴充 qomni optimize 以支援：
##   qomni optimize input.qasm --distributed --nodes=16
##     └─ 自動使用雲端叢集加速
```

### 5.2 Rust 核心 → 分散式節點守護進程

```rust
// qomni-cluster-worker/src/main.rs — 新二進位
/// qomni-worker：叢集工作節點守護進程
///
/// 啟動方式：
///   qomni-worker --coordinator=10.0.0.1:50051 --listen=0.0.0.0:50052
///                --data-dir=/var/qomni/data --threads=16
///
/// 功能：
///   1. 向 Coordinator 註冊並定期發送 Heartbeat
///   2. 接收 SaturateSubCircuit 請求，執行等價飽和
///   3. 參與 DHT gossip 同步全域 frontier
///   4. 執行非同步 Lean 4 證明檢查
///   5. 執行子電路 QCEC 驗證
fn main() {
    // 初始化 gRPC server + tonic
    // 連接到 Coordinator
    // 進入事件迴圈
}
```

### 5.3 Python → 雲端硬體互動 Workers

```
qomni/
├── hardware_telemetry.py      ← 新：硬體遙測抽象層
├── cluster_client.py          ← 新：gRPC 叢集客戶端
├── engines/
│   ├── qiskit_engine.py       ← 擴充：支援即時後端 calibration 資料
│   ├── z3_engine.py           ← 擴充：支援 NoiseTopology 約束注入
│   ├── qcec_engine.py         ← 擴充：支援多線平行驗證
│   └── lean_engine.py         ← 擴充：支援非同步證明提交
```

### 5.4 容器化部署

```dockerfile
# Dockerfile.worker — 工作節點
FROM rust:1.85-slim AS builder
WORKDIR /app
COPY qomni-core/ .
RUN cargo build --release -p qomni-cluster-worker

FROM python:3.12-slim
RUN pip install grpcio protobuf z3-solver mqt-qcec
COPY --from=builder /app/target/release/qomni-worker /usr/local/bin/
COPY qomni/ /app/qomni/
COPY .tools/lean-*/bin/lean /usr/local/bin/
ENTRYPOINT ["qomni-worker"]
```

```yaml
# docker-compose.yml — 本地開發叢集
version: "3.9"
services:
  coordinator:
    build:
      context: .
      dockerfile: Dockerfile.coordinator
    ports:
      - "50051:50051"
    environment:
      - RUST_LOG=info

  worker:
    build:
      context: .
      dockerfile: Dockerfile.worker
    deploy:
      replicas: 4
    depends_on:
      - coordinator
    environment:
      - QOMNI_COORDINATOR=coordinator:50051
```

---

## 6. 元件級實作路徑

### 6.1 Phase 1 — 基礎設施層（預估 3–4 週）

| 步驟 | 檔案 | 說明 |
|------|------|------|
| 1.1 | `proto/qomni_cluster.proto` | 定義 gRPC service 與 message |
| 1.2 | `qomni-core/qomni-grpc/Cargo.toml` | 新 crate: tonic + prost 相依 |
| 1.3 | `qomni-core/qomni-grpc/src/lib.rs` | gRPC server/client stub 生成 |
| 1.4 | `qomni-core/qomni-partitioner/src/lib.rs` | 電路分割策略實作 |
| 1.5 | `qomni-core/qomni-dht/src/lib.rs` | 分散式 frontier 同步 |
| 1.6 | `qomni/hardware_telemetry.py` | 硬體遙測抽象層 |
| 1.7 | `qomni/cluster_client.py` | Python gRPC 客戶端 |

### 6.2 Phase 2 — 叢集核心（預估 4–5 週）

| 步驟 | 檔案 | 說明 |
|------|------|------|
| 2.1 | `qomni-core/qomni-coordinator/src/main.rs` | Coordinator 守護進程 |
| 2.2 | `qomni-core/qomni-cluster-worker/src/main.rs` | Worker 守護進程 |
| 2.3 | `qomni-core/qomni-bridge/src/lib.rs` | 擴充：新增 `op=cluster_submit` |
| 2.4 | `cli/qomni.nim` | 擴充：`cluster submit/status/cancel` |
| 2.5 | `qomni-core/Cargo.toml` | 新增 workspace members |
| 2.6 | `Dockerfile.worker`, `Dockerfile.coordinator` | 容器化 |

### 6.3 Phase 3 — 硬體反饋閉環（預估 3–4 週）

| 步驟 | 檔案 | 說明 |
|------|------|------|
| 3.1 | `qomni/hardware_telemetry.py` | 實作 IBM Runtime / AWS Braket 連接器 |
| 3.2 | `qomni/engines/z3_engine.py` | 擴充：`solve_with_noise()` |
| 3.3 | `qomni-core/qomni-cost/src/lib.rs` | 擴充：雜訊感知加權成本 |
| 3.4 | `qomni/engines/qiskit_engine.py` | 擴充：noise_adaptive transpile |
| 3.5 | `qomni/ir.py` | 可選：擴充 `dynamic_reroute()` |

### 6.4 Phase 4 — 分散式驗證與整合（預估 3–4 週）

| 步驟 | 檔案 | 說明 |
|------|------|------|
| 4.1 | `qomni/engines/qcec_engine.py` | 擴充：平行多子電路驗證 |
| 4.2 | `qomni/engines/lean_engine.py` | 擴充：非同步證明提交 |
| 4.3 | `qomni/pipeline.py` | 擴充：支援分散式執行模式 |
| 4.4 | `qomni/__init__.py` | 版本更新 v0.6.0 |
| 4.5 | `qomni-core/qomni-verifier/src/lib.rs` | 擴充：gRPC 遠端證明檢查 |
| 4.6 | `tests/` | 整合測試 |

---

## 7. API 規範與合約

### 7.1 gRPC API 合約

```protobuf
// === 作業提交與管理 ===
service ClusterCoordinator {
    rpc SubmitJob(JobSpec) returns (JobHandle);
    rpc GetJobStatus(JobHandle) returns (JobStatus);
    rpc ListJobs(Empty) returns (JobList);
    rpc CancelJob(JobHandle) returns (Ack);
    rpc StreamJobLogs(JobHandle) returns (stream LogLine);
}

// === Worker 節點 ===
service EqSatWorker {
    rpc SaturateSubCircuit(SaturateRequest) returns (SaturateResponse);
    rpc VerifySubCircuit(VerifyRequest) returns (VerifyResponse);  // QCEC
    rpc CheckProof(ProofRequest) returns (ProofResponse);          // Lean 4
}

// === 叢集內 gossip ===
service ClusterInternal {
    rpc Register(WorkerInfo) returns (CoordinatorAssignment);
    rpc Heartbeat(HeartbeatRequest) returns (HeartbeatResponse);
    rpc SyncFrontier(FrontierDelta) returns (Ack);
    rpc FetchBest(FetchRequest) returns (FetchResponse);
}
```

### 7.2 擴充 Rust C ABI（向後相容）

現有 `qomni_bridge` 保持全部現有函數不變。新增：

```c
// 新增 C ABI 入口點（可選，用於 Nim CLI 直接提交叢集任務）
QomniBuf* qomni_cluster_submit(const char* json_spec);
QomniBuf* qomni_cluster_status(const char* job_id);
QomniBuf* qomni_hardware_probe(const char* backend_name);

// 版本號提升至 2
uint32_t qomni_abi_version(void);  // 回傳 2
```

### 7.3 Nim CLI 介面擴充

```bash
# 叢集相關
qomni cluster submit input.qasm \
    --nodes 64 \
    --provider aws \
    --region us-east-1 \
    --instance-type c7i.8xlarge \
    --timeout 3600 \
    [其他 optimize 選項...]

qomni cluster status job-abc123
qomni cluster cancel job-abc123
qomni cluster list                 # 列出所有歷史任務
qomni cluster workers              # 列出線上 worker 節點

# 硬體相關
qomni hardware probe --backend FakeSherbrooke
qomni hardware monitor --interval 30  # 每 30 秒更新硬體熱力圖

# 現有命令增強
qomni optimize input.qasm --distributed --nodes=16
```

### 7.4 雲端提供者抽象

```python
# qomni/cloud_providers/__init__.py — 新套件
"""
雲端提供者抽象層：統一的叢集資源管理介面。

class CloudProvider(ABC):
    @abstractmethod
    def launch_workers(self, count: int, instance_type: str) -> list[str]: ...
    @abstractmethod
    def terminate_workers(self, ids: list[str]): ...
    @abstractmethod
    def get_coordinator_endpoint(self) -> str: ...

實作：
- LocalProvider: Docker Compose 本地叢集
- AWSProvider: EC2 + ECS 或 EKS
- GCPProvider: GKE / Cloud Run
- IBMRuntimeProvider: IBM Quantum 整合
"""
```

---

## 8. 里程碑與路線圖

```
Phase 1: 基礎設施層 ─── 3–4 週
  [W1] gRPC proto + qomni-grpc crate
  [W2] qomni-partitioner (電路分割)
  [W3] qomni-dht (分散式 frontier)
  [W4] hardware_telemetry.py + cluster_client.py

Phase 2: 叢集核心 ─── 4–5 週
  [W5-6] Coordinator + Worker 守護進程
  [W7]   Nim CLI cluster 子命令
  [W8]   Docker 容器化 + 本地叢集測試
  [W9]   端到端分散式 EqSat 驗證

Phase 3: 硬體反饋閉環 ─── 3–4 週
  [W10] IBM Runtime / AWS Braket 連接器
  [W11] Z3 雜訊感知約束 + Rust 成本擴充
  [W12] 動態繞道重合成
  [W13] 硬體閉環端到端測試

Phase 4: 分散式驗證 + 整合 ─── 3–4 週
  [W14] 平行 QCEC + 非同步 Lean 4
  [W15] pipeline.py 分散式模式
  [W16] 整合測試 + 效能基準
  [W17] 文件 + 部署指南

總預估：13–17 週
```

---

## 9. 附錄：檔案變更清單

### 9.1 新檔案

```
proto/qomni_cluster.proto                # gRPC 協定定義
qomni-core/qomni-grpc/Cargo.toml         # gRPC crate
qomni-core/qomni-grpc/src/lib.rs         # gRPC 實作
qomni-core/qomni-grpc/build.rs           # protobuf 編譯
qomni-core/qomni-partitioner/Cargo.toml  # 電路分割 crate
qomni-core/qomni-partitioner/src/lib.rs
qomni-core/qomni-dht/Cargo.toml          # 分散式 DHT crate
qomni-core/qomni-dht/src/lib.rs
qomni-core/qomni-coordinator/Cargo.toml  # Coordinator 二進位
qomni-core/qomni-coordinator/src/main.rs
qomni-core/qomni-cluster-worker/Cargo.toml  # Worker 二進位
qomni-core/qomni-cluster-worker/src/main.rs
qomni/hardware_telemetry.py              # 硬體遙測抽象層
qomni/cluster_client.py                  # Python gRPC 客戶端
qomni/cloud_providers/__init__.py        # 雲端提供者抽象
qomni/cloud_providers/local.py
qomni/cloud_providers/aws.py
qomni/cloud_providers/ibm.py
Dockerfile.worker                        # 容器映象
Dockerfile.coordinator
docker-compose.yml                       # 本地開發叢集
```

### 9.2 修改檔案

```
cli/qomni.nim                            # +cluster submit/status/cancel
                                         # +hardware probe/monitor
qomni-core/Cargo.toml                    # +新 workspace members
qomni-core/qomni-bridge/src/lib.rs       # +op=cluster_submit
                                         # +op=hardware_probe
                                         # +abi_version=2
qomni-core/qomni-cost/src/lib.rs         # +error_weight 雜訊感知
qomni/__init__.py                        # v0.6.0
qomni/pipeline.py                        # +distributed=True 模式
qomni/engines/z3_engine.py               # +solve_with_noise()
qomni/engines/qiskit_engine.py           # +noise_adaptive transpile
qomni/engines/qcec_engine.py             # +平行驗證支援
qomni/engines/lean_engine.py             # +非同步證明提交
qomni/ir.py                              # +dynamic_reroute() 可選
qomni-core/qomni-verifier/src/lib.rs     # +gRPC 遠端證明檢查
qomni-core/qomni-scheduler/src/lib.rs    # +遠端工作提交支援
qomni/rust_core.py                       # +cluster_submit()
                                         # +hardware_probe()
requirements.txt                         # +grpcio, protobuf, qiskit-ibm-runtime
```

### 9.3 保持不變（無需修改）

```
qomni-core/qomni-parser/                 # 解析器無需變動
qomni-core/qomni-eqsat/                  # EqSat 引擎內部不變（僅新增遠端呼叫包裝）
qomni/engines/pyzx_engine.py             # ZX-calculus 不變
qomni/engines/quartz_engine.py           # Quartz 規則搜索不變
qomni/engines/topology_engine.py         # GUDHI 拓撲分析不變
qomni/lean/Identities.lean               # Lean 4 恆等式不變
samples/                                 # QASM 樣例不變
tests/test_v02.py                        # 現有測試不變（新增分散式測試另開檔案）
tools/gen_chaos.py                       # 隨機電路生成器不變
```

---

> **v0.6 完成後，Q-OMNISCOPE 將從「頂尖的單機數學與驗證研究平台」正式躍升為**
> **「支援分散式叢集運算、具備即時硬體感知與形式化安全保證的次世代量子編譯超算作業系統」。**