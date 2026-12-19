import { useEffect, useMemo, useState } from "react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import CandidateArena, { type Candidate } from "./components/CandidateArena";
import QECInspector from "./components/QECInspector";

interface PipelineStage {
  stage: string;
  status: string;
  detail?: string;
  error?: string;
  reason?: string;
  elapsed_ms?: number;
  engines?: PipelineStage[];
}

interface PipelineCandidate {
  label: string;
  gates: number;
  t_count: number;
  depth: number;
  cost: number;
  routing: number;
  engine?: string;
  two_qubit?: number;
  swaps?: number;
  nonlocal?: number;
  fingerprint?: string;
}

interface PipelineReport {
  tool?: string;
  version?: string;
  status: string;
  input: string;
  objective: string;
  artifacts?: Record<string, string>;
  stages: PipelineStage[];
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
    two_qubit_before?: number;
    two_qubit_after?: number;
  };
  verification?: {
    status: string;
    method?: string;
    mode?: string;
    equivalence?: string;
    detail?: string;
    elapsed_ms?: number;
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

interface QecStage {
  stage: string;
  status: string;
  error_code?: string;
  field?: string;
  message?: string;
  error?: string;
  detail?: string;
  elapsed_ms?: number;
  unsupported?: boolean;
}

interface QecReason {
  code: string;
  message: string;
}

interface QecExperiment {
  experiment_id?: string | null;
  experiment_name?: string | null;
  experiment_type?: string | null;
  creation_time?: string | null;
  source_type?: string | null;
  backend?: string | null;
  circuit_source?: string | null;
  circuit_format?: string | null;
  circuit_hash?: string | null;
  code_family?: string | null;
  code_distance?: number | null;
  rounds?: number | null;
  detector_count?: number | null;
  observable_count?: number | null;
  noise_model_id?: string | null;
  noise_model_type?: string | null;
  decoder_name?: string | null;
  decoder_version?: string | null;
  random_seed?: number | null;
  requested_shots?: number | null;
  actual_shots?: number | null;
  actual_errors?: number | null;
  maximum_errors?: number | null;
  batch_size?: number | null;
  worker_count?: number | null;
  logical_error_rate?: number | null;
  confidence_interval?: number[] | null;
  statistical_method?: string | null;
  confidence_level?: number | null;
  completion_status?: string | null;
}

interface QecDirectDecode {
  shots?: number;
  logical_failures?: number;
  mismatch_shots?: number;
  logical_failure_rate?: number;
  seed_base?: number;
  seed_rule?: string;
  sampling_csv?: string | null;
}

interface QecStatistics {
  actual_shots?: number;
  actual_errors?: number;
  logical_error_rate?: number;
  confidence_interval?: number[] | null;
  confidence_level?: number | null;
  statistical_method?: string | null;
  zero_errors?: boolean;
  higher_bound_only?: boolean;
  note?: string | null;
}

interface QecReport {
  report_version?: string;
  schema_version?: string;
  status: string;
  source_type?: string | null;
  backend?: string | null;
  data_source_note?: string | null;
  hardware_measurement?: boolean | null;
  seed_note?: string | null;
  failure_reason?: QecReason | null;
  incomplete_reason?: QecReason | null;
  experiment?: QecExperiment | null;
  stages?: QecStage[];
  direct_decode?: QecDirectDecode | null;
  statistics?: QecStatistics | null;
  dependency_versions?: Record<string, string | null> | null;
  artifacts?: Record<string, string> | null;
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
  partial: "部分完成（動態區段未驗證）",
  skipped: "已略過",
  error: "錯誤",
  not_equivalent: "電路不等價",
  "not run": "尚未執行",
  COMPLETED: "已完成",
  FAILED: "失敗",
  UNSUPPORTED: "不支援",
  INCOMPLETE: "未完成",
  VALIDATING: "驗證中",
  CREATED: "已建立",
};

function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

function stageColor(status: string): string {
  if (status === "ok" || status === "verified" || status === "COMPLETED") return "#22c55e";
  if (status === "skipped" || status === "INCOMPLETE" || status === "VALIDATING") return "#f59e0b";
  return "#ef4444";
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <span style={{ color: "#64748b" }}>{label}：</span>
      {children}
    </div>
  );
}

function formatRate(value: number | null | undefined): string {
  if (value == null) return "—";
  if (value === 0) return "0";
  return value.toExponential(6);
}

function formatInterval(interval: number[] | null | undefined): string {
  if (!interval || interval.length < 2) return "—";
  return `[${formatRate(interval[0])}, ${formatRate(interval[1])}]`;
}

function QecContent({ report }: { report: QecReport }) {
  const experiment = report.experiment;
  const sourceType = report.source_type ?? experiment?.source_type ?? null;
  const isFormalSource = sourceType === "REAL_SIMULATION" || sourceType === "REAL_HARDWARE";
  const stages = report.stages ?? [];
  const artifacts = report.artifacts ?? {};
  const statistics = report.statistics;
  const directDecode = report.direct_decode;
  const dependencyVersions = report.dependency_versions ?? {};

  return (
    <div style={{ display: "grid", gap: 8, fontSize: 12 }}>
      <div style={{
        display: "flex",
        alignItems: "center",
        gap: 8,
        background: "#1e293b",
        borderRadius: 8,
        padding: "8px 12px",
      }}>
        <div style={{ width: 12, height: 12, borderRadius: "50%", background: stageColor(report.status) }} />
        <span style={{ color: "#94a3b8" }}>完成狀態</span>
        <span style={{ color: stageColor(report.status), fontWeight: 700, marginLeft: "auto" }}>
          {statusLabel(report.status)}
        </span>
      </div>

      {report.failure_reason && (
        <div style={{ color: "#fca5a5", lineHeight: 1.6 }}>
          失敗原因：{report.failure_reason.code}：{report.failure_reason.message}
        </div>
      )}
      {report.incomplete_reason && (
        <div style={{ color: "#fcd34d", lineHeight: 1.6 }}>
          未完成原因：{report.incomplete_reason.code}：{report.incomplete_reason.message}
        </div>
      )}

      {!isFormalSource ? (
        <div style={{ color: "#fcd34d", lineHeight: 1.7 }}>
          資料來源為 {String(sourceType)}，不是正式模擬（REAL_SIMULATION）或硬體測量（REAL_HARDWARE）結果，
          因此不顯示為正式實驗數據。
        </div>
      ) : !experiment ? (
        <div style={{ color: "#fcd34d", lineHeight: 1.7 }}>
          報告缺少 experiment 欄位，無法顯示實驗資料。
        </div>
      ) : (
        <>
          <Row label="Experiment ID">{experiment.experiment_id ?? "—"}</Row>
          {experiment.experiment_name && <Row label="Experiment Name">{experiment.experiment_name}</Row>}
          <Row label="Backend">{report.backend ?? experiment.backend ?? "—"}</Row>
          <Row label="Source Type">{sourceType ?? "—"}</Row>
          <Row label="Hardware Measurement">
            {report.hardware_measurement == null ? "—" : String(report.hardware_measurement)}
          </Row>
          <Row label="Experiment Type">{experiment.experiment_type ?? "—"}</Row>
          <Row label="Code Family / Distance / Rounds">
            {experiment.code_family ?? "—"} / {experiment.code_distance ?? "—"} / {experiment.rounds ?? "—"}
          </Row>
          <Row label="Circuit Source">{experiment.circuit_source ?? "—"}</Row>
          <Row label="Circuit Hash">
            <span style={{ fontFamily: "monospace", fontSize: 11 }}>{experiment.circuit_hash ?? "—"}</span>
          </Row>
          <Row label="Detectors / Observables">
            {experiment.detector_count ?? "—"} / {experiment.observable_count ?? "—"}
          </Row>
          <Row label="Noise Model">
            {experiment.noise_model_id ?? "—"}
            {experiment.noise_model_type ? ` (${experiment.noise_model_type})` : ""}
          </Row>
          <Row label="Requested / Actual Shots">
            {experiment.requested_shots ?? "—"} / {experiment.actual_shots ?? "—"}
          </Row>
          <Row label="Actual Logical Errors">{experiment.actual_errors ?? "—"}</Row>
          <Row label="Logical Error Rate">{formatRate(experiment.logical_error_rate)}</Row>
          <Row label="Confidence Interval">
            {experiment.confidence_interval
              ? `${formatInterval(experiment.confidence_interval)} (${experiment.statistical_method ?? "—"}, level ${experiment.confidence_level ?? "—"})`
              : "—"}
          </Row>
          <Row label="Decoder">
            {experiment.decoder_name ?? "—"} {experiment.decoder_version ?? ""}
          </Row>
          <Row label="Random Seed">{experiment.random_seed ?? "—"}</Row>
          <Row label="Batch Size / Workers">
            {experiment.batch_size ?? "—"} / {experiment.worker_count ?? "—"}
          </Row>
          <Row label="Maximum Errors">{experiment.maximum_errors ?? "—"}</Row>
          <Row label="Completion Status">{statusLabel(experiment.completion_status ?? report.status)}</Row>
          {experiment.creation_time && <Row label="Creation Time">{experiment.creation_time}</Row>}

          {statistics && (
            <div style={{ background: "#1e293b", borderRadius: 8, padding: "8px 10px", lineHeight: 1.7 }}>
              <div style={{ color: "#94a3b8", fontWeight: 700, marginBottom: 4 }}>Statistics</div>
              <div>
                errors / shots：{statistics.actual_errors ?? "—"} / {statistics.actual_shots ?? "—"}
              </div>
              <div>logical_error_rate：{formatRate(statistics.logical_error_rate)}</div>
              <div>
                confidence_interval：{formatInterval(statistics.confidence_interval)}
                {" "}({statistics.statistical_method ?? "—"}, level {statistics.confidence_level ?? "—"})
              </div>
              <div>method note：{statistics.note ?? "—"}</div>
            </div>
          )}

          {directDecode && (
            <div style={{ background: "#1e293b", borderRadius: 8, padding: "8px 10px", lineHeight: 1.7 }}>
              <div style={{ color: "#94a3b8", fontWeight: 700, marginBottom: 4 }}>Direct Stim / PyMatching Decode</div>
              <div>shots：{directDecode.shots ?? "—"}</div>
              <div>logical_failures：{directDecode.logical_failures ?? "—"}</div>
              <div>mismatch_shots：{directDecode.mismatch_shots ?? "—"}</div>
              <div>logical_failure_rate：{formatRate(directDecode.logical_failure_rate)}</div>
              <div>seed_base：{directDecode.seed_base ?? "—"}</div>
              <div>seed_rule：{directDecode.seed_rule ?? "—"}</div>
              <div style={{ fontFamily: "monospace", fontSize: 11, overflowWrap: "anywhere" }}>
                sampling_csv：{directDecode.sampling_csv ?? "—"}
              </div>
            </div>
          )}
        </>
      )}

      {stages.length > 0 && (
        <div style={{ background: "#1e293b", borderRadius: 8, padding: "8px 10px", lineHeight: 1.7 }}>
          <div style={{ color: "#94a3b8", fontWeight: 700, marginBottom: 4 }}>Stages</div>
          {stages.map((stage, index) => (
            <div key={`${stage.stage}-${index}`}>
              <span style={{ color: stageColor(stage.status), fontWeight: 700 }}>
                [{statusLabel(stage.status)}]
              </span>{" "}
              {stage.stage}
              {stage.error_code ? ` (${stage.error_code})` : ""}
              {stage.field ? ` field=${stage.field}` : ""}
              {stage.message ? `：${stage.message}` : ""}
              {stage.error ? `：${stage.error}` : ""}
              {stage.detail ? `：${stage.detail}` : ""}
              {stage.elapsed_ms != null ? ` (${stage.elapsed_ms} ms)` : ""}
            </div>
          ))}
        </div>
      )}

      {Object.keys(artifacts).length > 0 && (
        <div style={{ background: "#1e293b", borderRadius: 8, padding: "8px 10px", lineHeight: 1.7 }}>
          <div style={{ color: "#94a3b8", fontWeight: 700, marginBottom: 4 }}>Artifacts</div>
          {Object.entries(artifacts).map(([name, path]) => (
            <div key={name} style={{ fontFamily: "monospace", fontSize: 11, overflowWrap: "anywhere" }}>
              {name}：{path}
            </div>
          ))}
        </div>
      )}

      {Object.keys(dependencyVersions).length > 0 && (
        <div style={{ background: "#1e293b", borderRadius: 8, padding: "8px 10px", lineHeight: 1.7 }}>
          <div style={{ color: "#94a3b8", fontWeight: 700, marginBottom: 4 }}>Dependency Versions</div>
          {Object.entries(dependencyVersions).map(([name, version]) => (
            <div key={name} style={{ fontFamily: "monospace", fontSize: 11 }}>
              {name}：{version ?? "—"}
            </div>
          ))}
        </div>
      )}

      {report.data_source_note && (
        <div style={{ color: "#64748b", fontSize: 11, lineHeight: 1.6 }}>
          {report.data_source_note}
        </div>
      )}
      {report.seed_note && (
        <div style={{ color: "#64748b", fontSize: 11, lineHeight: 1.6 }}>
          {report.seed_note}
        </div>
      )}
    </div>
  );
}

export default function App() {
  const [latestRun, setLatestRun] = useState<LatestRun | null>(null);
  const [qecReport, setQecReport] = useState<QecReport | null>(null);
  const [qecLoadError, setQecLoadError] = useState<string | null>(null);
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
      try {
        const qec = await invoke<QecReport | null>("get_latest_qec_report");
        if (active) {
          setQecReport(qec);
          setQecLoadError(null);
        }
      } catch (error) {
        if (active) setQecLoadError(String(error));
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
      : (verificationStatus === "not_equivalent" || verificationStatus === "verification_failed")
        && candidate.label === selectedCandidate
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
            <div style={{ display: "grid", gap: 6, fontSize: 12 }}>
              <Row label="輸入電路">{report.input}</Row>
              <Row label="最佳化目標">{report.objective}</Row>
              <Row label="流程狀態">{statusLabel(report.status)}</Row>
              {report.version && <Row label="工具版本">{report.tool ?? "qomni"} {report.version}</Row>}
              {metrics && (
                <>
                  <div>閘數：{metrics.gates_before} → {metrics.gates_after}（{metrics.gate_reduction_pct.toFixed(2)}%）</div>
                  <div>T 閘數：{metrics.t_count_before} → {metrics.t_count_after}</div>
                  <div>電路深度：{metrics.depth_before} → {metrics.depth_after}</div>
                  {metrics.two_qubit_before != null && metrics.two_qubit_after != null && (
                    <div>雙量子位閘：{metrics.two_qubit_before} → {metrics.two_qubit_after}</div>
                  )}
                </>
              )}
              {report.stages?.length > 0 && (
                <div style={{ background: "#1e293b", borderRadius: 8, padding: "6px 8px", lineHeight: 1.7 }}>
                  {report.stages.map((stage, index) => (
                    <div key={`${stage.stage}-${index}`}>
                      <span style={{ color: stageColor(stage.status), fontWeight: 700 }}>
                        [{statusLabel(stage.status)}]
                      </span>{" "}
                      {stage.stage}
                      {stage.detail ? `：${stage.detail}` : ""}
                      {stage.reason ? `：${stage.reason}` : ""}
                      {stage.error ? `：${stage.error}` : ""}
                    </div>
                  ))}
                </div>
              )}
              {report.artifacts && Object.keys(report.artifacts).length > 0 && (
                <div style={{ color: "#64748b", fontSize: 11, overflowWrap: "anywhere" }}>
                  產物：{Object.entries(report.artifacts).map(([name, path]) => `${name}=${path}`).join("；")}
                </div>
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
            <QECInspector verification={report.verification} />
          )}
        </Panel>

        <Panel title="量子錯誤修正實驗報告 (QEC)">
          {!runningInTauri ? (
            <EmptyState>請開啟桌面程式以讀取最近一次真實 QEC 實驗報告。</EmptyState>
          ) : qecLoadError ? (
            <EmptyState>讀取 QEC 報告失敗：{qecLoadError}</EmptyState>
          ) : !qecReport ? (
            <EmptyState>
              尚無真實 QEC 實驗報告。請執行 <code>python -m qomni qec run ... --latest-report</code>
              將 report 寫入 <code>%LOCALAPPDATA%\\Q-OMNISCOPE\\latest-qec-report.json</code>。
              本面板不顯示任何預設或模擬數據。
            </EmptyState>
          ) : (
            <QecContent report={qecReport} />
          )}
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
