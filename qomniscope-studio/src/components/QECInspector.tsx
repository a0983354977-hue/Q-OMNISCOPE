interface Props {
  qcecStatus: string;
  equivalence?: string;
}

export default function QECInspector({ qcecStatus, equivalence }: Props) {
  const verified = qcecStatus === "verified";
  const failed = qcecStatus === "not_equivalent" || qcecStatus === "verification_failed";
  const color = verified ? "#22c55e" : failed ? "#ef4444" : "#f59e0b";
  const label = verified ? "已驗證等價" : failed ? "驗證未通過" : qcecStatus === "no run" ? "尚未執行" : qcecStatus;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <div style={{
        display: "flex",
        alignItems: "center",
        gap: 8,
        background: "#1e293b",
        borderRadius: 8,
        padding: "8px 12px",
      }}>
        <div style={{ width: 12, height: 12, borderRadius: "50%", background: color }} />
        <span style={{ color: "#94a3b8", fontSize: 12 }}>MQT QCEC 等價性檢查</span>
        <span style={{ color, fontWeight: 700, fontSize: 12, marginLeft: "auto" }}>{label}</span>
      </div>
      {equivalence && (
        <div style={{ color: "#cbd5e1", fontFamily: "monospace", fontSize: 12 }}>
          {equivalence}
        </div>
      )}
      <div style={{ color: "#64748b", fontSize: 12, lineHeight: 1.6 }}>
        最佳化報告不包含量子錯誤修正解碼指標或 syndrome 資料。
        這裡不會推測解碼器或硬體測量結果。
      </div>
    </div>
  );
}
