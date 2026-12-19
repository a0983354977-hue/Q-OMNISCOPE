interface Verification {
  status?: string;
  equivalence?: string;
  detail?: string;
  method?: string;
  mode?: string;
  elapsed_ms?: number;
  selected_candidate?: string;
}

interface Props {
  verification?: Verification;
}

const STATUS_LABELS: Record<string, string> = {
  verified: "已驗證等價",
  not_equivalent: "電路不等價",
  verification_failed: "驗證未通過",
  skipped: "已略過",
  partial: "部分完成（動態區段未驗證）",
  error: "錯誤",
  "not run": "尚未執行",
};

export default function QECInspector({ verification }: Props) {
  const qcecStatus = verification?.status ?? "no run";
  const verified = qcecStatus === "verified";
  const failed = qcecStatus === "not_equivalent"
    || qcecStatus === "verification_failed"
    || qcecStatus === "error";
  const color = verified ? "#22c55e" : failed ? "#ef4444" : "#f59e0b";
  const label = STATUS_LABELS[qcecStatus] ?? qcecStatus;
  const equivalence = verification?.equivalence ?? verification?.detail;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10, fontSize: 12 }}>
      <div style={{
        display: "flex",
        alignItems: "center",
        gap: 8,
        background: "#1e293b",
        borderRadius: 8,
        padding: "8px 12px",
      }}>
        <div style={{ width: 12, height: 12, borderRadius: "50%", background: color }} />
        <span style={{ color: "#94a3b8" }}>MQT QCEC 等價性檢查</span>
        <span style={{ color, fontWeight: 700, marginLeft: "auto" }}>{label}</span>
      </div>
      {verification && (
        <div style={{ display: "grid", gap: 4, color: "#cbd5e1" }}>
          {equivalence && (
            <div>
              <span style={{ color: "#64748b" }}>結果：</span>
              <span style={{ fontFamily: "monospace" }}>{equivalence}</span>
            </div>
          )}
          {verification.method && (
            <div><span style={{ color: "#64748b" }}>方法：</span>{verification.method}</div>
          )}
          {verification.mode && (
            <div><span style={{ color: "#64748b" }}>模式：</span>{verification.mode}</div>
          )}
          {verification.selected_candidate && (
            <div><span style={{ color: "#64748b" }}>選定候選：</span>{verification.selected_candidate}</div>
          )}
          {verification.elapsed_ms != null && (
            <div><span style={{ color: "#64748b" }}>耗時：</span>{verification.elapsed_ms} ms</div>
          )}
        </div>
      )}
      <div style={{ color: "#64748b", lineHeight: 1.6 }}>
        最佳化報告不包含量子錯誤修正解碼指標或 syndrome 資料。
        這裡不會推測解碼器或硬體測量結果。
      </div>
    </div>
  );
}
