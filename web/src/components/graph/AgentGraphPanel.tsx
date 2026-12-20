"use client";

import type { GraphNodeId, NodeRunStatus } from "@/types/control-tower";

export interface AgentGraphPanelProps {
  nodeStatuses: Record<string, NodeRunStatus>;
  activeBranchId: string;
  eventCount: number;
}

interface DagNodePos {
  id: GraphNodeId;
  label: string;
  sublabel: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

const DAG_NODES: readonly DagNodePos[] = [
  { id: "intake_node", label: "Intake", sublabel: "Telemetry hash", x: 112, y: 12, w: 156, h: 36 },
  { id: "impact_sql_agent", label: "Impact SQL", sublabel: "DuckDB Gold", x: 16, y: 74, w: 162, h: 38 },
  { id: "contracts_rag_agent", label: "Contracts RAG", sublabel: "pgvector + bbox", x: 202, y: 74, w: 162, h: 38 },
  { id: "evidence_join", label: "Evidence Join", sublabel: "Checkpoint anchor", x: 102, y: 138, w: 176, h: 38 },
  { id: "constraint_parser", label: "Constraint Parser", sublabel: "System 1 / NL", x: 102, y: 202, w: 176, h: 36 },
  { id: "optimizer_node", label: "MILP Optimizer", sublabel: "72 h Pareto + IIS", x: 102, y: 262, w: 176, h: 38 },
  { id: "waiver_arbitrage_node", label: "Waiver Arbitrage", sublabel: "Shadow price -> RAG", x: 102, y: 324, w: 176, h: 38 },
  { id: "verifier_guardrail", label: "Verifier Guardrail", sublabel: "Physics + System 1", x: 102, y: 386, w: 176, h: 36 },
  { id: "dry_run_diff", label: "Dry-Run Diff", sublabel: "SQL + Legal Packet", x: 102, y: 446, w: 176, h: 36 },
  { id: "hitl_approval", label: "HITL Approval", sublabel: "interrupt() gate", x: 16, y: 508, w: 162, h: 38 },
  { id: "erp_executor", label: "ACID Commit", sublabel: "idempotency_key", x: 202, y: 508, w: 162, h: 38 },
] as const;

function strokeForStatus(status: NodeRunStatus): string {
  switch (status) {
    case "running":
      return "var(--color-accent)";
    case "completed":
      return "var(--color-success)";
    case "cached":
      return "var(--color-accent-2)";
    case "interrupted":
      return "var(--color-warn)";
    case "failed":
      return "var(--color-error)";
    default:
      return "var(--color-rule-2)";
  }
}

function fillForStatus(status: NodeRunStatus): string {
  switch (status) {
    case "running":
      return "var(--color-paper-2)";
    case "completed":
      return "var(--color-success-soft)";
    case "cached":
      return "var(--color-accent-2-soft)";
    case "interrupted":
      return "var(--color-warn-soft)";
    case "failed":
      return "var(--color-error-soft)";
    default:
      return "var(--color-paper-3)";
  }
}

function badgeForStatus(status: NodeRunStatus): { text: string; fill: string } {
  switch (status) {
    case "running":
      return { text: "RUN", fill: "var(--color-ink)" };
    case "completed":
      return { text: "OK", fill: "var(--color-success)" };
    case "cached":
      return { text: "0ms", fill: "var(--color-accent-2)" };
    case "interrupted":
      return { text: "HOLD", fill: "var(--color-warn)" };
    case "failed":
      return { text: "ERR", fill: "var(--color-error)" };
    default:
      return { text: "IDLE", fill: "var(--color-muted-2)" };
  }
}

/**
 * Live closed-loop LangGraph topology visualizer rendered in the Inspector Graph tab.
 * Reflects real-time SSE node states, parallel evidence super-step, checkpoint fork
 * anchor at evidence_join, and closed-loop MILP <-> Waiver Arbitrage feedback.
 */
export function AgentGraphPanel({
  nodeStatuses,
  activeBranchId,
  eventCount,
}: AgentGraphPanelProps) {
  const isForked = activeBranchId !== "v1";

  return (
    <div id="agent-graph-slot" className="p-md flex flex-col gap-sm">
      <div className="flex items-center justify-between gap-sm">
        <div>
          <p className="text-xs font-medium text-ink">Closed-loop agent graph</p>
          <p className="text-xs text-muted">
            Parallel SQL and RAG, checkpoint fork, MILP waiver feedback
          </p>
        </div>
        <span className="ct-measure text-xs text-accent-2">
          {activeBranchId} / {eventCount} ev
        </span>
      </div>

      {/* Crisp inline SVG DAG (all colors via CSS tokens) */}
      <div className="border border-rule bg-paper-3 p-xs overflow-x-auto">
        <svg
          viewBox="0 0 380 558"
          className="w-full h-auto max-h-[540px] max-w-[360px] mx-auto"
          role="img"
          aria-label="Live closed-loop LangGraph execution diagram"
        >
          {/* Parallel fan-out edges: intake -> impact_sql & contracts_rag */}
          <path
            d="M 190 48 L 190 61 L 97 61 L 97 74"
            fill="none"
            stroke="var(--color-rule-2)"
            strokeWidth="1.2"
          />
          <path
            d="M 190 48 L 190 61 L 283 61 L 283 74"
            fill="none"
            stroke="var(--color-rule-2)"
            strokeWidth="1.2"
          />

          {/* Fan-in edges: impact_sql & contracts_rag -> evidence_join */}
          <path
            d="M 97 112 L 97 125 L 190 125 L 190 138"
            fill="none"
            stroke={
              nodeStatuses.impact_sql_agent === "cached"
                ? "var(--color-accent-2)"
                : "var(--color-rule-2)"
            }
            strokeWidth="1.2"
          />
          <path
            d="M 283 112 L 283 125 L 190 125 L 190 138"
            fill="none"
            stroke={
              nodeStatuses.contracts_rag_agent === "cached"
                ? "var(--color-accent-2)"
                : "var(--color-rule-2)"
            }
            strokeWidth="1.2"
          />

          {/* Linear spine: evidence_join -> dry_run_diff */}
          <line x1="190" y1="176" x2="190" y2="202" stroke="var(--color-rule-2)" strokeWidth="1.2" />
          <line x1="190" y1="238" x2="190" y2="262" stroke="var(--color-rule-2)" strokeWidth="1.2" />
          <line x1="190" y1="300" x2="190" y2="324" stroke="var(--color-rule-2)" strokeWidth="1.2" />
          <line x1="190" y1="362" x2="190" y2="386" stroke="var(--color-rule-2)" strokeWidth="1.2" />
          <line x1="190" y1="422" x2="190" y2="446" stroke="var(--color-rule-2)" strokeWidth="1.2" />

          {/* Dry-run -> HITL -> ACID Commit */}
          <path
            d="M 190 482 L 190 495 L 97 495 L 97 508"
            fill="none"
            stroke="var(--color-rule-2)"
            strokeWidth="1.2"
          />
          <line x1="178" y1="527" x2="202" y2="527" stroke="var(--color-rule-2)" strokeWidth="1.2" />

          {/* Closed-loop feedback arc: Waiver Arbitrage -> MILP Optimizer */}
          <path
            d="M 278 343 L 340 343 L 340 281 L 278 281"
            fill="none"
            stroke="var(--color-success)"
            strokeWidth="1.2"
            strokeDasharray="3 3"
          />
          <text
            x="346"
            y="315"
            fill="var(--color-success)"
            fontSize="8.5"
            fontFamily="var(--font-outlier)"
            transform="rotate(90 346 315)"
            textAnchor="middle"
          >
            ROI loop
          </text>

          {/* Time-Travel checkpoint fork arc: HITL -> evidence_join */}
          <path
            d="M 102 157 L 36 157 L 36 220 L 102 220"
            fill="none"
            stroke={isForked ? "var(--color-accent-2)" : "var(--color-muted-2)"}
            strokeWidth="1.2"
            strokeDasharray="3 3"
          />
          <text
            x="28"
            y="190"
            fill={isForked ? "var(--color-accent-2)" : "var(--color-muted-2)"}
            fontSize="8.5"
            fontFamily="var(--font-outlier)"
            transform="rotate(-90 28 190)"
            textAnchor="middle"
          >
            fork
          </text>

          {/* Nodes */}
          {DAG_NODES.map((node) => {
            const status = nodeStatuses[node.id] ?? "pending";
            const badge = badgeForStatus(status);
            return (
              <g key={node.id}>
                <rect
                  x={node.x}
                  y={node.y}
                  width={node.w}
                  height={node.h}
                  fill={fillForStatus(status)}
                  stroke={strokeForStatus(status)}
                  strokeWidth={status === "running" ? 1.6 : 1}
                />
                <text
                  x={node.x + 8}
                  y={node.y + 15}
                  fill="var(--color-ink)"
                  fontSize="10.5"
                  fontWeight="500"
                  fontFamily="var(--font-body)"
                >
                  {node.label}
                </text>
                <text
                  x={node.x + 8}
                  y={node.y + 28}
                  fill="var(--color-muted)"
                  fontSize="8.8"
                  fontFamily="var(--font-outlier)"
                >
                  {node.sublabel}
                </text>
                <text
                  x={node.x + node.w - 8}
                  y={node.y + 15}
                  fill={badge.fill}
                  fontSize="8.8"
                  fontWeight="500"
                  fontFamily="var(--font-outlier)"
                  textAnchor="end"
                >
                  {badge.text}
                </text>
              </g>
            );
          })}
        </svg>
      </div>

      {/* Compact legend (monochrome + semantic status swatches) */}
      <div className="flex flex-wrap items-center justify-between gap-xs text-xs text-muted">
        <span className="ct-measure">
          Cached fork: 0 SQL / RAG recalls
        </span>
        <span className="ct-measure text-success">
          Green arc: MILP waiver re-solve
        </span>
      </div>
    </div>
  );
}
