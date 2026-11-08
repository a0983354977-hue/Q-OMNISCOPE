// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface Candidate {
  label: string;
  gates: number;
  tCount: number;
  depth: number;
  cost: number;
  routing: number;
  verificationStatus: "verified" | "failed" | "not_checked";
}

interface Props {
  candidates: Candidate[];
  onSelect: (label: string) => void;
  selected?: string;
}

// ---------------------------------------------------------------------------
// Mini radar chart (pure SVG, no external dependencies)
// ---------------------------------------------------------------------------

const AXES = ["gates", "tCount", "depth", "cost", "routing"] as const;
type Axis = (typeof AXES)[number];

function radarPoint(angle: number, value: number, cx: number, cy: number, r: number) {
  const x = cx + r * value * Math.cos(angle - Math.PI / 2);
  const y = cy + r * value * Math.sin(angle - Math.PI / 2);
  return `${x},${y}`;
}

function RadarChart({ candidate, allCandidates }: { candidate: Candidate; allCandidates: Candidate[] }) {
  const CX = 60, CY = 60, R = 48;
  const n = AXES.length;

  // Normalise each axis to [0, 1] across all candidates
  const maxes: Record<Axis, number> = {
    gates:   Math.max(1, ...allCandidates.map(c => c.gates)),
    tCount:  Math.max(1, ...allCandidates.map(c => c.tCount)),
    depth:   Math.max(1, ...allCandidates.map(c => c.depth)),
    cost:    Math.max(1, ...allCandidates.map(c => c.cost)),
    routing: Math.max(1, ...allCandidates.map(c => c.routing)),
  };

  const vals = AXES.map(a => 1 - candidate[a] / maxes[a]); // invert: lower = better
  const points = AXES.map((_, i) => {
    const angle = (2 * Math.PI * i) / n;
    return radarPoint(angle, vals[i], CX, CY, R);
  }).join(" ");

  const gridPoints = (scale: number) =>
    AXES.map((_, i) => {
      const angle = (2 * Math.PI * i) / n;
      return radarPoint(angle, scale, CX, CY, R);
    }).join(" ");

  return (
    <svg width={120} height={120} style={{ display: "block", margin: "0 auto" }}>
      {/* Grid rings */}
      {[0.25, 0.5, 0.75, 1.0].map(s => (
        <polygon
          key={s}
          points={gridPoints(s)}
          fill="none"
          stroke="#334155"
          strokeWidth={1}
        />
      ))}
      {/* Axes */}
      {AXES.map((_, i) => {
        const angle = (2 * Math.PI * i) / n;
        const ex = CX + R * Math.cos(angle - Math.PI / 2);
        const ey = CY + R * Math.sin(angle - Math.PI / 2);
        return <line key={i} x1={CX} y1={CY} x2={ex} y2={ey} stroke="#475569" strokeWidth={1} />;
      })}
      {/* Data */}
      <polygon points={points} fill="#3b82f655" stroke="#3b82f6" strokeWidth={2} />
      {/* Labels */}
      {AXES.map((a, i) => {
        const angle = (2 * Math.PI * i) / n;
        const lx = CX + (R + 10) * Math.cos(angle - Math.PI / 2);
        const ly = CY + (R + 10) * Math.sin(angle - Math.PI / 2);
        return (
          <text key={a} x={lx} y={ly} textAnchor="middle" dominantBaseline="middle"
            fontSize={7} fill="#94a3b8">{a}</text>
        );
      })}
    </svg>
  );
}

// ---------------------------------------------------------------------------
// Main component
// ---------------------------------------------------------------------------

export default function CandidateArena({ candidates, onSelect, selected }: Props) {
  const metricLabels = {
    gates: "閘數",
    tCount: "T 閘數",
    depth: "深度",
    cost: "成本",
    routing: "路由",
  } as const;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8, overflowY: "auto", height: "100%" }}>
      {candidates.length === 0 && (
        <div style={{ color: "#64748b", textAlign: "center", marginTop: 32, fontSize: 13 }}>
          目前沒有候選電路。執行電路最佳化後即可查看結果。
        </div>
      )}
      {candidates.map(c => {
        const verified = c.verificationStatus === "verified";
        const failed = c.verificationStatus === "failed";
        const badge = verified ? "✓ 已驗證" : failed ? "✗ 未通過" : "未驗證";
        const badgeColor = verified ? "#86efac" : failed ? "#fca5a5" : "#cbd5e1";
        const badgeBackground = verified ? "#166534" : failed ? "#7f1d1d" : "#334155";
        return (
        <div
          key={c.label}
          onClick={() => onSelect(c.label)}
          style={{
            background: selected === c.label ? "#1e3a5f" : "#1e293b",
            border: `1px solid ${selected === c.label ? "#3b82f6" : "#334155"}`,
            borderRadius: 8,
            padding: 10,
            cursor: "pointer",
            display: "flex",
            gap: 12,
            alignItems: "center",
          }}
        >
          <RadarChart candidate={c} allCandidates={candidates} />
          <div style={{ flex: 1 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span style={{ color: "#e2e8f0", fontWeight: 700, fontFamily: "monospace", fontSize: 13 }}>
                {c.label}
              </span>
              <span style={{
                background: badgeBackground,
                color: badgeColor,
                fontSize: 10, borderRadius: 4, padding: "2px 6px"
              }}>
                {badge}
              </span>
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "2px 12px", marginTop: 6 }}>
              {(["gates", "tCount", "depth", "cost", "routing"] as const).map(k => (
                <div key={k} style={{ display: "flex", justifyContent: "space-between" }}>
                  <span style={{ color: "#64748b", fontSize: 11 }}>{metricLabels[k]}</span>
                  <span style={{ color: "#94a3b8", fontSize: 11, fontFamily: "monospace" }}>
                    {typeof c[k] === "number" ? (c[k] as number).toFixed(k === "cost" ? 2 : 0) : c[k]}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
        );
      })}
    </div>
  );
}
