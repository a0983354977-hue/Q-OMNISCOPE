// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface QubitTelemetry {
  id: number;
  errorRate: number;
  t1Us: number;
  t2Us: number;
  hot: boolean;
}

interface Props {
  qubits: QubitTelemetry[];
  calibratedAt?: string;
}

// ---------------------------------------------------------------------------
// Single qubit bar
// ---------------------------------------------------------------------------

function QubitBar({ q }: { q: QubitTelemetry }) {
  // Map error rate 0..0.1 to colour green→red
  const pct = Math.min(1, q.errorRate / 0.1);
  const r = Math.round(pct * 239);
  const g = Math.round((1 - pct) * 200);
  const color = `rgb(${r},${g},50)`;

  return (
    <div style={{
      background: q.hot ? "#450a0a" : "#1e293b",
      border: `1px solid ${q.hot ? "#ef4444" : "#334155"}`,
      borderRadius: 6,
      padding: "6px 8px",
      minWidth: 80,
    }}>
      {/* Qubit ID + hot badge */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
        <span style={{ color: "#e2e8f0", fontFamily: "monospace", fontSize: 12, fontWeight: 700 }}>q{q.id}</span>
        {q.hot && (
          <span style={{ background: "#ef4444", color: "white", fontSize: 9, borderRadius: 3, padding: "1px 4px" }}>
            HOT
          </span>
        )}
      </div>

      {/* Error rate bar */}
      <div style={{ background: "#0f172a", borderRadius: 3, height: 6, marginBottom: 4, overflow: "hidden" }}>
        <div style={{ width: `${pct * 100}%`, height: "100%", background: color, borderRadius: 3, transition: "width 0.3s" }} />
      </div>

      {/* Metrics */}
      <div style={{ fontSize: 10, color: "#64748b", lineHeight: 1.6 }}>
        <div>err <span style={{ color: "#94a3b8", fontFamily: "monospace" }}>{(q.errorRate * 100).toFixed(2)}%</span></div>
        <div>T1 <span style={{ color: "#94a3b8", fontFamily: "monospace" }}>{q.t1Us.toFixed(0)}µs</span></div>
        <div>T2 <span style={{ color: "#94a3b8", fontFamily: "monospace" }}>{q.t2Us.toFixed(0)}µs</span></div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main component
// ---------------------------------------------------------------------------

export default function TelemetryBar({ qubits, calibratedAt }: Props) {
  const hotCount = qubits.filter(q => q.hot).length;
  const avgErr = qubits.length > 0
    ? qubits.reduce((s, q) => s + q.errorRate, 0) / qubits.length
    : 0;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8, height: "100%" }}>
      {/* Summary header */}
      <div style={{
        display: "flex", justifyContent: "space-between", alignItems: "center",
        background: "#1e293b", borderRadius: 8, padding: "6px 12px",
      }}>
        <div style={{ display: "flex", gap: 16 }}>
          <span style={{ color: "#64748b", fontSize: 11 }}>
            Qubits: <span style={{ color: "#e2e8f0" }}>{qubits.length}</span>
          </span>
          <span style={{ color: hotCount > 0 ? "#ef4444" : "#22c55e", fontSize: 11 }}>
            Hot: {hotCount}
          </span>
          <span style={{ color: "#64748b", fontSize: 11 }}>
            Avg err: <span style={{ color: "#94a3b8", fontFamily: "monospace" }}>{(avgErr * 100).toFixed(3)}%</span>
          </span>
        </div>
        {calibratedAt && (
          <span style={{ color: "#475569", fontSize: 10 }}>
            cal: {calibratedAt}
          </span>
        )}
      </div>

      {/* Qubit grid */}
      <div style={{
        display: "flex", flexWrap: "wrap", gap: 6,
        overflowY: "auto", flex: 1,
      }}>
        {qubits.map(q => <QubitBar key={q.id} q={q} />)}
      </div>

      {/* Legend */}
      <div style={{ display: "flex", gap: 12, alignItems: "center", paddingLeft: 2 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
          <div style={{ width: 10, height: 6, background: "rgb(50,200,50)", borderRadius: 2 }} />
          <span style={{ color: "#64748b", fontSize: 10 }}>low error</span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
          <div style={{ width: 10, height: 6, background: "rgb(239,50,50)", borderRadius: 2 }} />
          <span style={{ color: "#64748b", fontSize: 10 }}>high error</span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
          <div style={{ width: 10, height: 10, background: "#450a0a", border: "1px solid #ef4444", borderRadius: 2 }} />
          <span style={{ color: "#64748b", fontSize: 10 }}>hot qubit</span>
        </div>
      </div>
    </div>
  );
}
