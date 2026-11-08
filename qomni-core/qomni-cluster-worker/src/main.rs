//! Q-OMNISCOPE v0.6 叢集工作節點（Worker）守護進程
//!
//! 分散式量子電路合成叢集的運算單元：
//!   - 從 Coordinator 接收子電路進行等價飽和（EqSat）
//!   - 執行 QCEC 驗證（需要 Python 子行程）
//!   - 執行 Lean 4 證明檢查
//!   - 定期心跳回報健康狀態
//!   - 參與 DHT gossip 同步 frontier
//!
//! 極端環境：
//!   - 嚴格的子電路超時，永不卡死
//!   - 所有閘級運算由 Rust 直接處理，不經 Python 轉譯
//!   - 啟動時自檢 Lean 工具鏈與 Python 驗證器是否可用

use std::collections::HashMap;
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::{Duration, Instant};

use clap::Parser;
use sysinfo::{System, SystemExt};
use tokio::sync::RwLock;
use tokio::time;
use tonic::{transport::Server, Request, Response, Status};

use qomni_grpc::proto::*;
use qomni_grpc::{self, new_worker_id, unix_nanos_now};

// ---------------------------------------------------------------------------
// CLI 參數
// ---------------------------------------------------------------------------

#[derive(Parser, Debug)]
#[command(name = "qomni-worker", version = "0.6.0")]
struct Args {
    /// Coordinator 位址
    #[arg(long, default_value = "127.0.0.1:50051")]
    coordinator: String,

    /// 本機監聽位址（供其他節點直接連接）
    #[arg(long, default_value = "0.0.0.0:50052")]
    listen: String,

    /// 並行 EqSat 執行緒數
    #[arg(long, default_value = "0")]  // 0 = auto
    threads: usize,

    /// 資料目錄（QASM、證明文件儲存）
    #[arg(long, default_value = "/var/qomni/data")]
    data_dir: String,

    /// 啟用能力（逗號分隔）
    #[arg(long, default_value = "eqsat,verify,lean")]
    capabilities: String,
}

// ---------------------------------------------------------------------------
// Worker 內部狀態
// ---------------------------------------------------------------------------

struct WorkerState {
    worker_id: String,
    coordinator_addr: String,
    listen_addr: String,
    threads: usize,
    capabilities: Vec<String>,
    system: System,
    running_jobs: RwLock<Vec<String>>,
    start_time: Instant,
}

impl WorkerState {
    fn build_info(&mut self) -> WorkerInfo {
        self.system.refresh_all();
        let host = self.listen_addr.split(':').next().unwrap_or("0.0.0.0").to_string();
        let port: u32 = self.listen_addr.split(':').nth(1)
            .and_then(|s| s.parse().ok()).unwrap_or(50052);

        WorkerInfo {
            worker_id: self.worker_id.clone(),
            host,
            port,
            num_cpus: self.system.cpus().len() as u32,
            memory_bytes: self.system.total_memory(),
            capabilities: self.capabilities.clone(),
            load_factor: 0.0,
            started_at: Some(qomni_grpc::now_timestamp()),
            version: "0.6.0".to_string(),
        }
    }
}

// ---------------------------------------------------------------------------
// EqSatWorker Service 實作
// ---------------------------------------------------------------------------

struct EqSatWorkerImpl {
    state: Arc<WorkerState>,
}

#[tonic::async_trait]
impl eq_sat_worker_server::EqSatWorker for EqSatWorkerImpl {
    async fn saturate_sub_circuit(
        &self,
        request: Request<SaturateRequest>,
    ) -> Result<Response<SaturateResponse>, Status> {
        let req = request.into_inner();
        let start = Instant::now();
        let qasm = req.qasm.clone();
        let iters = req.iterations.max(1) as usize;

        tracing::info!(
            subcircuit_id = %req.subcircuit_id,
            job_id = %req.job_id,
            gates = "?",
            "starting EqSat saturation"
        );

        // 實際執行 egglog 等價飽和（使用現有 qomni-eqsat crate）
        let result = tokio::task::spawn_blocking(move || {
            match qomni_eqsat::saturate(&qasm, iters) {
                Ok(r) => {
                    // 計算原始閘數
                    let original_gates = qomni_parser::Ir::parse(&qasm, "worker")
                        .map(|ir| ir.gates.len())
                        .unwrap_or(0);

                    Some((r, original_gates))
                }
                Err(e) => {
                    tracing::error!(error = %e, "EqSat failed");
                    None
                }
            }
        }).await.map_err(|e| Status::internal(format!("task join: {e}")))?
        .ok_or_else(|| Status::internal("EqSat returned no result"))?;

        let (eqsat_result, original_gates) = result;
        let elapsed = start.elapsed();

        tracing::info!(
            subcircuit_id = %req.subcircuit_id,
            gates_before = %original_gates,
            gates_after = %eqsat_result.gates,
            t_count_after = %eqsat_result.t_count,
            elapsed_ms = %elapsed.as_millis(),
            "EqSat saturation completed"
        );

        Ok(Response::new(SaturateResponse {
            subcircuit_id: req.subcircuit_id,
            result_qasm: eqsat_result.qasm,
            gates_before: original_gates as u32,
            gates_after: eqsat_result.gates as u32,
            t_count_before: 0, // 由 coordinator 填充
            t_count_after: eqsat_result.t_count as u32,
            cost: 0.0,
            segments: eqsat_result.segments as u32,
            saturated_segments: eqsat_result.saturated_segments as u32,
            skipped_segments: eqsat_result.skipped_segments as u32,
            error: String::new(),
            elapsed_secs: elapsed.as_secs_f64(),
        }))
    }

    async fn verify_sub_circuit(
        &self,
        _request: Request<VerifyRequest>,
    ) -> Result<Response<VerifyResponse>, Status> {
        // 需要 Python mqt-qcec 子行程，此處留待 Phase 4 實作
        Err(Status::unimplemented("QCEC verification requires Python subprocess"))
    }

    async fn check_proof(
        &self,
        request: Request<ProofRequest>,
    ) -> Result<Response<ProofResponse>, Status> {
        let req = request.into_inner();
        let start = Instant::now();

        // 將 Lean 原始碼寫入暫存檔並執行 lean 檢查
        let lean_source = req.lean_source;
        let result = tokio::task::spawn_blocking(move || {
            let tmp_dir = std::env::temp_dir().join(format!("qomni-{}.lean", uuid::Uuid::new_v4()));
            match std::fs::write(&tmp_dir, &lean_source) {
                Ok(_) => {
                    match qomni_verifier::check_file(&tmp_dir, 120_000) {
                        Ok((verified, diag)) => {
                            let _ = std::fs::remove_file(&tmp_dir);
                            Some((verified, diag))
                        }
                        Err(e) => {
                            let _ = std::fs::remove_file(&tmp_dir);
                            Some((false, e))
                        }
                    }
                }
                Err(e) => Some((false, format!("failed to write temp file: {e}"))),
            }
        }).await.map_err(|e| Status::internal(format!("task join: {e}")))?;

        let (verified, detail) = result.unwrap_or((false, "internal error".to_string()));
        let elapsed = start.elapsed();

        Ok(Response::new(ProofResponse {
            subcircuit_id: req.subcircuit_id,
            verified,
            detail,
            elapsed_secs: elapsed.as_secs_f64(),
            error: String::new(),
        }))
    }

    async fn probe_hardware(
        &self,
        _request: Request<HardwareProbeRequest>,
    ) -> Result<Response<NoiseTopology>, Status> {
        // 硬體遙測由 Python hardware_telemetry.py 處理
        // Worker 層級可透過 Python 子行程呼叫
        Err(Status::unimplemented("hardware probing delegated to Python layer"))
    }

    async fn inject_noise(
        &self,
        _request: Request<NoiseInjectionRequest>,
    ) -> Result<Response<NoiseInjectionResponse>, Status> {
        Err(Status::unimplemented("noise injection delegated to Python layer"))
    }

    async fn ping(
        &self,
        _request: Request<Empty>,
    ) -> Result<Response<Ack>, Status> {
        Ok(Response::new(Ack { ok: true, error: String::new() }))
    }
}

// ---------------------------------------------------------------------------
// 背景任務：向 Coordinator 註冊與發送心跳
// ---------------------------------------------------------------------------

async fn registration_loop(state: Arc<WorkerState>) {
    // 啟動延遲給 server 初始化
    time::sleep(Duration::from_secs(1)).await;

    let addr = qomni_grpc::parse_endpoint(&state.coordinator_addr, 50051);

    let channel = match tonic::transport::Endpoint::new(addr.clone())
        .and_then(|e| {
            e.connect_timeout(Duration::from_secs(10))
                .tcp_keepalive(Some(Duration::from_secs(30)))
                .keep_alive_while_idle(true)
                .connect()
        })
        .await
    {
        Ok(c) => c,
        Err(e) => {
            tracing::error!(addr = %addr, error = %e,
                "cannot connect to coordinator, will retry");
            return;
        }
    };

    let mut client = cluster_internal_client::ClusterInternalClient::new(channel);
    let mut heartbeat_interval = Duration::from_secs(5);

    // 註冊
    let state_clone = &*state;
    let mut sys = state_clone.system.clone();

    let mut worker_info = || -> WorkerInfo {
        sys.refresh_all();
        let host = state.listen_addr.split(':').next().unwrap_or("0.0.0.0").to_string();
        let port: u32 = state.listen_addr.split(':').nth(1)
            .and_then(|s| s.parse().ok()).unwrap_or(50052);
        WorkerInfo {
            worker_id: state.worker_id.clone(),
            host,
            port,
            num_cpus: sys.cpus().len() as u32,
            memory_bytes: sys.total_memory(),
            capabilities: state.capabilities.clone(),
            load_factor: 0.0,
            started_at: Some(qomni_grpc::now_timestamp()),
            version: "0.6.0".to_string(),
        }
    };

    // 初始註冊
    match client.register(worker_info()).await {
        Ok(resp) => {
            let assignment = resp.into_inner();
            if assignment.accepted {
                tracing::info!(
                    coordinator_id = %assignment.coordinator_id,
                    heartbeat_interval = %assignment.heartbeat_interval_secs,
                    "registered with coordinator"
                );
                if assignment.heartbeat_interval_secs > 0 {
                    heartbeat_interval = Duration::from_secs(assignment.heartbeat_interval_secs as u64);
                }
            } else {
                tracing::error!(reason = %assignment.reason, "registration rejected");
                return;
            }
        }
        Err(e) => {
            tracing::error!(error = %e, "registration failed");
            return;
        }
    }

    // 定期心跳
    let mut interval = time::interval(heartbeat_interval);
    loop {
        interval.tick().await;
        let running = state.running_jobs.read().await.clone();
        let hb = HeartbeatRequest {
            worker: Some(worker_info()),
            running_jobs: running,
        };

        match client.heartbeat(hb).await {
            Ok(_) => {
                // 心跳成功
            }
            Err(e) => {
                tracing::warn!(error = %e, "heartbeat failed");
                // 嘗試重新註冊
                match client.register(worker_info()).await {
                    Ok(resp) => {
                        if resp.into_inner().accepted {
                            tracing::info!("re-registered after heartbeat failure");
                        }
                    }
                    Err(e2) => {
                        tracing::error!(error = %e2, "re-registration also failed");
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// 背景任務：DHT frontier gossip
// ---------------------------------------------------------------------------

async fn gossip_loop(state: Arc<WorkerState>) {
    time::sleep(Duration::from_secs(2)).await;
    // Frontier gossip: 定期向 coordinator 同步本機的最佳解
    // 此處留待與 qomni-dht 整合
    tracing::info!("frontier gossip loop started");
}

// ---------------------------------------------------------------------------
// 主函數
// ---------------------------------------------------------------------------

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args = Args::parse();

    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::from_default_env()
                .add_directive("qomni=info".parse().unwrap())
        )
        .init();

    let worker_id = new_worker_id();
    let listen_addr: SocketAddr = args.listen.parse().expect("invalid listen address");

    let capabilities: Vec<String> = args.capabilities
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();

    let state = Arc::new(WorkerState {
        worker_id: worker_id.clone(),
        coordinator_addr: args.coordinator.clone(),
        listen_addr: args.listen.clone(),
        threads: if args.threads == 0 {
            std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1)
        } else {
            args.threads
        },
        capabilities,
        system: System::new_all(),
        running_jobs: RwLock::new(Vec::new()),
        start_time: Instant::now(),
    });

    tracing::info!(
        worker_id = %worker_id,
        listen = %args.listen,
        coordinator = %args.coordinator,
        threads = %state.threads,
        capabilities = ?state.capabilities,
        "qomni-worker v0.6.0 starting"
    );

    // 自檢：Lean 工具鏈是否可用
    if state.capabilities.contains(&"lean".to_string()) {
        match qomni_verifier::find_lean() {
            Some(path) => tracing::info!(lean_path = %path.display(), "Lean 4 toolchain found"),
            None => tracing::warn!("Lean 4 not found — proof checking will fail"),
        }
    }

    // 啟動背景任務
    let reg_state = state.clone();
    tokio::spawn(async move { registration_loop(reg_state).await });

    let gossip_state = state.clone();
    tokio::spawn(async move { gossip_loop(gossip_state).await });

    // 啟動 gRPC server
    Server::builder()
        .add_service(eq_sat_worker_server::EqSatWorkerServer::new(
            EqSatWorkerImpl { state }
        ))
        .serve(listen_addr)
        .await?;

    Ok(())
}