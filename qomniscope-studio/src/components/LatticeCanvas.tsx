import { useRef, useEffect } from "react";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export type PatchKind = "Data" | "Routing" | "MagicState";

export interface PatchInfo {
  id: number;
  row: number;
  col: number;
  kind: PatchKind;
}

export type OpKind =
  | "Merge"
  | "Split"
  | "MagicInject"
  | "CliffordInPlace"
  | "Measure";

export interface LatticeOp {
  timeStep: number;
  kind: OpKind;
  a?: number;
  b?: number;
  gate?: string;
}

interface Props {
  patches: PatchInfo[];
  ops: LatticeOp[];
  currentStep: number;
}

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const CELL = 48;       // pixels per grid cell
const PAD  = 24;       // canvas padding
const RADIUS = 18;     // patch circle radius

const PATCH_COLORS: Record<PatchKind, string> = {
  Data:       "#3b82f6", // blue
  Routing:    "#6b7280", // gray
  MagicState: "#8b5cf6", // purple
};

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export default function LatticeCanvas({ patches, ops, currentStep }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const maxRow = Math.max(0, ...patches.map(p => p.row));
    const maxCol = Math.max(0, ...patches.map(p => p.col));
    const W = (maxCol + 1) * CELL + PAD * 2;
    const H = (maxRow + 1) * CELL + PAD * 2;
    canvas.width  = W;
    canvas.height = H;

    // Background
    ctx.fillStyle = "#0f172a";
    ctx.fillRect(0, 0, W, H);

    // Position map
    const posMap = new Map<number, { cx: number; cy: number }>();
    for (const p of patches) {
      posMap.set(p.id, {
        cx: PAD + p.col * CELL + CELL / 2,
        cy: PAD + p.row * CELL + CELL / 2,
      });
    }

    // Active ops at currentStep
    const activeOps = ops.filter(o => o.timeStep === currentStep);
    const mergeActive = new Set<string>();
    const magicActive = new Set<number>();
    for (const op of activeOps) {
      if ((op.kind === "Merge" || op.kind === "Split") && op.a != null && op.b != null) {
        mergeActive.add(`${op.a}-${op.b}`);
      }
      if (op.kind === "MagicInject" && op.b != null) {
        magicActive.add(op.b);
      }
    }

    // Draw merge lines
    for (const op of activeOps) {
      if (op.kind === "Merge" && op.a != null && op.b != null) {
        const pa = posMap.get(op.a);
        const pb = posMap.get(op.b);
        if (pa && pb) {
          ctx.strokeStyle = "#f97316"; // orange
          ctx.lineWidth = 4;
          ctx.setLineDash([6, 3]);
          ctx.beginPath();
          ctx.moveTo(pa.cx, pa.cy);
          ctx.lineTo(pb.cx, pb.cy);
          ctx.stroke();
          ctx.setLineDash([]);
        }
      }
    }

    // Draw patches
    for (const p of patches) {
      const pos = posMap.get(p.id);
      if (!pos) continue;
      const isMagic = magicActive.has(p.id);
      const baseColor = PATCH_COLORS[p.kind];

      // Glow for active patches
      if (isMagic) {
        ctx.shadowColor = "#a78bfa";
        ctx.shadowBlur = 18;
      }

      ctx.fillStyle = baseColor;
      ctx.beginPath();
      ctx.arc(pos.cx, pos.cy, RADIUS, 0, Math.PI * 2);
      ctx.fill();

      ctx.shadowBlur = 0;

      // Border
      ctx.strokeStyle = "#e2e8f0";
      ctx.lineWidth = 1.5;
      ctx.stroke();

      // Label
      ctx.fillStyle = "#f8fafc";
      ctx.font = "bold 11px monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(`q${p.id}`, pos.cx, pos.cy);

      // Magic star indicator
      if (isMagic) {
        ctx.fillStyle = "#fbbf24";
        ctx.font = "16px serif";
        ctx.fillText("★", pos.cx + RADIUS - 2, pos.cy - RADIUS + 4);
      }
    }

    // Step counter
    ctx.fillStyle = "#94a3b8";
    ctx.font = "12px monospace";
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillText(`step ${currentStep}`, 4, 4);

  }, [patches, ops, currentStep]);

  return (
    <div style={{ background: "#0f172a", borderRadius: 8, overflow: "auto", padding: 4 }}>
      <canvas ref={canvasRef} style={{ display: "block" }} />
    </div>
  );
}
