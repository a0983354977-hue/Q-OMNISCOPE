//! qomni-dht — 分散式雜湊表（DHT）用於全域 EgSat frontier 同步
//!
//! 在分散式 EqSat 叢集中，每個 worker 獨立飽和其子電路，並透過 gossip 協定
//! 交換最佳 frontier 解。DHT 負責去重、收斂判斷與全域最佳解追蹤。
//!
//! 特性：
//! - 純 Rust，零外部儲存相依
//! - CRDT 風格的衝突解決（last-writer-wins, cost-min-wins）
//! - Gossip 合併 O(n) 時間複雜度
//! - 收斂判定：所有 worker 的 frontier 在 threshold 內一致

use std::collections::HashMap;
use std::time::{Duration, Instant};

// ---------------------------------------------------------------------------
// 常數
// ---------------------------------------------------------------------------

/// 預設收斂門檻：frontier entries 的最大成本差異低於此值視為收斂
pub const DEFAULT_CONVERGENCE_THRESHOLD: f64 = 1e-6;
/// 預設 gossip 間隔（毫秒）
pub const DEFAULT_GOSSIP_INTERVAL_MS: u64 = 1000;
/// 超過此時間未更新的 entry 視為失效
pub const DEFAULT_ENTRY_TTL_SECS: u64 = 300; // 5 分鐘
/// 最大 gossip 批次大小
pub const MAX_GOSSIP_BATCH: usize = 1000;

// ---------------------------------------------------------------------------
// 型別
// ---------------------------------------------------------------------------

/// 單一 frontier entry：一個結構雜湊對應的最佳成本
#[derive(Debug, Clone, PartialEq)]
pub struct FrontierEntry {
    /// 結構雜湊（同 qomni-cost 的 structural_hash）
    pub hash: u64,
    /// 該節點所知的最佳成本
    pub cost: f64,
    /// 擁有此最佳解的 worker ID
    pub worker_id: String,
    /// 子電路 ID（可選）
    pub subcircuit_id: Option<String>,
    /// 此 entry 的時間戳
    pub timestamp: Instant,
    /// 單調遞增的 epoch 編號，用於衝突解決
    pub epoch: u64,
}

/// Frontier delta：一次 gossip 同步的內容
#[derive(Debug, Clone)]
pub struct FrontierDelta {
    pub job_id: String,
    pub from_worker: String,
    pub updates: Vec<FrontierEntry>,
    pub epoch: u64,
}

/// 本機 DHT 節點
#[derive(Debug)]
pub struct LocalDHT {
    /// worker ID
    worker_id: String,
    /// job_id -> (hash -> FrontierEntry)
    frontiers: HashMap<String, HashMap<u64, FrontierEntry>>,
    /// epoch 計數器
    epoch: u64,
    /// 收斂門檻
    convergence_threshold: f64,
}

impl LocalDHT {
    /// 建立新的本機 DHT 節點
    pub fn new(worker_id: impl Into<String>) -> Self {
        Self {
            worker_id: worker_id.into(),
            frontiers: HashMap::new(),
            epoch: 0,
            convergence_threshold: DEFAULT_CONVERGENCE_THRESHOLD,
        }
    }

    /// 建立指定收斂門檻的 DHT 節點
    pub fn with_threshold(worker_id: impl Into<String>, threshold: f64) -> Self {
        Self {
            worker_id: worker_id.into(),
            frontiers: HashMap::new(),
            epoch: 0,
            convergence_threshold: threshold,
        }
    }

    // -----------------------------------------------------------------------
    // 核心操作
    // -----------------------------------------------------------------------

    /// 更新或插入一個 frontier entry
    /// 回傳 true 表示這是新的最佳解（取代了舊的）
    pub fn update(&mut self, job_id: &str, entry: FrontierEntry) -> bool {
        let job_frontier = self.frontiers.entry(job_id.to_string()).or_default();
        let is_better = match job_frontier.get(&entry.hash) {
            Some(existing) => {
                // cost-min-wins：成本更低的取代舊的
                // 成本相同時，epoch 更高的勝出
                entry.cost < existing.cost - self.convergence_threshold
                    || (entry.cost - existing.cost).abs() <= self.convergence_threshold
                        && entry.epoch > existing.epoch
            }
            None => true,
        };

        if is_better {
            job_frontier.insert(entry.hash, entry);
            self.epoch += 1;
            true
        } else {
            false
        }
    }

    /// 批量合併來自其他 worker 的 delta
    /// 回傳被接受的更新數量
    pub fn merge_delta(&mut self, delta: &FrontierDelta) -> usize {
        let mut accepted = 0;
        for entry in &delta.updates {
            if self.update(&delta.job_id, entry.clone()) {
                accepted += 1;
            }
        }
        accepted
    }

    /// 為某個 job 產生要發送的 delta（自上次同步後的新 entries）
    pub fn produce_delta(&self, job_id: &str, since_epoch: u64) -> FrontierDelta {
        let updates = self
            .frontiers
            .get(job_id)
            .map(|f| {
                f.values()
                    .filter(|e| e.epoch > since_epoch)
                    .take(MAX_GOSSIP_BATCH)
                    .cloned()
                    .collect()
            })
            .unwrap_or_default();

        FrontierDelta {
            job_id: job_id.to_string(),
            from_worker: self.worker_id.clone(),
            updates,
            epoch: self.epoch,
        }
    }

    /// 取得某個 job 的全域最佳 frontier（最低成本的 entry 集合）
    pub fn global_best(&self, job_id: &str) -> Vec<&FrontierEntry> {
        self.frontiers
            .get(job_id)
            .map(|f| {
                let mut entries: Vec<&FrontierEntry> = f.values().collect();
                entries.sort_by(|a, b| a.cost.partial_cmp(&b.cost).unwrap_or(std::cmp::Ordering::Equal));
                entries
            })
            .unwrap_or_default()
    }

    /// 取得單一 hash 的最佳 entry
    pub fn best_for_hash(&self, job_id: &str, hash: u64) -> Option<&FrontierEntry> {
        self.frontiers.get(job_id).and_then(|f| f.get(&hash))
    }

    /// 檢查某個 job 是否已收斂
    /// 收斂條件：
    ///   1. 至少有 min_entries 個 entries
    ///   2. 所有 entries 的 cost 在 threshold 範圍內（即已達全域最優）
    pub fn is_converged(&self, job_id: &str, min_entries: usize) -> bool {
        let job_frontier = match self.frontiers.get(job_id) {
            Some(f) if f.len() >= min_entries => f,
            _ => return false,
        };

        if job_frontier.is_empty() {
            return false;
        }

        let min_cost = job_frontier
            .values()
            .map(|e| e.cost)
            .min_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal))
            .unwrap_or(f64::MAX);

        let max_cost = job_frontier
            .values()
            .map(|e| e.cost)
            .max_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal))
            .unwrap_or(f64::MIN);

        (max_cost - min_cost).abs() <= self.convergence_threshold
    }

    /// 取得全域最低成本的 entry（全域最佳解）
    pub fn global_min(&self, job_id: &str) -> Option<&FrontierEntry> {
        self.global_best(job_id).into_iter().next()
    }

    /// 清理過期的 entries（超過 TTL 的）
    pub fn expire(&mut self, job_id: &str) -> usize {
        let now = Instant::now();
        let ttl = Duration::from_secs(DEFAULT_ENTRY_TTL_SECS);
        let mut expired = 0;

        if let Some(frontier) = self.frontiers.get_mut(job_id) {
            frontier.retain(|_, e| {
                if now.duration_since(e.timestamp) > ttl {
                    expired += 1;
                    false
                } else {
                    true
                }
            });
        }
        expired
    }

    /// 移除已完成 job 的資料
    pub fn remove_job(&mut self, job_id: &str) {
        self.frontiers.remove(job_id);
    }

    /// 取得一個 job 的 entry 數量
    pub fn entry_count(&self, job_id: &str) -> usize {
        self.frontiers.get(job_id).map(|f| f.len()).unwrap_or(0)
    }

    /// 取得所有活躍的 job ID
    pub fn active_jobs(&self) -> Vec<String> {
        self.frontiers.keys().cloned().collect()
    }

    /// 取得目前 epoch
    pub fn current_epoch(&self) -> u64 {
        self.epoch
    }

    /// 設定收斂門檻
    pub fn set_threshold(&mut self, threshold: f64) {
        self.convergence_threshold = threshold;
    }
}

// ---------------------------------------------------------------------------
// 建立 FrontierEntry 的輔助函數
// ---------------------------------------------------------------------------

/// 建立一個新的 frontier entry
pub fn new_entry(
    hash: u64,
    cost: f64,
    worker_id: impl Into<String>,
    subcircuit_id: Option<String>,
    epoch: u64,
) -> FrontierEntry {
    FrontierEntry {
        hash,
        cost,
        worker_id: worker_id.into(),
        subcircuit_id,
        timestamp: Instant::now(),
        epoch,
    }
}

// ---------------------------------------------------------------------------
// 序列化（用於 gRPC 傳輸）
// ---------------------------------------------------------------------------

impl FrontierEntry {
    pub fn to_json(&self) -> String {
        serde_json::json!({
            "hash": self.hash,
            "cost": self.cost,
            "worker_id": self.worker_id,
            "subcircuit_id": self.subcircuit_id,
            "epoch": self.epoch,
        })
        .to_string()
    }
}

impl FrontierDelta {
    pub fn to_json(&self) -> String {
        serde_json::json!({
            "job_id": self.job_id,
            "from_worker": self.from_worker,
            "updates": self.updates.iter().map(|e| {
                serde_json::json!({
                    "hash": e.hash,
                    "cost": e.cost,
                    "worker_id": e.worker_id,
                    "subcircuit_id": e.subcircuit_id,
                    "epoch": e.epoch,
                })
            }).collect::<Vec<_>>(),
            "epoch": self.epoch,
        })
        .to_string()
    }
}

// ---------------------------------------------------------------------------
// 測試
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn make_entry(hash: u64, cost: f64, worker: &str, epoch: u64) -> FrontierEntry {
        new_entry(hash, cost, worker, None, epoch)
    }

    #[test]
    fn new_dht_is_empty() {
        let dht = LocalDHT::new("worker-1");
        assert!(dht.global_best("job-1").is_empty());
        assert_eq!(dht.entry_count("job-1"), 0);
    }

    #[test]
    fn insert_and_retrieve() {
        let mut dht = LocalDHT::new("worker-1");
        dht.update("job-1", make_entry(0xABCD, 10.0, "worker-1", 1));
        assert_eq!(dht.entry_count("job-1"), 1);
        assert_eq!(dht.global_min("job-1").unwrap().cost, 10.0);
    }

    #[test]
    fn cost_min_wins() {
        let mut dht = LocalDHT::new("worker-1");
        dht.update("job-1", make_entry(0xABCD, 10.0, "worker-1", 1));
        // Same hash but higher cost: should be rejected
        assert!(!dht.update("job-1", make_entry(0xABCD, 15.0, "worker-2", 2)));
        // Same hash but lower cost: should be accepted
        assert!(dht.update("job-1", make_entry(0xABCD, 8.0, "worker-3", 3)));
        assert_eq!(dht.global_min("job-1").unwrap().cost, 8.0);
    }

    #[test]
    fn multiple_hashes() {
        let mut dht = LocalDHT::new("worker-1");
        dht.update("job-1", make_entry(1, 100.0, "w1", 1));
        dht.update("job-1", make_entry(2, 50.0, "w2", 1));
        dht.update("job-1", make_entry(3, 200.0, "w3", 1));
        assert_eq!(dht.entry_count("job-1"), 3);
        assert_eq!(dht.global_min("job-1").unwrap().hash, 2);
    }

    #[test]
    fn merge_delta() {
        let mut dht = LocalDHT::new("coordinator");
        let delta = FrontierDelta {
            job_id: "job-1".to_string(),
            from_worker: "worker-1".to_string(),
            updates: vec![
                make_entry(1, 10.0, "worker-1", 1),
                make_entry(2, 20.0, "worker-1", 1),
            ],
            epoch: 1,
        };
        assert_eq!(dht.merge_delta(&delta), 2);
        assert_eq!(dht.entry_count("job-1"), 2);
    }

    #[test]
    fn convergence_detection() {
        let mut dht = LocalDHT::new("coordinator");
        dht.update("job-1", make_entry(1, 10.0, "w1", 1));
        dht.update("job-1", make_entry(2, 10.0, "w2", 1));
        dht.update("job-1", make_entry(3, 10.0000001, "w3", 1));
        assert!(dht.is_converged("job-1", 3));
    }

    #[test]
    fn not_converged_when_far_apart() {
        let mut dht = LocalDHT::new("coordinator");
        dht.update("job-1", make_entry(1, 10.0, "w1", 1));
        dht.update("job-1", make_entry(2, 100.0, "w2", 1));
        assert!(!dht.is_converged("job-1", 2));
    }

    #[test]
    fn expire_old_entries() {
        let mut dht = LocalDHT::new("worker-1");
        dht.update("job-1", make_entry(1, 10.0, "w1", 1));
        // 強制 entry 過期很困難（Instant::now），但至少函數不 panic
        assert_eq!(dht.expire("job-1"), 0);
    }

    #[test]
    fn remove_job_cleans_up() {
        let mut dht = LocalDHT::new("worker-1");
        dht.update("job-1", make_entry(1, 10.0, "w1", 1));
        dht.update("job-2", make_entry(2, 20.0, "w1", 1));
        assert_eq!(dht.entry_count("job-1"), 1);
        dht.remove_job("job-1");
        assert_eq!(dht.entry_count("job-1"), 0);
        assert_eq!(dht.entry_count("job-2"), 1);
    }
}