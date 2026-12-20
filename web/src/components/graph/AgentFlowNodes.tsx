"use client";

import { memo } from "react";
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import type {
  AgentNodeData,
  BranchHeaderNodeData,
} from "@/lib/graph-layout";
import type { NodeRunStatus } from "@/types/control-tower";

function statusMeta(status: NodeRunStatus): {
  barClass: string;
  borderClass: string;
  badgeText: string;
  badgeClass: string;
  bgClass: string;
} {
  switch (status) {
    case "running":
      return {
        barClass: "bg-accent",
        borderClass: "border-accent",
        badgeText: "RUN",
        badgeClass: "text-ink",
        bgClass: "bg-paper-2",
      };
    case "completed":
      return {
        barClass: "bg-success",
        borderClass: "border-success/70",
        badgeText: "OK",
        badgeClass: "text-success",
        bgClass: "bg-paper-2",
      };
    case "cached":
      return {
        barClass: "bg-accent-2",
        borderClass: "border-accent-2",
        badgeText: "CACHED",
        badgeClass: "text-accent-2",
        bgClass: "bg-accent-2-soft/75",
      };
    case "skipped":
      return {
        barClass: "bg-muted-2",
        borderClass: "border-rule-2 border-dashed",
        badgeText: "SKIP",
        badgeClass: "text-muted",
        bgClass: "bg-paper-3",
      };
    case "interrupted":
      return {
        barClass: "bg-warn",
        borderClass: "border-warn",
        badgeText: "HOLD",
        badgeClass: "text-warn",
        bgClass: "bg-warn-soft/80",
      };
    case "failed":
      return {
        barClass: "bg-error",
        borderClass: "border-error",
        badgeText: "ERR",
        badgeClass: "text-error",
        bgClass: "bg-error-soft/85",
      };
    default:
      return {
        barClass: "bg-rule-2",
        borderClass: "border-rule-2",
        badgeText: "IDLE",
        badgeClass: "text-muted-2",
        bgClass: "bg-paper-3",
      };
  }
}

export type AgentFlowNode = Node<AgentNodeData, "agentNode">;
export type BranchHeaderFlowNode = Node<BranchHeaderNodeData, "branchHeaderNode">;

function AgentNodeComponent({ data }: NodeProps<AgentFlowNode>) {
  const meta = statusMeta(data.status);
  const opacityClass = data.isActiveBranch
    ? "opacity-100"
    : "opacity-55 hover:opacity-85";
  const selectedRing = data.isSelected
    ? "outline outline-1 outline-offset-1 outline-focus"
    : "";
  const frostedClass = data.cachedCheckpointBanner ? "backdrop-blur-md" : "";

  return (
    <div
      data-node-id={data.nodeId}
      data-branch-id={data.branchId}
      data-status={data.status}
      className={`relative w-[204px] border text-left transition-colors duration-micro ease-ct-out cursor-pointer ${meta.borderClass} ${meta.bgClass} ${opacityClass} ${selectedRing} ${frostedClass}`}
    >
      {/* Left 2px status rail */}
      <span
        className={`absolute inset-y-0 left-0 w-[2px] ${meta.barClass}`}
        aria-hidden="true"
      />

      {/* Frosted checkpoint badge strictly for cached SQL/RAG nodes on forks */}
      {data.cachedCheckpointBanner ? (
        <div className="border-b border-accent-2/60 bg-accent-2-soft/90 px-xs py-[2px] pl-[10px]">
          <span className="ct-measure block text-[9px] font-medium tracking-[0.04em] text-accent-2 uppercase truncate">
            {data.cachedCheckpointBanner}
          </span>
        </div>
      ) : null}

      <div className="px-xs py-[6px] pl-[10px] flex flex-col gap-[3px]">
        <div className="flex items-center justify-between gap-2xs">
          <span className="text-[11px] font-medium text-ink leading-tight truncate">
            {data.label}
          </span>
          <span
            className={`ct-measure text-[9px] font-medium shrink-0 ${meta.badgeClass}`}
          >
            {meta.badgeText}
          </span>
        </div>

        <div className="flex items-center justify-between gap-2xs">
          <span className="ct-measure text-[9px] text-muted truncate">
            {data.isCheckpointAnchor ? "checkpoint anchor" : data.sublabel}
          </span>
          <div className="flex items-center gap-[4px] shrink-0">
            {data.tokenBadge ? (
              <span className="ct-measure border border-rule-2 bg-paper-3 px-[4px] py-0 text-[9px] text-muted leading-[14px]">
                {data.tokenBadge}
              </span>
            ) : null}
            <span
              className={`ct-measure border px-[4px] py-0 text-[9px] leading-[14px] ${
                data.cached
                  ? "border-accent-2/60 bg-accent-2-soft text-accent-2"
                  : "border-rule-2 bg-paper-3 text-ink-2"
              }`}
            >
              {data.durationBadge}
            </span>
          </div>
        </div>
      </div>

      {/* Structural flow handles */}
      <Handle
        type="target"
        position={Position.Top}
        className="!w-[5px] !h-[5px] !rounded-none !border-rule-2 !bg-paper"
      />
      <Handle
        type="source"
        position={Position.Bottom}
        className="!w-[5px] !h-[5px] !rounded-none !border-rule-2 !bg-paper"
      />
      {/* Closed-loop MILP <-> Waiver Arbitrage handles */}
      <Handle
        id="right-source"
        type="source"
        position={Position.Right}
        className="!w-[5px] !h-[5px] !rounded-none !border-success !bg-paper"
      />
      <Handle
        id="right-target"
        type="target"
        position={Position.Right}
        className="!w-[5px] !h-[5px] !rounded-none !border-success !bg-paper"
      />
    </div>
  );
}

function BranchHeaderComponent({ data }: NodeProps<BranchHeaderFlowNode>) {
  const isFork = data.branchId !== "v1";
  const borderClass = data.isActiveBranch
    ? isFork
      ? "border-accent-2 bg-accent-2-soft"
      : "border-accent bg-paper-2"
    : "border-rule-2 bg-paper-3 opacity-75 hover:opacity-100";

  const statusColor =
    data.status === "failed"
      ? "text-error"
      : data.status === "interrupted"
        ? "text-warn"
        : data.status === "completed"
          ? "text-success"
          : data.status === "running"
            ? "text-ink"
            : "text-muted";

  return (
    <div
      data-branch-header={data.branchId}
      data-active={data.isActiveBranch ? "true" : "false"}
      className={`relative w-[204px] border px-xs py-[6px] cursor-pointer transition-colors duration-micro ease-ct-out ${borderClass}`}
    >
      <div className="flex items-center justify-between gap-2xs">
        <div className="flex items-center gap-[5px] min-w-0">
          <span
            className={`ct-measure text-[10px] font-medium ${
              isFork ? "text-accent-2" : "text-ink"
            }`}
          >
            {isFork ? "├─" : "●"} {data.branchId}
          </span>
          {data.parentBranchId ? (
            <span className="ct-measure text-[9px] text-muted-2 truncate">
              from {data.parentBranchId}
            </span>
          ) : null}
        </div>
        <span className={`ct-measure text-[9px] uppercase ${statusColor}`}>
          {data.status}
        </span>
      </div>

      <div className="mt-[3px] flex items-center justify-between gap-2xs text-[9px]">
        <span className="ct-measure text-muted truncate">
          {data.branchKind === "baseline"
            ? "baseline"
            : data.branchKind === "unlock_move"
              ? "unlock move"
              : "nl constraint"}
        </span>
        <div className="flex items-center gap-[4px] shrink-0">
          {data.costDelta ? (
            <span
              className={`ct-measure ${
                data.costDelta.startsWith("-") ? "text-success" : "text-warn"
              }`}
            >
              {data.costDelta}
            </span>
          ) : null}
          <span className="ct-measure text-ink-2">
            {data.totalDurationBadge}
          </span>
        </div>
      </div>

      {data.zeroRecompute && isFork ? (
        <div className="mt-[3px] pt-[2px] border-t border-accent-2/35">
          <span className="ct-measure text-[8.5px] text-accent-2">
            0 ms · 0 SQL / 0 RAG recalls
          </span>
        </div>
      ) : null}

      <Handle
        type="target"
        position={Position.Top}
        className="!w-[5px] !h-[5px] !rounded-none !border-accent-2 !bg-paper"
      />
      <Handle
        type="source"
        position={Position.Bottom}
        className="!w-[5px] !h-[5px] !rounded-none !border-rule-2 !bg-paper"
      />
    </div>
  );
}

export const AgentNodeCard = memo(AgentNodeComponent);
export const BranchHeaderCard = memo(BranchHeaderComponent);

export const AGENT_GRAPH_NODE_TYPES = {
  agentNode: AgentNodeCard,
  branchHeaderNode: BranchHeaderCard,
} as const;
