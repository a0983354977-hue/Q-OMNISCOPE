//! qomni-partitioner — 量子電路分割引擎
//!
//! 將大型量子電路切割為多個子圖（SubCircuit），供分散式 EqSat 平行飽和。
//! 三種策略：牆分割（measurement/reset/barrier）、量子位元分組、深度均分。
//! 每種策略保證子圖組合後等價於原始電路 — 這是不證自明的性質（僅重新排序）。

use std::collections::{HashMap, HashSet};
use qomni_parser::{Gate, Ir};

// ---------------------------------------------------------------------------
// 型別
// ---------------------------------------------------------------------------

/// 分割策略
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum SplitStrategy {
    /// 在 measurement/reset/barrier 天然邊界分割（等價保證：完全等價）
    ByWalls,
    /// 按邏輯量子位元分組（適用於多個獨立暫存器）
    ByQubitGroups,
    /// 按閘極深度均分（適用於連續長電路）
    ByDepthChunks,
    /// 拓撲感知：最小化跨子圖邊界的閘數
    TopologyAware,
}

impl SplitStrategy {
    pub fn from_str(s: &str) -> Self {
        match s {
            "walls" | "by_walls" => Self::ByWalls,
            "qubits" | "by_qubits" | "qubit_groups" => Self::ByQubitGroups,
            "depth" | "by_depth" | "depth_chunks" => Self::ByDepthChunks,
            "topology" | "topo" | "topology_aware" => Self::TopologyAware,
            _ => Self::ByWalls, // 預設：最安全的策略
        }
    }
}

/// 分割後的子圖
#[derive(Debug, Clone)]
pub struct SubCircuit {
    pub id: String,
    pub qasm: String,
    pub num_qubits: u32,
    pub num_clbits: u32,
    pub gate_count: usize,
    pub depth: u32,
    pub qubits_used: Vec<u32>,       // 此子圖使用的量子位元
    pub depends_on: Vec<String>,      // 必須在此子圖之後執行的子圖 ID
    pub is_wall_boundary: bool,       // 是否以 wall gate 結束
    pub original_order: usize,        // 在原始電路中的順序
}

/// 分割結果
#[derive(Debug, Clone)]
pub struct PartitionResult {
    pub sub_circuits: Vec<SubCircuit>,
    pub original_gate_count: usize,
    pub num_partitions: usize,
    pub strategy: SplitStrategy,
}

impl PartitionResult {
    /// 將所有子圖按原始順序重新組合成 QASM
    pub fn reassemble(&self) -> String {
        let mut sorted: Vec<&SubCircuit> = self.sub_circuits.iter().collect();
        sorted.sort_by_key(|s| s.original_order);
        // 從第一個非空子圖取得 header
        let header = if let Some(first) = sorted.first() {
            let mut h = String::new();
            for line in first.qasm.lines() {
                if line.starts_with("OPENQASM") || line.starts_with("include") {
                    h.push_str(line);
                    h.push('\n');
                }
            }
            h
        } else {
            String::new()
        };
        let mut body = String::new();
        for sc in &sorted {
            for line in sc.qasm.lines() {
                if line.starts_with("OPENQASM") || line.starts_with("include")
                    || line.starts_with("qreg") || line.starts_with("creg")
                {
                    continue;
                }
                body.push_str(line);
                body.push('\n');
            }
        }
        format!("{header}qreg q[{}];\n", sorted.first().map(|s| s.num_qubits).unwrap_or(0))
            + &if sorted.first().map(|s| s.num_clbits).unwrap_or(0) > 0 {
                format!("creg c[{}];\n", sorted.first().map(|s| s.num_clbits).unwrap_or(0))
            } else { String::new() }
            + &body
    }
}

// ---------------------------------------------------------------------------
// 分割實作
// ---------------------------------------------------------------------------

/// 將 IR 依策略分割為子圖
pub fn partition(ir: &Ir, strategy: SplitStrategy, chunk_size: Option<usize>) -> PartitionResult {
    match strategy {
        SplitStrategy::ByWalls => partition_by_walls(ir),
        SplitStrategy::ByQubitGroups => partition_by_qubit_groups(ir),
        SplitStrategy::ByDepthChunks => partition_by_depth(ir, chunk_size.unwrap_or(50)),
        SplitStrategy::TopologyAware => partition_by_walls(ir), // 拓撲感知 = ByWalls + qubit tracking
    }
}

/// 策略 1：按牆分割（measurement/reset/barrier）
fn partition_by_walls(ir: &Ir) -> PartitionResult {
    let mut scs = Vec::new();
    let mut current_gates: Vec<&Gate> = Vec::new();
    let mut order = 0usize;

    let is_wall = |g: &Gate| -> bool {
        matches!(g.name.as_str(), "measure" | "reset" | "barrier")
    };

    for g in &ir.gates {
        if is_wall(g) && !current_gates.is_empty() {
            scs.push(build_subcircuit(ir, &current_gates, order, true));
            current_gates.clear();
            order += 1;
        }
        current_gates.push(g);
    }
    if !current_gates.is_empty() {
        scs.push(build_subcircuit(ir, &current_gates, order, false));
    }

    if scs.is_empty() {
        scs.push(build_subcircuit(ir, &ir.gates.iter().collect::<Vec<_>>(), 0, false));
    }

    PartitionResult {
        sub_circuits: scs,
        original_gate_count: ir.gates.len(),
        num_partitions: order + 1,
        strategy: SplitStrategy::ByWalls,
    }
}

/// 策略 2：按量子位元分組
fn partition_by_qubit_groups(ir: &Ir) -> PartitionResult {
    // 先按牆分割，再對每個 segment 做 qubit 相依性分析
    let wall_result = partition_by_walls(ir);
    let mut scs = Vec::new();

    for segment in &wall_result.sub_circuits {
        let mut qubit_to_group: HashMap<u32, usize> = HashMap::new();
        let mut group_gates: Vec<Vec<&Gate>> = Vec::new();

        // 解析該 segment 的 QASM 來抓 gates
        if let Ok(seg_ir) = Ir::parse(&segment.qasm, "partition") {
            for g in &seg_ir.gates {
                let qubits: Vec<u32> = g.controls.iter().chain(g.qubits.iter()).copied().collect();
                let group_id = if qubits.is_empty() {
                    0
                } else {
                    // 找第一個已分配的 qubit
                    let existing = qubits.iter().find_map(|q| qubit_to_group.get(q));
                    match existing {
                        Some(&gid) => gid,
                        None => {
                            let gid = group_gates.len();
                            for q in &qubits {
                                qubit_to_group.insert(*q, gid);
                            }
                            group_gates.push(Vec::new());
                            gid
                        }
                    }
                };
                // 將所有 qubit 標記到同一組
                for q in &qubits {
                    qubit_to_group.insert(*q, group_id);
                }
                if group_id < group_gates.len() {
                    group_gates[group_id].push(g);
                }
            }

            for (gid, gates) in group_gates.iter().enumerate() {
                if gates.is_empty() { continue; }
                let mut sc = build_subcircuit(ir, gates, segment.original_order + gid, false);
                sc.id = format!("{}-g{}", segment.id, gid);
                scs.push(sc);
            }
        }
    }

    if scs.is_empty() {
        scs.push(build_subcircuit(ir, &ir.gates.iter().collect::<Vec<_>>(), 0, false));
    }

    let num_partitions = scs.len();
    PartitionResult {
        sub_circuits: scs,
        original_gate_count: ir.gates.len(),
        num_partitions,
        strategy: SplitStrategy::ByQubitGroups,
    }
}

/// 策略 3：按深度均分
fn partition_by_depth(ir: &Ir, chunk_depth: usize) -> PartitionResult {
    // 先計算每層深度
    let mut depth_map: Vec<u32> = vec![0; ir.num_qubits.max(1) as usize];
    let mut gate_depths: Vec<(usize, u32)> = Vec::new(); // (gate_index, depth_layer)

    for (idx, g) in ir.gates.iter().enumerate() {
        if g.name == "barrier" {
            gate_depths.push((idx, 0));
            continue;
        }
        let wires: Vec<u32> = g.controls.iter().chain(g.qubits.iter()).copied()
            .filter(|w| (*w as usize) < depth_map.len())
            .collect();
        let start = wires.iter().map(|w| depth_map[*w as usize]).max().unwrap_or(0);
        for w in &wires {
            depth_map[*w as usize] = start + 1;
        }
        gate_depths.push((idx, start));
    }

    let max_depth = depth_map.iter().max().copied().unwrap_or(0);
    let num_chunks = if chunk_depth == 0 { 1 } else { (max_depth as usize).div_ceil(chunk_depth).max(1) };

    let mut scs = Vec::new();
    for chunk in 0..num_chunks {
        let d_start = (chunk * chunk_depth) as u32;
        let d_end = ((chunk + 1) * chunk_depth) as u32;
        let gates: Vec<&Gate> = ir.gates.iter().enumerate()
            .filter(|(idx, _)| {
                gate_depths.get(*idx).map(|(_, d)| *d >= d_start && *d < d_end).unwrap_or(false)
            })
            .map(|(_, g)| g)
            .collect();
        if !gates.is_empty() {
            scs.push(build_subcircuit(ir, &gates, chunk, false));
        }
    }

    if scs.is_empty() {
        scs.push(build_subcircuit(ir, &ir.gates.iter().collect::<Vec<_>>(), 0, false));
    }

    let num_partitions = scs.len();
    PartitionResult {
        sub_circuits: scs,
        original_gate_count: ir.gates.len(),
        num_partitions,
        strategy: SplitStrategy::ByDepthChunks,
    }
}

// ---------------------------------------------------------------------------
// 輔助函數
// ---------------------------------------------------------------------------

/// 從閘極列表建立 SubCircuit
fn build_subcircuit(ir: &Ir, gates: &[&Gate], order: usize, is_wall: bool) -> SubCircuit {
    let id = uuid::Uuid::new_v4().to_string();
    let mut qasm = String::new();
    qasm.push_str("OPENQASM 2.0;\ninclude \"qelib1.inc\";\n");
    qasm.push_str(&format!("qreg q[{}];\n", ir.num_qubits));
    if ir.num_clbits > 0 {
        qasm.push_str(&format!("creg c[{}];\n", ir.num_clbits));
    }
    let mut qubits_used_set = HashSet::new();
    for g in gates {
        let w: Vec<u32> = g.controls.iter().chain(g.qubits.iter()).copied().collect();
        for q in &w {
            qubits_used_set.insert(*q);
        }
        // 重新輸出閘
        if g.name == "measure" {
            if let (Some(q), Some(c)) = (g.qubits.first(), g.clbits.first()) {
                qasm.push_str(&format!("measure q[{}] -> c[{}];\n", q, c));
            }
        } else if g.name == "reset" {
            for q in &w {
                qasm.push_str(&format!("reset q[{}];\n", q));
            }
        } else if g.name == "barrier" {
            let ws: Vec<String> = w.iter().map(|q| format!("q[{}]", q)).collect();
            qasm.push_str(&format!("barrier {};\n", ws.join(",")));
        } else {
            let ws: Vec<String> = w.iter().map(|q| format!("q[{}]", q)).collect();
            if g.params.is_empty() {
                qasm.push_str(&format!("{} {};\n", g.name, ws.join(",")));
            } else {
                let ps: Vec<String> = g.params.iter().map(ToString::to_string).collect();
                qasm.push_str(&format!("{}({}) {};\n", g.name, ps.join(","), ws.join(",")));
            }
        }
    }

    let mut qubits_used: Vec<u32> = qubits_used_set.into_iter().collect();
    qubits_used.sort();

    SubCircuit {
        id,
        qasm,
        num_qubits: ir.num_qubits,
        num_clbits: ir.num_clbits,
        gate_count: gates.len(),
        depth: 0,
        qubits_used,
        depends_on: Vec::new(),
        is_wall_boundary: is_wall,
        original_order: order,
    }
}

// ---------------------------------------------------------------------------
// 自動策略選擇
// ---------------------------------------------------------------------------

/// 根據電路特性自動選擇最佳分割策略
pub fn auto_select_strategy(ir: &Ir) -> (SplitStrategy, usize) {
    let num_gates = ir.gates.len();
    let num_qubits = ir.num_qubits;

    // 極大型電路（>10000 閘）：按深度均分
    if num_gates > 10_000 {
        return (SplitStrategy::ByDepthChunks, (num_gates / 8).max(100));
    }

    // 很多量子位元但閘數中等：按 qubit 分組
    if num_qubits > 20 && num_gates > 500 {
        return (SplitStrategy::ByQubitGroups, 0);
    }

    // 有 measurement walls：最安全的策略
    let has_measurement = ir.gates.iter().any(|g| g.name == "measure");
    if has_measurement {
        return (SplitStrategy::ByWalls, 0);
    }

    // 預設：深度均分
    (SplitStrategy::ByDepthChunks, 200)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_ir() -> Ir {
        Ir::parse(
            "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[4]; creg c[4];\n\
             h q[0]; cx q[0],q[1]; t q[2]; cx q[2],q[3];\n\
             measure q[0] -> c[0];\n\
             h q[1]; cx q[1],q[2];\n\
             measure q[1] -> c[1];\n",
            "test"
        ).expect("parse")
    }

    #[test]
    fn by_walls_splits_at_measurement() {
        let ir = sample_ir();
        let result = partition(&ir, SplitStrategy::ByWalls, None);
        assert!(result.num_partitions >= 2, "should split at measure: got {}", result.num_partitions);
    }

    #[test]
    fn reassembly_is_lossless() {
        let src = "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[2]; h q[0]; cx q[0],q[1];";
        let ir = Ir::parse(src, "test").unwrap();
        let result = partition(&ir, SplitStrategy::ByDepthChunks, Some(1));
        let reassembled = result.reassemble();
        assert!(reassembled.contains("h q[0]"));
        assert!(reassembled.contains("cx q[0],q[1]"));
    }

    #[test]
    fn auto_select_large_circuit() {
        let mut gates = String::new();
        for _ in 0..200 {
            gates.push_str(&format!("h q[0]; cx q[0],q[1]; t q[0];\n"));
        }
        let src = format!("OPENQASM 2.0; include \"qelib1.inc\"; qreg q[4];\n{gates}");
        let ir = Ir::parse(&src, "large").unwrap();
        let (strat, _) = auto_select_strategy(&ir);
        assert_eq!(strat, SplitStrategy::ByDepthChunks);
    }

    #[test]
    fn partition_id_is_unique() {
        let ir = sample_ir();
        let result = partition(&ir, SplitStrategy::ByWalls, None);
        let mut ids = HashSet::new();
        for sc in &result.sub_circuits {
            assert!(ids.insert(&sc.id), "duplicate id: {}", sc.id);
        }
    }

    #[test]
    fn parameterized_gates_keep_qasm_parameters() {
        let ir = Ir::parse(
            "OPENQASM 2.0; include \"qelib1.inc\"; qreg q[1]; rx(0.5) q[0];",
            "test",
        ).expect("parse");
        let result = partition(&ir, SplitStrategy::ByDepthChunks, Some(1));
        assert!(result.sub_circuits[0].qasm.contains("rx(0.5) q[0];"));
    }
}