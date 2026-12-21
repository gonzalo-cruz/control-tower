"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import {
  GRAPH_PIPELINE_NODES,
  type GraphNodeId,
  type InspectorTab,
} from "@/types/control-tower";
import {
  CACHED_CHECKPOINT_LABEL,
  DEFAULT_BRANCH_ID,
  FROZEN_CHECKPOINT_NODES,
  formatCostDelta,
  formatDurationBadge,
  formatTokenBadge,
  getActiveBranch,
  getBranchTotalDurationMs,
  getBranchTotalTokens,
  type BranchGraphState,
  type GraphStoreState,
} from "@/lib/graph-state";
import {
  buildGitBranchFlowLayout,
  type FlowNodeData,
  type SelectedNodeRef,
} from "@/lib/graph-layout";
import { AGENT_GRAPH_NODE_TYPES } from "@/components/graph/AgentFlowNodes";
import { CtButton } from "@/components/ui/Primitives";

export interface AgentGraphPanelProps {
  graphStore: GraphStoreState;
  onSelectBranch: (branchId: string) => void;
  onJumpToTab?: (tab: InspectorTab) => void;
}

const NODE_META = new Map(GRAPH_PIPELINE_NODES.map((n) => [n.id, n]));
const SHARED_PREFIX_NODE_SET: ReadonlySet<GraphNodeId> = new Set(
  FROZEN_CHECKPOINT_NODES,
);

function statusTextClass(status: string): string {
  switch (status) {
    case "completed":
      return "text-success";
    case "cached":
      return "text-accent-2";
    case "running":
      return "text-ink";
    case "interrupted":
      return "text-warn";
    case "failed":
      return "text-error";
    default:
      return "text-muted";
  }
}

function targetTabForNode(nodeId: GraphNodeId): InspectorTab | null {
  switch (nodeId) {
    case "contracts_rag_agent":
    case "impact_sql_agent":
      return "forensics";
    case "optimizer":
    case "waiver_arbitrage":
      return "pareto";
    case "dry_run_diff":
    case "hitl_approval":
    case "erp_executor":
      return "commit";
    default:
      return null;
  }
}

function shortId(raw: string | null): string {
  if (!raw) {
    return "—";
  }
  return raw.length > 14 ? `${raw.slice(0, 6)}…${raw.slice(-5)}` : raw;
}

interface FlowCanvasInnerProps {
  nodes: Node<FlowNodeData>[];
  edges: Edge[];
  branchCount: number;
  activeBranchId: string;
  expanded: boolean;
  onNodeClick: (_event: React.MouseEvent, node: Node<FlowNodeData>) => void;
}

function FlowCanvasInner({
  nodes,
  edges,
  branchCount,
  activeBranchId,
  expanded,
  onNodeClick,
}: FlowCanvasInnerProps) {
  const { fitView } = useReactFlow();

  useEffect(() => {
    const reducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const timer = window.setTimeout(() => {
      void fitView({
        padding: expanded ? 0.14 : 0.08,
        duration: reducedMotion ? 0 : 220,
        minZoom: 0.25,
        maxZoom: expanded ? 1.15 : 0.92,
      });
    }, 30);
    return () => window.clearTimeout(timer);
  }, [activeBranchId, branchCount, expanded, fitView]);

  return (
    <ReactFlow
      className="ct-flow bg-paper-3"
      nodes={nodes}
      edges={edges}
      nodeTypes={AGENT_GRAPH_NODE_TYPES}
      onNodeClick={onNodeClick}
      fitView
      fitViewOptions={{
        padding: expanded ? 0.14 : 0.08,
        minZoom: 0.25,
        maxZoom: expanded ? 1.15 : 0.92,
      }}
      minZoom={0.2}
      maxZoom={1.6}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable
      proOptions={{ hideAttribution: true }}
    >
      <Background
        variant={BackgroundVariant.Dots}
        gap={18}
        size={1}
        color="var(--color-rule)"
      />
      <Controls
        showInteractive={false}
        position="bottom-left"
      />
      {expanded ? (
        <MiniMap
          position="bottom-right"
          pannable
          zoomable
          nodeColor={(node) => {
            const data = node.data as FlowNodeData | undefined;
            if (!data) {
              return "var(--color-rule-2)";
            }
            if (data.kind === "branchHeader") {
              return data.isActiveBranch
                ? "var(--color-accent-2)"
                : "var(--color-rule-2)";
            }
            switch (data.status) {
              case "cached":
                return "var(--color-accent-2)";
              case "completed":
                return "var(--color-success)";
              case "running":
                return "var(--color-accent)";
              case "interrupted":
                return "var(--color-warn)";
              case "failed":
                return "var(--color-error)";
              default:
                return "var(--color-rule-2)";
            }
          }}
          maskColor="color-mix(in oklab, var(--color-paper-3) 72%, transparent)"
        />
      ) : null}
    </ReactFlow>
  );
}

interface NodeInspectorProps {
  branch: BranchGraphState;
  nodeId: GraphNodeId;
  onClose: () => void;
  onJumpToTab?: (tab: InspectorTab) => void;
}

function NodeInspector({
  branch,
  nodeId,
  onClose,
  onJumpToTab,
}: NodeInspectorProps) {
  const meta = NODE_META.get(nodeId);
  const exec = branch.nodes[nodeId];
  const jumpTab = targetTabForNode(nodeId);
  const tokenBadge = formatTokenBadge(exec.totalTokens, exec.cached);

  return (
    <section
      aria-label={`Node inspector for ${meta?.label ?? nodeId}`}
      className="border border-rule-2 bg-paper-2 p-sm flex flex-col gap-xs"
    >
      <div className="flex items-start justify-between gap-sm">
        <div className="min-w-0">
          <div className="flex items-center gap-xs flex-wrap">
            <h3 className="text-xs font-medium text-ink">
              {meta?.label ?? nodeId}
            </h3>
            <span className={`ct-measure text-[10px] uppercase ${statusTextClass(exec.status)}`}>
              {exec.status}
            </span>
            <span className="ct-measure text-[10px] text-accent-2">
              {branch.branchId}
            </span>
          </div>
          <p className="ct-measure text-[10px] text-muted mt-[2px]">
            {nodeId}
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="ct-measure text-[10px] text-muted hover:text-ink border border-rule px-[6px] py-[2px] cursor-pointer"
        >
          Close
        </button>
      </div>

      {exec.cached ? (
        <div className="border border-accent-2 bg-accent-2-soft/80 backdrop-blur-md px-xs py-[5px] flex items-center justify-between gap-xs">
          <span className="ct-measure text-[10px] font-medium text-accent-2">
            {CACHED_CHECKPOINT_LABEL}
          </span>
          {exec.originalDurationMs !== null ? (
            <span className="ct-measure text-[10px] text-muted">
              saved {formatDurationBadge(exec.originalDurationMs, false)}
            </span>
          ) : null}
        </div>
      ) : null}

      <dl className="grid grid-cols-2 gap-x-sm gap-y-[6px] border-t border-rule pt-xs text-[11px]">
        <div>
          <dt className="text-[10px] text-muted">Latency</dt>
          <dd className="ct-measure text-ink">
            {formatDurationBadge(exec.durationMs, exec.cached)}
          </dd>
        </div>
        <div>
          <dt className="text-[10px] text-muted">Tokens</dt>
          <dd className="ct-measure text-ink">
            {tokenBadge
              ? exec.promptTokens !== null || exec.completionTokens !== null
                ? `${tokenBadge} (${exec.promptTokens ?? 0}p/${exec.completionTokens ?? 0}c)`
                : tokenBadge
              : "deterministic / n/a"}
          </dd>
        </div>
        <div>
          <dt className="text-[10px] text-muted">Checkpoint</dt>
          <dd className="ct-measure text-ink-2">
            {branch.forkCheckpointId
              ? `${shortId(branch.sourceCheckpointId)} → ${shortId(branch.forkCheckpointId)}`
              : "baseline"}
          </dd>
        </div>
        <div>
          <dt className="text-[10px] text-muted">Branch counts</dt>
          <dd className="ct-measure text-ink-2">
            {nodeId === "contracts_rag_agent"
              ? `${branch.contradictions.length} contradictions`
              : nodeId === "optimizer"
                ? `${branch.paretoPoints.length} pareto plans`
                : nodeId === "waiver_arbitrage"
                  ? `${branch.unlockMoves.length} unlock moves`
                  : `${branch.eventCount} branch ev`}
          </dd>
        </div>
      </dl>

      {exec.outputKeys.length > 0 ? (
        <div className="border-t border-rule pt-xs">
          <p className="text-[10px] text-muted mb-[4px]">
            Emitted state keys ({exec.outputKeys.length})
          </p>
          <div className="flex flex-wrap gap-[4px]">
            {exec.outputKeys.map((key) => (
              <span
                key={key}
                className="ct-measure text-[9.5px] text-ink-2 border border-rule-2 bg-paper-3 px-[5px] py-[1px]"
              >
                {key}
              </span>
            ))}
          </div>
        </div>
      ) : null}

      {exec.summary ? (
        <p className="text-[11px] text-ink-2 border-t border-rule pt-xs">
          {exec.summary}
        </p>
      ) : null}

      {jumpTab && onJumpToTab ? (
        <div className="flex justify-end border-t border-rule pt-xs">
          <CtButton variant="ghost" onClick={() => onJumpToTab(jumpTab)}>
            Open {jumpTab} tab
          </CtButton>
        </div>
      ) : null}
    </section>
  );
}

/**
 * Interactive React Flow Git-style multi-branch execution tree (`v1 -> fork-1 -> fork-2`).
 * Synchronized 1:1 with the typed SSE stream, carrying frosted `0 ms · CACHED CHECKPOINT`
 * badges on reused SQL/RAG nodes, latency/token badges, click-to-inspect node panel,
 * smooth branch switching, and an expandable fullscreen modal.
 */
export function AgentGraphPanel({
  graphStore,
  onSelectBranch,
  onJumpToTab,
}: AgentGraphPanelProps) {
  const [selectedNode, setSelectedNode] = useState<SelectedNodeRef | null>(null);
  const [expanded, setExpanded] = useState(false);

  const activeBranch = getActiveBranch(graphStore);
  const baselineBranch = graphStore.branches[DEFAULT_BRANCH_ID];
  const isFork = activeBranch.branchId !== DEFAULT_BRANCH_ID;

  /* Shared prefix nodes exist once in the canvas, so keep them aligned to the active branch. */
  const effectiveSelectedNode = useMemo<SelectedNodeRef | null>(() => {
    if (!selectedNode) {
      return null;
    }
    if (SHARED_PREFIX_NODE_SET.has(selectedNode.nodeId)) {
      return {
        branchId: graphStore.activeBranchId,
        nodeId: selectedNode.nodeId,
      };
    }
    if (!graphStore.branches[selectedNode.branchId]) {
      return null;
    }
    return selectedNode;
  }, [graphStore.activeBranchId, graphStore.branches, selectedNode]);

  useEffect(() => {
    if (!expanded) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setExpanded(false);
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [expanded]);

  const layout = useMemo(
    () => buildGitBranchFlowLayout(graphStore, effectiveSelectedNode),
    [graphStore, effectiveSelectedNode],
  );

  const activeTotalMs = useMemo(
    () => getBranchTotalDurationMs(activeBranch),
    [activeBranch],
  );
  const activeTotalTokens = useMemo(
    () => getBranchTotalTokens(activeBranch),
    [activeBranch],
  );

  const handleNodeClick = useCallback(
    (_event: React.MouseEvent, node: Node<FlowNodeData>) => {
      const data = node.data;
      if (data.kind === "branchHeader") {
        onSelectBranch(data.branchId);
        return;
      }
      if (!data.isActiveBranch && data.branchId !== graphStore.activeBranchId) {
        onSelectBranch(data.branchId);
      }
      setSelectedNode({ branchId: data.branchId, nodeId: data.nodeId });
    },
    [graphStore.activeBranchId, onSelectBranch],
  );

  const inspectedBranch =
    effectiveSelectedNode && graphStore.branches[effectiveSelectedNode.branchId]
      ? graphStore.branches[effectiveSelectedNode.branchId]!
      : activeBranch;

  const branchStrip = (
    <div
      role="tablist"
      aria-label="Git-style execution branches"
      className="flex flex-wrap items-center gap-[6px]"
    >
      {graphStore.branchOrder.map((branchId) => {
        const branch = graphStore.branches[branchId];
        if (!branch) {
          return null;
        }
        const isActive = branchId === graphStore.activeBranchId;
        const branchIsFork = branchId !== DEFAULT_BRANCH_ID;
        const costDelta = branchIsFork
          ? formatCostDelta(
              branch.totalCostEur,
              baselineBranch?.totalCostEur ?? null,
            )
          : null;
        return (
          <button
            key={branchId}
            type="button"
            role="tab"
            aria-selected={isActive}
            onClick={() => onSelectBranch(branchId)}
            className={`flex items-center gap-[6px] border px-xs py-[4px] text-[11px] transition-colors duration-micro ease-ct-out cursor-pointer ${
              isActive
                ? branchIsFork
                  ? "border-accent-2 bg-accent-2-soft text-ink"
                  : "border-accent bg-paper-2 text-ink"
                : "border-rule-2 bg-paper-3 text-muted hover:text-ink hover:bg-paper-2"
            }`}
          >
            <span className={`ct-measure font-medium ${branchIsFork ? "text-accent-2" : "text-ink"}`}>
              {branchIsFork ? "├─" : "●"} {branchId}
            </span>
            {branchIsFork ? (
              <span className="ct-measure text-[9px] text-accent-2 border border-accent-2/50 px-[3px] leading-[13px]">
                0ms
              </span>
            ) : null}
            {costDelta ? (
              <span
                className={`ct-measure text-[9.5px] ${
                  costDelta.startsWith("-") ? "text-success" : "text-warn"
                }`}
              >
                {costDelta}
              </span>
            ) : null}
          </button>
        );
      })}
    </div>
  );

  const cachedBanner = isFork ? (
    <div
      data-testid="cached-checkpoint-banner"
      className="border border-accent-2 bg-accent-2-soft/85 backdrop-blur-md px-sm py-[6px] flex flex-wrap items-center justify-between gap-xs"
    >
      <div className="flex items-center gap-xs min-w-0">
        <span className="ct-measure text-[10px] font-medium text-accent-2 tracking-[0.03em]">
          {CACHED_CHECKPOINT_LABEL}
        </span>
        <span className="ct-measure text-[10px] text-ink-2">
          SQL/RAG reused · 0 re-executions
        </span>
      </div>
      <span className="ct-measure text-[10px] text-muted">
        from {activeBranch.parentBranchId ?? DEFAULT_BRANCH_ID} ·{" "}
        {shortId(activeBranch.sourceCheckpointId)}
      </span>
    </div>
  ) : null;

  return (
    <div id="agent-graph-slot" className="p-md flex flex-col gap-sm">
      {/* Header + Expand button */}
      <div className="flex items-start justify-between gap-sm">
        <div className="min-w-0">
          <p className="text-xs font-medium text-ink">
            Branch tree & execution graph
          </p>
          <p className="text-xs text-muted">
            Click a node to inspect telemetry · click a lane to switch branch
          </p>
        </div>
        <div className="flex items-center gap-xs shrink-0">
          <span className="ct-measure text-[10px] text-muted">
            {activeTotalMs > 0 ? formatDurationBadge(activeTotalMs, false) : "—"}
            {activeTotalTokens !== null
              ? ` · ${formatTokenBadge(activeTotalTokens, false)}`
              : ""}
          </span>
          <CtButton
            variant="default"
            onClick={() => setExpanded(true)}
            aria-label="Expand multi-branch graph tree"
          >
            Expand
          </CtButton>
        </div>
      </div>

      {/* Git-style Branch Switcher */}
      {branchStrip}

      {/* Frosted zero-recompute proof banner when viewing a fork */}
      {cachedBanner}

      {/* Inline React Flow interactive canvas */}
      <div className="border border-rule bg-paper-3 h-[356px] xl:h-[392px] w-full relative overflow-hidden">
        <ReactFlowProvider>
          <FlowCanvasInner
            nodes={layout.nodes as Node<FlowNodeData>[]}
            edges={layout.edges as Edge[]}
            branchCount={graphStore.branchOrder.length}
            activeBranchId={graphStore.activeBranchId}
            expanded={false}
            onNodeClick={handleNodeClick}
          />
        </ReactFlowProvider>
      </div>

      {/* Click-to-inspect Node Drawer */}
      {effectiveSelectedNode ? (
        <NodeInspector
          branch={inspectedBranch}
          nodeId={effectiveSelectedNode.nodeId}
          onClose={() => setSelectedNode(null)}
          onJumpToTab={onJumpToTab}
        />
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-xs text-[11px] text-muted">
          <span className="ct-measure">
            {activeBranch.branchId} · {activeBranch.eventCount} ev ·{" "}
            {graphStore.branchOrder.length} branch
            {graphStore.branchOrder.length === 1 ? "" : "es"}
          </span>
          <span className="ct-measure text-success">
            Dashed green: MILP waiver ROI loop
          </span>
        </div>
      )}

      {/* Expandable Fullscreen Multi-Branch Git Tree Modal */}
      {expanded ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Expanded React Flow Git branch tree"
          className="fixed inset-0 z-[400] bg-paper-3/88 backdrop-blur-sm p-md flex items-center justify-center"
        >
          <div className="ct-ticks w-full max-w-[1440px] h-[88vh] bg-paper border border-rule-2 flex flex-col overflow-hidden">
            <div className="px-md py-sm border-b border-rule bg-paper-2 flex flex-wrap items-center justify-between gap-sm shrink-0">
              <div className="flex flex-col gap-[2px]">
                <h2 className="text-sm font-medium text-ink">
                  Execution Graph & Git-Style Branch Tree
                </h2>
                <p className="ct-measure text-[11px] text-muted">
                  thread: {graphStore.threadId ?? "not started"} ·{" "}
                  {graphStore.branchOrder.length} branch
                  {graphStore.branchOrder.length === 1 ? "" : "es"} ·{" "}
                  {graphStore.totalEventCount} total SSE events
                </p>
              </div>
              <div className="flex items-center gap-sm">
                {branchStrip}
                <CtButton variant="default" onClick={() => setExpanded(false)}>
                  Close (Esc)
                </CtButton>
              </div>
            </div>

            {cachedBanner ? (
              <div className="px-md pt-xs shrink-0">{cachedBanner}</div>
            ) : null}

            <div className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_320px]">
              <div className="relative min-h-0 h-full border-b lg:border-b-0 lg:border-r border-rule">
                <ReactFlowProvider>
                  <FlowCanvasInner
                    nodes={layout.nodes as Node<FlowNodeData>[]}
                    edges={layout.edges as Edge[]}
                    branchCount={graphStore.branchOrder.length}
                    activeBranchId={graphStore.activeBranchId}
                    expanded
                    onNodeClick={handleNodeClick}
                  />
                </ReactFlowProvider>
              </div>
              <aside className="p-md overflow-y-auto bg-paper flex flex-col gap-sm">
                {effectiveSelectedNode ? (
                  <NodeInspector
                    branch={inspectedBranch}
                    nodeId={effectiveSelectedNode.nodeId}
                    onClose={() => setSelectedNode(null)}
                    onJumpToTab={(tab) => {
                      setExpanded(false);
                      onJumpToTab?.(tab);
                    }}
                  />
                ) : (
                  <div className="border border-rule bg-paper-2 p-sm flex flex-col gap-xs">
                    <p className="text-xs font-medium text-ink">
                      Select any node to inspect
                    </p>
                    <p className="text-[11px] text-muted">
                      Click any node across v1, fork-1, or fork-2 to inspect
                      latency, tokens, emitted state keys, and checkpoint reuse
                      proof.
                    </p>
                  </div>
                )}

                <div className="border-t border-rule pt-sm flex flex-col gap-2xs text-[11px]">
                  <p className="text-[10px] text-muted uppercase tracking-[0.04em]">
                    Branch lineage
                  </p>
                  {graphStore.branchOrder.map((bid) => {
                    const b = graphStore.branches[bid];
                    if (!b) {
                      return null;
                    }
                    const active = bid === graphStore.activeBranchId;
                    return (
                      <button
                        key={bid}
                        type="button"
                        onClick={() => onSelectBranch(bid)}
                        className={`text-left border px-xs py-[5px] flex items-center justify-between gap-xs cursor-pointer ${
                          active
                            ? "border-accent-2 bg-accent-2-soft text-ink"
                            : "border-rule bg-paper-3 text-muted hover:text-ink"
                        }`}
                      >
                        <span className="ct-measure text-[11px]">
                          {bid !== DEFAULT_BRANCH_ID ? "├─ " : "● "}
                          {bid}
                        </span>
                        <span className="ct-measure text-[10px]">
                          {b.status}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </aside>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
