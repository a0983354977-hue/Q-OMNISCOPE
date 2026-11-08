import { useEffect, useMemo, useState } from "react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import CandidateArena, { type Candidate } from "./components/CandidateArena";
import QECInspector from "./components/QECInspector";

interface PipelineCandidate {
  label: string;
  gates: number;
  t_count: number;
  depth: number;
  cost: number;
  routing: number;
}

interface PipelineReport {
  status: string;
  input: string;
  objective: string;
  stages: Array<{ stage: string; status: string; detail?: string; error?: string }>;
  candidates?: PipelineCandidate[];
  selected?: string;
  metrics?: {
    gates_before: number;
    gates_after: number;
    gate_reduction_pct: number;
    t_count_before: number;
    t_count_after: number;
    depth_before: number;
    depth_after: number;
  };
  verification?: {
    status: string;
    equivalence?: string;
    detail?: string;
    selected_candidate?: string;
  };
}

interface LatestRun {
  run_at: string;
  input: string;
  objective: string;
  console_output: string;
  report: PipelineReport;
}

function Panel({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section style={{
      background: "#111827",
      border: "1px solid #1e293b",
      borderRadius: 10,
      display: "flex",
      flexDirection: "column",
      overflow: "hidden",
      minHeight: 0,
    }}>
      <h2 style={{
        background: "#1e293b",
        margin: 0,
        padding: "8px 12px",
        fontSize: 12,
        fontWeight: 700,
        color: "#94a3b8",
        letterSpacing: "0.05em",
        textTransform: "uppercase",
        borderBottom: "1px solid #334155",
        flexShrink: 0,
      }}>
        {title}
      </h2>
      <div style={{ flex: 1, overflow: "auto", padding: 10 }}>
        {children}
      </div>
    </section>
  );
}

function EmptyState({ children }: { children: React.ReactNode }) {
  return (
    <div style={{ color: "#94a3b8", fontSize: 13, lineHeight: 1.7, padding: 8 }}>
      {children}
    </div>
  );
}

const STATUS_LABELS: Record<string, string> = {
  ok: "成功",
  verified: "已驗證",
  verification_failed: "驗證失敗",
  load_failed: "載入失敗",
  no_candidates: "沒有候選電路",
  skipped: "已略過",
  error: "錯誤",
  not_equivalent: "電路不等價",
  "not run": "尚未執行",
};

export default function App() {
  const [latestRun, setLatestRun] = useState<LatestRun | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selected, setSelected] = useState("");
  const runningInTauri = useMemo(() => isTauri(), []);

  useEffect(() => {
    if (!runningInTauri) return;

    let active = true;
    const refresh = async () => {
      try {
        const run = await invoke<LatestRun | null>("get_latest_run");
        if (active) {
          setLatestRun(run);
          setLoadError(null);
        }
      } catch (error) {
        if (active) setLoadError(String(error));
      }
    };

    void refresh();
    const timer = window.setInterval(() => void refresh(), 1500);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [runningInTauri]);

  const report = latestRun?.report;
  const verificationStatus = report?.verification?.status ?? "no run";
  const selectedCandidate = report?.verification?.selected_candidate ?? report?.selected;
  const candidates: Candidate[] = (report?.candidates ?? []).map(candidate => ({
    label: candidate.label,
    gates: candidate.gates,
    tCount: candidate.t_count,
    depth: candidate.depth,
    cost: candidate.cost,
    routing: candidate.routing,
    verificationStatus: verificationStatus === "verified" && candidate.label === selectedCandidate
      ? "verified"
      : verificationStatus === "not_equivalent" && candidate.label === selectedCandidate
        ? "failed"
        : "not_checked",
  }));

  useEffect(() => {
    if (report?.selected) setSelected(report.selected);
  }, [report?.selected, latestRun?.run_at]);

  const metrics = report?.metrics;

  return (
    <main style={{
      background: "#0a0f1e",
      height: "100vh",
      display: "flex",
      flexDirection: "column",
      fontFamily: "system-ui, -apple-system, sans-serif",
      color: "#e2e8f0",
      overflow: "hidden",
    }}>
      <header style={{
        background: "#0f172a",
        borderBottom: "1px solid #1e293b",
        padding: "10px 16px",
        display: "flex",
        alignItems: "center",
        gap: 12,
        flexShrink: 0,
      }}>
        <strong style={{ fontSize: 15, letterSpacing: "0.05em", color: "#38bdf8" }}>
          Q-OMNISCOPE
        </strong>
        <span style={{ color: "#64748b", fontSize: 12 }}>Studio v0.9</span>
        <span style={{ color: "#334155" }}>|</span>
        <span style={{ color: latestRun ? "#22c55e" : "#f59e0b", fontSize: 12 }}>
          {latestRun ? "已連接終端機結果" : "等待終端機執行"}
        </span>
        {latestRun && (
          <span title={latestRun.input} style={{
            color: "#94a3b8",
            fontSize: 11,
            marginLeft: "auto",
            maxWidth: "48%",
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}>
            {latestRun.input}
          </span>
        )}
      </header>

      <div style={{
        flex: 1,
        minHeight: 0,
        display: "grid",
        gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr)",
        gridTemplateRows: "minmax(150px, 1fr) minmax(150px, 1fr) minmax(130px, 0.8fr)",
        gap: 8,
        padding: 8,
      }}>
        <Panel title="電路摘要">
          {!runningInTauri ? (
            <EmptyState>請開啟桌面程式以讀取最近一次終端機執行結果。</EmptyState>
          ) : loadError ? (
            <EmptyState>讀取終端機結果失敗：{loadError}</EmptyState>
          ) : !report ? (
            <EmptyState>
              尚無終端機結果。請在 PowerShell 執行 <code>.\Q-OMNISCOPE.ps1</code> 並選擇「最佳化 OpenQASM 電路並驗證」。
              完成後本畫面會自動更新。
            </EmptyState>
          ) : (
            <div style={{ display: "grid", gap: 8, fontSize: 12 }}>
              <div><span style={{ color: "#64748b" }}>輸入電路：</span>{report.input}</div>
              <div><span style={{ color: "#64748b" }}>最佳化目標：</span>{report.objective}</div>
              <div><span style={{ color: "#64748b" }}>流程狀態：</span>{STATUS_LABELS[report.status] ?? report.status}</div>
              {metrics && (
                <>
                  <div>閘數：{metrics.gates_before} → {metrics.gates_after}（{metrics.gate_reduction_pct.toFixed(2)}%）</div>
                  <div>T 閘數：{metrics.t_count_before} → {metrics.t_count_after}</div>
                  <div>電路深度：{metrics.depth_before} → {metrics.depth_after}</div>
                </>
              )}
              <div style={{ color: "#64748b" }}>執行時間：{latestRun?.run_at}</div>
            </div>
          )}
        </Panel>

        <Panel title="最佳化候選電路">
          {!report ? (
            <EmptyState>最近一次 QASM 最佳化的候選電路與指標會顯示在這裡。</EmptyState>
          ) : candidates.length === 0 ? (
            <EmptyState>本次執行沒有產生候選電路。</EmptyState>
          ) : (
            <CandidateArena candidates={candidates} onSelect={setSelected} selected={selected} />
          )}
        </Panel>

        <Panel title="電路等價性驗證">
          {!report ? (
            <EmptyState>執行命令列最佳化後，這裡會顯示實際的 QCEC 等價性驗證結果。</EmptyState>
          ) : (
            <QECInspector
              qcecStatus={verificationStatus}
              equivalence={report.verification?.equivalence ?? report.verification?.detail}
            />
          )}
        </Panel>

        <Panel title="量子錯誤修正排程與硬體遙測">
          <EmptyState>
            目前最佳化報告不包含晶格手術排程或即時硬體校準資料。
            這裡不會推測或捏造解碼器與硬體測量數據。
          </EmptyState>
        </Panel>

        <div style={{ gridColumn: "1 / -1", minHeight: 0 }}>
          <Panel title="最近一次終端機輸出">
            {loadError ? (
              <EmptyState>無法讀取共用執行報告：{loadError}</EmptyState>
            ) : latestRun ? (
              <pre style={{
                margin: 0,
                color: "#cbd5e1",
                fontFamily: "Consolas, monospace",
                fontSize: 11,
                lineHeight: 1.55,
                whiteSpace: "pre-wrap",
                overflowWrap: "anywhere",
              }}>
                {latestRun.console_output}
              </pre>
            ) : (
              <EmptyState>
                {runningInTauri
                  ? "尚無終端機輸出。請從 PowerShell 執行 .\\Q-OMNISCOPE.ps1 開始最佳化。"
                  : "即時執行結果面板僅在 Tauri 桌面程式中提供。"}
              </EmptyState>
            )}
          </Panel>
        </div>
      </div>
    </main>
  );
}
