//! Q-OMNISCOPE v0.6 叢集協調器（Coordinator）守護進程
//!
//! 分散式量子電路合成叢集的大腦：
//!   - 接收使用者作業提交
//!   - 管理 Worker 節點註冊與心跳
//!   - 電路分割與任務分派
//!   - DHT frontier 聚合與全域收斂判斷
//!   - 結果收集與證明鏈整合
//!
//! 極端環境：
//!   - 所有 worker 超時有嚴格的 deadline
//!   - 部分子電路失敗不影響整體（partial failure 處理）
//!   - 無狀態設計 — 協調器崩潰可重啟（作業由 worker 繼續）

use std::collections::HashMap;
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::{Duration, Instant};

use clap::Parser;
use dashmap::DashMap;
use tokio::sync::{mpsc, RwLock};
use tokio::time;
use tonic::{transport::Server, Request, Response, Status};

use qomni_dht::{LocalDHT, FrontierEntry, new_entry};
use qomni_grpc::proto::*;
use qomni_grpc::{ClusterError, ClusterResult};
use qomni_partitioner::{self, PartitionResult, SplitStrategy, SubCircuit};

// ---------------------------------------------------------------------------
// CLI 參數
// ---------------------------------------------------------------------------

#[derive(Parser, Debug)]
#[command(name = "qomni-coordinator", version = "0.6.0")]
struct Args {
    /// 監聽位址
    #[arg(long, default_value = "0.0.0.0:50051")]
    listen: String,

    /// 最大 worker 數
    #[arg(long, default_value = "256")]
    max_workers: usize,

    /// 作業超時（秒）
    #[arg(long, default_value = "3600")]
    job_timeout_secs: u64,

    /// 心跳超時（秒），超過此時間未收到心跳視為 worker 離線
    #[arg(long, default_value = "30")]
    heartbeat_timeout_secs: u64,

    /// 叢集 token（可選，用於簡單認證）
    #[arg(long)]
    cluster_token: Option<String>,

    /// 日誌格式 (json|plain)
    #[arg(long, default_value = "plain")]
    log_format: String,
}

// ---------------------------------------------------------------------------
// 內部狀態
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
struct JobState {
    spec: JobSpec,
    status: JobStatus,
    sub_circuits: Vec<SubCircuitState>,
    start_time: Instant,
    workers_used: Vec<String>,
    result_qasm: Option<String>,
    error: Option<String>,
}

#[derive(Debug, Clone)]
struct SubCircuitState {
    id: String,
    qasm: String,
    status: JobStatus,
    assigned_worker: Option<String>,
    result_qasm: Option<String>,
    cost: Option<f64>,
    error: Option<String>,
    verified: bool,
    proof_checked: bool,
}

#[derive(Debug, Clone)]
struct WorkerState {
    info: WorkerInfo,
    last_heartbeat: Instant,
    running_jobs: Vec<String>,
}

type SharedState = Arc<CoordinatorState>;

struct CoordinatorState {
    // 作業儲存
    jobs: DashMap<String, RwLock<JobState>>,
    // Worker 儲存
    workers: DashMap<String, RwLock<WorkerState>>,
    // 分散式 frontier（每個 job 一個 DHT）
    frontiers: DashMap<String, RwLock<LocalDHT>>,
    // 設定
    config: CoordinatorConfig,
}

#[derive(Clone)]
struct CoordinatorConfig {
    max_workers: usize,
    job_timeout: Duration,
    heartbeat_timeout: Duration,
    cluster_token: Option<String>,
}

// ---------------------------------------------------------------------------
// Coordinator gRPC Service 實作
// ---------------------------------------------------------------------------

#[tonic::async_trait]
impl cluster_coordinator_server::ClusterCoordinator for SharedState {
    async fn submit_job(
        &self,
        request: Request<JobSpec>,
    ) -> Result<Response<JobHandle>, Status> {
        let spec = request.into_inner();
        let job_id = uuid::Uuid::new_v4().to_string();
        let now = qomni_grpc::now_timestamp();

        // 驗證 QASM 是否可解析
        if let Err(e) = qomni_parser::Ir::parse(&spec.input_qasm, "coordinator") {
            return Err(Status::invalid_argument(format!("invalid QASM: {e}")));
        }

        // 決定分割策略
        let ir = qomni_parser::Ir::parse(&spec.input_qasm, "coordinator").unwrap();
        let (strategy, chunk_size) = qomni_partitioner::auto_select_strategy(&ir);
        let partition = qomni_partitioner::partition(&ir, strategy, Some(chunk_size));

        // 建立子電路狀態
        let sub_states: Vec<SubCircuitState> = partition.sub_circuits.iter().map(|sc| {
            SubCircuitState {
                id: sc.id.clone(),
                qasm: sc.qasm.clone(),
                status: JobStatus::Queued as i32,
                assigned_worker: None,
                result_qasm: None,
                cost: None,
                error: None,
                verified: false,
                proof_checked: false,
            }
        }).collect();

        let job_state = JobState {
            spec: spec.clone(),
            status: JobStatus::Queued as i32,
            sub_circuits: sub_states,
            start_time: Instant::now(),
            workers_used: Vec::new(),
            result_qasm: None,
            error: None,
        };

        self.jobs.insert(job_id.clone(), RwLock::new(job_state));
        self.frontiers.insert(job_id.clone(), RwLock::new(LocalDHT::new("coordinator")));

        tracing::info!(job_id = %job_id, sub_circuits = %partition.num_partitions,
                       strategy = ?strategy, "job submitted");

        Ok(Response::new(JobHandle {
            job_id,
            created_at: Some(now),
        }))
    }

    async fn get_job_status(
        &self,
        request: Request<JobHandle>,
    ) -> Result<Response<JobStatus>, Status> {
        let handle = request.into_inner();
        let job_id = handle.job_id;

        let entry = self.jobs.get(&job_id).ok_or_else(|| {
            Status::not_found(format!("job {job_id} not found"))
        })?;
        let state = entry.read().await;

        let sub_statuses = state.sub_circuits.iter().map(|sc| {
            SubCircuitStatus {
                subcircuit_id: sc.id.clone(),
                assigned_worker: sc.assigned_worker.clone().unwrap_or_default(),
                status: sc.status as i32,
                cost: sc.cost.unwrap_or(0.0),
                error: sc.error.clone().unwrap_or_default(),
                gates_in: 0,
                gates_out: 0,
                verified: sc.verified,
                proof_checked: sc.proof_checked,
            }
        }).collect();

        let progress = if state.sub_circuits.is_empty() {
            100.0
        } else {
            let completed = state.sub_circuits.iter().filter(|sc| {
                sc.status == JobStatus::Completed as i32
                    || sc.status == JobStatus::Failed as i32
            }).count();
            (completed as f64 / state.sub_circuits.len() as f64) * 100.0
        };

        Ok(Response::new(JobStatus {
            handle: Some(handle),
            status: state.status as i32,
            sub_circuits: sub_statuses,
            result_qasm: state.result_qasm.clone().unwrap_or_default(),
            result_proof: String::new(),
            error: state.error.clone().unwrap_or_default(),
            progress_pct: progress,
            started_at: None,
            completed_at: None,
            workers_used: state.workers_used.len() as u32,
            metrics: HashMap::new(),
        }))
    }

    async fn list_jobs(
        &self,
        _request: Request<Empty>,
    ) -> Result<Response<JobList>, Status> {
        let mut jobs = Vec::new();
        for entry in self.jobs.iter() {
            let state = entry.value().read().await;
            let sub_statuses = state.sub_circuits.iter().map(|sc| {
                SubCircuitStatus {
                    subcircuit_id: sc.id.clone(),
                    assigned_worker: sc.assigned_worker.clone().unwrap_or_default(),
                    status: sc.status as i32,
                    cost: sc.cost.unwrap_or(0.0),
                    error: sc.error.clone().unwrap_or_default(),
                    gates_in: 0,
                    gates_out: 0,
                    verified: sc.verified,
                    proof_checked: sc.proof_checked,
                }
            }).collect();

            jobs.push(JobStatus {
                handle: Some(JobHandle {
                    job_id: entry.key().clone(),
                    created_at: None,
                }),
                status: state.status as i32,
                sub_circuits: sub_statuses,
                ..Default::default()
            });
        }

        Ok(Response::new(JobList { jobs }))
    }

    async fn cancel_job(
        &self,
        request: Request<JobHandle>,
    ) -> Result<Response<Ack>, Status> {
        let handle = request.into_inner();
        let job_id = handle.job_id;

        let entry = self.jobs.get(&job_id).ok_or_else(|| {
            Status::not_found(format!("job {job_id} not found"))
        })?;
        let mut state = entry.write().await;
        state.status = JobStatus::Cancelled as i32;

        tracing::warn!(job_id = %job_id, "job cancelled by user");
        Ok(Response::new(Ack { ok: true, error: String::new() }))
    }

    async fn stream_job_logs(
        &self,
        _request: Request<JobHandle>,
    ) -> Result<Response<tonic::codec::Streaming<LogLine>>, Status> {
        Err(Status::unimplemented("streaming logs not yet implemented"))
    }
}

// ---------------------------------------------------------------------------
// ClusterInternal Service（worker 註冊、心跳、frontier 同步）
// ---------------------------------------------------------------------------

#[tonic::async_trait]
impl cluster_internal_server::ClusterInternal for SharedState {
    async fn register(
        &self,
        request: Request<WorkerInfo>,
    ) -> Result<Response<CoordinatorAssignment>, Status> {
        let info = request.into_inner();
        let worker_id = info.worker_id.clone();

        // 檢查最大 worker 數
        if self.workers.len() >= self.config.max_workers {
            return Ok(Response::new(CoordinatorAssignment {
                accepted: false,
                coordinator_id: String::new(),
                reason: "max workers reached".into(),
                heartbeat_interval_secs: 0,
            }));
        }

        let worker = WorkerState {
            info: info.clone(),
            last_heartbeat: Instant::now(),
            running_jobs: Vec::new(),
        };

        self.workers.insert(worker_id.clone(), RwLock::new(worker));
        tracing::info!(worker_id = %worker_id, addr = %info.host, "worker registered");

        Ok(Response::new(CoordinatorAssignment {
            accepted: true,
            coordinator_id: uuid::Uuid::new_v4().to_string(),
            reason: String::new(),
            heartbeat_interval_secs: 5,
        }))
    }

    async fn heartbeat(
        &self,
        request: Request<HeartbeatRequest>,
    ) -> Result<Response<HeartbeatResponse>, Status> {
        let hb = request.into_inner();
        let worker_id = hb.worker.as_ref().map(|w| w.worker_id.clone())
            .unwrap_or_default();

        if let Some(entry) = self.workers.get(&worker_id) {
            let mut worker = entry.write().await;
            worker.last_heartbeat = Instant::now();
            worker.running_jobs = hb.running_jobs.clone();
        }

        Ok(Response::new(HeartbeatResponse {
            accept: true,
            cancel_jobs: Vec::new(),
        }))
    }

    async fn sync_frontier(
        &self,
        request: Request<FrontierDelta>,
    ) -> Result<Response<Ack>, Status> {
        let delta = request.into_inner();
        let job_id = delta.job_id.clone();

        if let Some(entry) = self.frontiers.get(&job_id) {
            let mut dht = entry.write().await;
            let accepted = dht.merge_delta(&qomni_dht::FrontierDelta {
                job_id: delta.job_id,
                from_worker: delta.from_worker,
                updates: delta.updates.into_iter().map(|e| {
                    qomni_dht::FrontierEntry {
                        hash: e.hash,
                        cost: e.cost,
                        worker_id: e.worker_id,
                        subcircuit_id: e.subcircuit_id,
                        timestamp: Instant::now(),
                        epoch: e.epoch,
                    }
                }).collect(),
                epoch: delta.epoch,
            });

            // 檢查全域收斂
            if dht.is_converged(&job_id, 3) {
                if let Some(best) = dht.global_min(&job_id) {
                    tracing::info!(job_id = %job_id, cost = %best.cost,
                                   worker = %best.worker_id, "global convergence reached");
                }
            }

            return Ok(Response::new(Ack { ok: true, error: String::new() }));
        }

        Ok(Response::new(Ack { ok: false, error: "job not found".into() }))
    }

    async fn fetch_best(
        &self,
        request: Request<FetchRequest>,
    ) -> Result<Response<FetchResponse>, Status> {
        let req = request.into_inner();
        let job_id = req.job_id;

        if let Some(entry) = self.frontiers.get(&job_id) {
            let dht = entry.read().await;
            let best = dht.global_min(&job_id);
            match best {
                Some(be) => {
                    let hash = format!("{:016x}", be.hash);
                    Ok(Response::new(FetchResponse {
                        best: Some(qomni_grpc::proto::FrontierEntry {
                            hash: be.hash,
                            cost: be.cost,
                            worker_id: be.worker_id.clone(),
                            subcircuit_id: be.subcircuit_id.clone().unwrap_or_default(),
                            timestamp: None,
                            epoch: be.epoch,
                        }),
                        qasm: String::new(),
                    }))
                }
                None => Err(Status::not_found("no frontier entries for this job")),
            }
        } else {
            Err(Status::not_found("job not found"))
        }
    }
}

// ---------------------------------------------------------------------------
// 背景任務：worker 健康檢查與作業超時
// ---------------------------------------------------------------------------

async fn health_checker(state: SharedState, heartbeat_timeout: Duration) {
    let mut interval = time::interval(Duration::from_secs(10));
    loop {
        interval.tick().await;

        // 檢查 worker 心跳
        let mut dead_workers: Vec<String> = Vec::new();
        for entry in state.workers.iter() {
            let worker = entry.value().read().await;
            if worker.last_heartbeat.elapsed() > heartbeat_timeout {
                dead_workers.push(entry.key().clone());
            }
        }

        for worker_id in dead_workers {
            tracing::warn!(worker_id = %worker_id, "worker timed out");
            state.workers.remove(&worker_id);

            // 將該 worker 的 running jobs 重新排隊
            for job_entry in state.jobs.iter() {
                let mut job = job_entry.value().write().await;
                for sc in &mut job.sub_circuits {
                    if sc.assigned_worker.as_deref() == Some(&worker_id)
                        && sc.status == JobStatus::Running as i32
                    {
                        sc.status = JobStatus::Queued as i32;
                        sc.assigned_worker = None;
                        tracing::warn!(job_id = %job_entry.key(),
                                       subcircuit_id = %sc.id, "re-queued after worker loss");
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// 主函數
// ---------------------------------------------------------------------------

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args = Args::parse();

    // 初始化日誌
    if args.log_format == "json" {
        tracing_subscriber::fmt()
            .json()
            .with_env_filter(
                tracing_subscriber::EnvFilter::from_default_env()
                    .add_directive("qomni=info".parse().unwrap())
            )
            .init();
    } else {
        tracing_subscriber::fmt()
            .with_env_filter(
                tracing_subscriber::EnvFilter::from_default_env()
                    .add_directive("qomni=info".parse().unwrap())
            )
            .init();
    }

    let addr: SocketAddr = args.listen.parse().expect("invalid listen address");

    let config = CoordinatorConfig {
        max_workers: args.max_workers,
        job_timeout: Duration::from_secs(args.job_timeout_secs),
        heartbeat_timeout: Duration::from_secs(args.heartbeat_timeout_secs),
        cluster_token: args.cluster_token,
    };

    let state: SharedState = Arc::new(CoordinatorState {
        jobs: DashMap::new(),
        workers: DashMap::new(),
        frontiers: DashMap::new(),
        config: config.clone(),
    });

    // 啟動背景健康檢查
    let hb_state = state.clone();
    let hb_timeout = config.heartbeat_timeout;
    tokio::spawn(async move {
        health_checker(hb_state, hb_timeout).await;
    });

    tracing::info!(
        addr = %addr,
        max_workers = %config.max_workers,
        "qomni-coordinator v0.6.0 starting"
    );

    // 啟動 gRPC server
    Server::builder()
        .add_service(cluster_coordinator_server::ClusterCoordinatorServer::new(state.clone()))
        .add_service(cluster_internal_server::ClusterInternalServer::new(state))
        .serve(addr)
        .await?;

    Ok(())
}