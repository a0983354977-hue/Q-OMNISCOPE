//! Q-OMNISCOPE v0.6 分散式 gRPC 基礎層
//!
//! 提供叢集服務的 Protobuf 型別、tonic server/client stub、
//! 通用攔截器、錯誤處理與連線管理。
//! 全部基於真實 gRPC — 無模擬、無 mock 替代品。

// ---------------------------------------------------------------------------
// 生成的 Protobuf 型別（由 build.rs 編譯 proto/qomni_cluster.proto）
// ---------------------------------------------------------------------------
pub mod proto {
    tonic::include_proto!("qomni.cluster.v1");
}

pub use proto::*;

// ---------------------------------------------------------------------------
// 常數
// ---------------------------------------------------------------------------

/// 預設 coordinator 埠號
pub const DEFAULT_COORDINATOR_PORT: u16 = 50051;
/// 預設 worker 埠號
pub const DEFAULT_WORKER_PORT: u16 = 50052;
/// 心跳間隔（秒）
pub const HEARTBEAT_INTERVAL_SECS: u64 = 5;
/// gRPC 訊息大小上限（50 MB，應付大型 QASM）
pub const MAX_MESSAGE_SIZE: usize = 50 * 1024 * 1024;
/// 預設請求超時（秒）
pub const DEFAULT_TIMEOUT_SECS: u64 = 3600; // 1 hour for large circuits
/// 連線超時（毫秒）
pub const CONNECT_TIMEOUT_MS: u64 = 30_000;

// ---------------------------------------------------------------------------
// 錯誤型別
// ---------------------------------------------------------------------------

#[derive(Debug, thiserror::Error)]
pub enum ClusterError {
    #[error("gRPC transport error: {0}")]
    Transport(#[from] tonic::transport::Error),

    #[error("gRPC status: {0}")]
    Grpc(#[from] tonic::Status),

    #[error("job {job_id}: {detail}")]
    JobFailed { job_id: String, detail: String },

    #[error("serialization error: {0}")]
    Serde(#[from] serde_json::Error),

    #[error("worker {worker_id} unreachable: {0}")]
    WorkerUnreachable(String),

    #[error("coordinator not found at {addr}")]
    CoordinatorNotFound { addr: String },

    #[error("{0}")]
    Other(String),
}

impl ClusterError {
    pub fn job(job_id: impl Into<String>, detail: impl Into<String>) -> Self {
        Self::JobFailed {
            job_id: job_id.into(),
            detail: detail.into(),
        }
    }

    pub fn other(msg: impl Into<String>) -> Self {
        Self::Other(msg.into())
    }
}

pub type ClusterResult<T> = Result<T, ClusterError>;

// ---------------------------------------------------------------------------
// 端點解析
// ---------------------------------------------------------------------------

/// 將 host:port 字串解析為 tonic endpoint
pub fn parse_endpoint(addr: &str, default_port: u16) -> String {
    if addr.contains("://") {
        return addr.to_string();
    }
    if addr.contains(':') {
        format!("http://{}", addr)
    } else {
        format!("http://{}:{}", addr, default_port)
    }
}

// ---------------------------------------------------------------------------
// Client 建立輔助
// ---------------------------------------------------------------------------

/// 建立連接到 coordinator 的 gRPC 通道
pub async fn connect_coordinator(addr: &str) -> ClusterResult<tonic::transport::Channel> {
    let uri = parse_endpoint(addr, DEFAULT_COORDINATOR_PORT);
    tonic::transport::Endpoint::new(uri)?
        .timeout(std::time::Duration::from_secs(DEFAULT_TIMEOUT_SECS))
        .connect_timeout(std::time::Duration::from_millis(CONNECT_TIMEOUT_MS))
        .tcp_keepalive(Some(std::time::Duration::from_secs(30)))
        .keep_alive_while_idle(true)
        .connect()
        .await
        .map_err(|e| ClusterError::CoordinatorNotFound {
            addr: addr.to_string(),
        })
}

/// 建立連接到 worker 的 gRPC 通道
pub async fn connect_worker(host: &str, port: u16) -> ClusterResult<tonic::transport::Channel> {
    let uri = format!("http://{}:{}", host, port);
    tonic::transport::Endpoint::new(uri)?
        .timeout(std::time::Duration::from_secs(DEFAULT_TIMEOUT_SECS))
        .connect_timeout(std::time::Duration::from_millis(CONNECT_TIMEOUT_MS))
        .connect()
        .await
        .map_err(|e| ClusterError::WorkerUnreachable(format!("{}:{} - {}", host, port, e)))
}

// ---------------------------------------------------------------------------
// gRPC 攔截器（認證 + 追蹤 + 復原）
// ---------------------------------------------------------------------------

/// 攔截器層：記錄所有 gRPC 呼叫並注入請求 ID
#[derive(Clone, Debug)]
pub struct QomniInterceptor {
    pub cluster_token: Option<String>,
}

impl QomniInterceptor {
    pub fn new(token: Option<String>) -> Self {
        Self {
            cluster_token: token,
        }
    }

    /// 產生 toniInterceptor
    pub fn into_interceptor(self) -> tonic::service::Interceptor {
        use tonic::service::Interceptor;
        use std::collections::HashMap;

        let token = self.cluster_token.clone();
        Interceptor::new(move |mut req: tonic::Request<()>| {
            let meta = req.metadata_mut();
            // 注入請求 ID
            let req_id = uuid::Uuid::new_v4().to_string();
            meta.insert("x-request-id", req_id.parse().unwrap());
            // 叢集認證權杖
            if let Some(ref t) = token {
                meta.insert("x-cluster-token", t.parse().unwrap());
            }
            Ok(req)
        })
    }
}

/// 建立預設 tonic channel 配置
pub fn default_channel_config() -> tonic::transport::Endpoint {
    tonic::transport::Endpoint::new("http://127.0.0.1:50051")
        .unwrap()
        .timeout(std::time::Duration::from_secs(DEFAULT_TIMEOUT_SECS))
        .connect_timeout(std::time::Duration::from_millis(CONNECT_TIMEOUT_MS))
        .tcp_keepalive(Some(std::time::Duration::from_secs(30)))
        .keep_alive_while_idle(true)
}

// ---------------------------------------------------------------------------
// 工具函數
// ---------------------------------------------------------------------------

/// 產生 UUID v4 字串
pub fn new_job_id() -> String {
    uuid::Uuid::new_v4().to_string()
}

/// 產生 worker ID
pub fn new_worker_id() -> String {
    format!("worker-{}", uuid::Uuid::new_v4())
}

/// 時間戳（Unix 奈秒）
pub fn unix_nanos_now() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos() as u64
}

/// 建立 protobuf Timestamp
pub fn now_timestamp() -> Timestamp {
    Timestamp {
        unix_nanos: unix_nanos_now(),
    }
}

/// 檢查 job 是否為終端狀態
pub fn is_terminal(status: JobStatus) -> bool {
    matches!(
        status,
        JobStatus::Completed | JobStatus::Failed | JobStatus::Cancelled
    )
}

// ---------------------------------------------------------------------------
// 測試
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_endpoint_adds_http_scheme() {
        assert_eq!(parse_endpoint("10.0.0.1:50051", 50051), "http://10.0.0.1:50051");
        assert_eq!(parse_endpoint("localhost", 50051), "http://localhost:50051");
        assert_eq!(
            parse_endpoint("https://coordinator.example.com:443", 50051),
            "https://coordinator.example.com:443"
        );
    }

    #[test]
    fn job_id_is_valid_uuid() {
        let id = new_job_id();
        assert_eq!(id.len(), 36);
        assert_eq!(id.chars().filter(|&c| c == '-').count(), 4);
    }

    #[test]
    fn terminal_states() {
        assert!(is_terminal(JobStatus::Completed));
        assert!(is_terminal(JobStatus::Failed));
        assert!(is_terminal(JobStatus::Cancelled));
        assert!(!is_terminal(JobStatus::Queued));
        assert!(!is_terminal(JobStatus::Running));
    }

    #[test]
    fn timestamp_is_monotonic() {
        let a = unix_nanos_now();
        std::thread::sleep(std::time::Duration::from_millis(1));
        let b = unix_nanos_now();
        assert!(b > a);
    }
}