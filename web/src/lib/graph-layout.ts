import {
  GRAPH_PIPELINE_NODES,
  type BranchKind,
  type GraphNodeId,
  type NodeRunStatus,
} from "@/types/control-tower";
import {
  CACHED_BADGE_TARGET_NODES,
  CACHED_CHECKPOINT_LABEL,
  DEFAULT_BRANCH_ID,
  DOWNSTREAM_EXECUTION_NODES,
  formatCostDelta,
  formatDurationBadge,
  formatTokenBadge,
  type BranchGraphState,
  type GraphStoreState,
} from "@/lib/graph-state";

export interface AgentNodeData extends Record<string, unknown> {
  kind: "agent";
  branchId: string;
  nodeId: GraphNodeId;
  label: string;
  sublabel: string;
  status: NodeRunStatus;
  durationBadge: string;
  tokenBadge: string | null;
  cached: boolean;
  cachedCheckpointBanner: string | null;
  isCheckpointAnchor: boolean;
  isActiveBranch: boolean;
  isSelected: boolean;
  isSharedPrefix: boolean;
}

export interface BranchHeaderNodeData extends Record<string, unknown> {
  kind: "branchHeader";
  branchId: string;
  parentBranchId: string | null;
  branchKind: BranchKind;
  forkReason: string | null;
  status: BranchGraphState["status"];
  planStatus: string | null;
  costDelta: string | null;
  totalDurationBadge: string;
  zeroRecompute: boolean;
  isActiveBranch: boolean;
}

export type FlowNodeData = AgentNodeData | BranchHeaderNodeData;

export interface LayoutNode {
  id: string;
  type: "agentNode" | "branchHeaderNode";
  position: { x: number; y: number };
  data: FlowNodeData;
  draggable: boolean;
  selectable: boolean;
}

export interface LayoutEdge {
  id: string;
  source: string;
  target: string;
  sourceHandle?: string;
  targetHandle?: string;
  type: "smoothstep" | "default";
  animated?: boolean;
  label?: string;
  style?: Record<string, string | number>;
  labelStyle?: Record<string, string | number>;
  labelBgStyle?: Record<string, string | number>;
  labelBgPadding?: [number, number];
}

export interface SelectedNodeRef {
  branchId: string;
  nodeId: GraphNodeId;
}

const NODE_META = new Map(GRAPH_PIPELINE_NODES.map((item) => [item.id, item]));

const NODE_WIDTH = 204;
const NODE_HEIGHT = 64;
const SHARED_GAP_X = 28;
const LANE_GAP_X = 52;
const LANE_STEP_X = NODE_WIDTH + LANE_GAP_X;
const ROW_STEP_Y = 92;

function edgeColorForStatus(
  status: NodeRunStatus | undefined,
  isActiveBranch: boolean,
): string {
  if (!isActiveBranch) {
    return "var(--color-rule)";
  }
  switch (status) {
    case "cached":
      return "var(--color-accent-2)";
    case "running":
      return "var(--color-accent)";
    case "completed":
      return "var(--color-success)";
    case "interrupted":
      return "var(--color-warn)";
    case "failed":
      return "var(--color-error)";
    default:
      return "var(--color-rule-2)";
  }
}

function makeAgentNodeData(params: {
  branch: BranchGraphState;
  nodeId: GraphNodeId;
  isActiveBranch: boolean;
  isSelected: boolean;
  isSharedPrefix: boolean;
  forceCachedBadge: boolean;
}): AgentNodeData {
  const meta = NODE_META.get(params.nodeId);
  const exec = params.branch.nodes[params.nodeId];
  const cached = params.forceCachedBadge || Boolean(exec?.cached);
  const showFrozenBanner =
    cached && CACHED_BADGE_TARGET_NODES.has(params.nodeId);
  return {
    kind: "agent",
    branchId: params.branch.branchId,
    nodeId: params.nodeId,
    label: meta?.label ?? params.nodeId,
    sublabel: meta?.sublabel ?? "",
    status: cached ? "cached" : (exec?.status ?? "pending"),
    durationBadge: formatDurationBadge(exec?.durationMs ?? null, cached),
    tokenBadge: formatTokenBadge(exec?.totalTokens ?? null, cached),
    cached,
    cachedCheckpointBanner: showFrozenBanner ? CACHED_CHECKPOINT_LABEL : null,
    isCheckpointAnchor: params.nodeId === "evidence_join",
    isActiveBranch: params.isActiveBranch,
    isSelected: params.isSelected,
    isSharedPrefix: params.isSharedPrefix,
  };
}

/**
 * Compute deterministic React Flow nodes and edges for the Git-style multi-branch
 * execution tree (`v1 -> fork-1 -> fork-2`).
 *
 * Pure function (zero React/DOM dependencies) so layout invariants can be tested
 * directly under Node's built-in test runner.
 */
export function buildGitBranchFlowLayout(
  store: GraphStoreState,
  selectedNode: SelectedNodeRef | null,
): { nodes: LayoutNode[]; edges: LayoutEdge[] } {
  const nodes: LayoutNode[] = [];
  const edges: LayoutEdge[] = [];

  const branchIds =
    store.branchOrder.length > 0 ? store.branchOrder : [DEFAULT_BRANCH_ID];
  const activeBranch =
    store.branches[store.activeBranchId] ?? store.branches[DEFAULT_BRANCH_ID];
  const baselineBranch = store.branches[DEFAULT_BRANCH_ID];
  const isMultiBranch = branchIds.length > 1;
  const activeIsFork = store.activeBranchId !== DEFAULT_BRANCH_ID;

  const totalWidth =
    branchIds.length * NODE_WIDTH + Math.max(0, branchIds.length - 1) * LANE_GAP_X;
  const centerX = totalWidth / 2 - NODE_WIDTH / 2;

  /* --- Shared frozen prefix (intake -> [impact_sql, contracts_rag] -> evidence_join) --- */
  const prefixBranch = activeBranch ?? baselineBranch;
  if (prefixBranch) {
    const parallelOffset = NODE_WIDTH / 2 + SHARED_GAP_X / 2;

    const addSharedNode = (nodeId: GraphNodeId, x: number, y: number) => {
      const id = `shared:${nodeId}`;
      const isSelected =
        selectedNode?.nodeId === nodeId &&
        selectedNode.branchId === prefixBranch.branchId;
      nodes.push({
        id,
        type: "agentNode",
        position: { x, y },
        data: makeAgentNodeData({
          branch: prefixBranch,
          nodeId,
          isActiveBranch: true,
          isSelected,
          isSharedPrefix: true,
          forceCachedBadge: activeIsFork,
        }),
        draggable: false,
        selectable: true,
      });
      return id;
    };

    const intakeId = addSharedNode("intake", centerX, 0);
    const sqlId = addSharedNode(
      "impact_sql_agent",
      centerX - parallelOffset,
      ROW_STEP_Y,
    );
    const ragId = addSharedNode(
      "contracts_rag_agent",
      centerX + parallelOffset,
      ROW_STEP_Y,
    );
    const joinId = addSharedNode("evidence_join", centerX, ROW_STEP_Y * 2);

    const sqlCached = activeIsFork || prefixBranch.nodes.impact_sql_agent.cached;
    const ragCached =
      activeIsFork || prefixBranch.nodes.contracts_rag_agent.cached;

    edges.push(
      {
        id: "e:intake->sql",
        source: intakeId,
        target: sqlId,
        type: "smoothstep",
        animated: prefixBranch.nodes.impact_sql_agent.status === "running",
        style: {
          stroke: edgeColorForStatus(
            sqlCached ? "cached" : prefixBranch.nodes.impact_sql_agent.status,
            true,
          ),
          strokeWidth: 1.4,
        },
      },
      {
        id: "e:intake->rag",
        source: intakeId,
        target: ragId,
        type: "smoothstep",
        animated: prefixBranch.nodes.contracts_rag_agent.status === "running",
        style: {
          stroke: edgeColorForStatus(
            ragCached ? "cached" : prefixBranch.nodes.contracts_rag_agent.status,
            true,
          ),
          strokeWidth: 1.4,
        },
      },
      {
        id: "e:sql->join",
        source: sqlId,
        target: joinId,
        type: "smoothstep",
        style: {
          stroke: edgeColorForStatus(
            sqlCached ? "cached" : prefixBranch.nodes.impact_sql_agent.status,
            true,
          ),
          strokeWidth: sqlCached ? 1.8 : 1.4,
          ...(sqlCached ? { strokeDasharray: "4 3" } : {}),
        },
      },
      {
        id: "e:rag->join",
        source: ragId,
        target: joinId,
        type: "smoothstep",
        style: {
          stroke: edgeColorForStatus(
            ragCached ? "cached" : prefixBranch.nodes.contracts_rag_agent.status,
            true,
          ),
          strokeWidth: ragCached ? 1.8 : 1.4,
          ...(ragCached ? { strokeDasharray: "4 3" } : {}),
        },
      },
    );

    /* --- Per-branch Git lanes fanning out from evidence_join --- */
    const laneHeaderY = ROW_STEP_Y * 3;
    const laneStartY = isMultiBranch ? laneHeaderY + 74 : ROW_STEP_Y * 3;

    branchIds.forEach((branchId, laneIndex) => {
      const branch = store.branches[branchId];
      if (!branch) {
        return;
      }
      const laneX = laneIndex * LANE_STEP_X;
      const isActive = branchId === store.activeBranchId;
      const isFork = branchId !== DEFAULT_BRANCH_ID;
      let laneEntryId = joinId;

      if (isMultiBranch) {
        const headerId = `branch:${branchId}`;
        const branchTotalMs = Object.values(branch.nodes).reduce(
          (acc, n) => (!n.cached && n.durationMs !== null ? acc + n.durationMs : acc),
          0,
        );
        nodes.push({
          id: headerId,
          type: "branchHeaderNode",
          position: { x: laneX, y: laneHeaderY },
          data: {
            kind: "branchHeader",
            branchId,
            parentBranchId: branch.parentBranchId,
            branchKind: branch.branchKind,
            forkReason: branch.forkReason,
            status: branch.status,
            planStatus: branch.planStatus,
            costDelta:
              isFork
                ? formatCostDelta(
                    branch.totalCostEur,
                    baselineBranch?.totalCostEur ?? null,
                  )
                : null,
            totalDurationBadge:
              branchTotalMs > 0
                ? formatDurationBadge(branchTotalMs, false)
                : isFork
                  ? "forked"
                  : "base",
            zeroRecompute: branch.zeroRecompute,
            isActiveBranch: isActive,
          },
          draggable: false,
          selectable: false,
        });

        edges.push({
          id: `e:join->branch:${branchId}`,
          source: joinId,
          target: headerId,
          type: "smoothstep",
          animated: isActive && branch.status === "running",
          label: isFork ? "0 ms fork" : "v1 base",
          style: {
            stroke: isFork
              ? isActive
                ? "var(--color-accent-2)"
                : "var(--color-rule-2)"
              : isActive
                ? "var(--color-accent)"
                : "var(--color-rule-2)",
            strokeWidth: isActive ? 1.8 : 1.1,
            ...(isFork ? { strokeDasharray: "4 3" } : {}),
          },
          labelStyle: {
            fill: isFork && isActive ? "var(--color-accent-2)" : "var(--color-muted)",
            fontFamily: "var(--font-outlier)",
            fontSize: 9,
          },
          labelBgStyle: {
            fill: "var(--color-paper-3)",
            fillOpacity: 0.92,
          },
          labelBgPadding: [4, 2],
        });

        laneEntryId = headerId;
      }

      let prevId = laneEntryId;
      DOWNSTREAM_EXECUTION_NODES.forEach((nodeId, rowIdx) => {
        const flowNodeId = `${branchId}:${nodeId}`;
        const isSelected =
          selectedNode?.branchId === branchId && selectedNode.nodeId === nodeId;
        nodes.push({
          id: flowNodeId,
          type: "agentNode",
          position: { x: laneX, y: laneStartY + rowIdx * ROW_STEP_Y },
          data: makeAgentNodeData({
            branch,
            nodeId,
            isActiveBranch: isActive,
            isSelected,
            isSharedPrefix: false,
            forceCachedBadge: false,
          }),
          draggable: false,
          selectable: true,
        });

        edges.push({
          id: `e:${prevId}->${flowNodeId}`,
          source: prevId,
          target: flowNodeId,
          type: "smoothstep",
          animated: isActive && branch.nodes[nodeId].status === "running",
          style: {
            stroke: edgeColorForStatus(branch.nodes[nodeId].status, isActive),
            strokeWidth: isActive ? 1.4 : 1,
          },
        });

        prevId = flowNodeId;
      });

      /* Closed-loop MILP <-> Waiver Arbitrage ROI feedback arc */
      edges.push({
        id: `e:${branchId}:roi-loop`,
        source: `${branchId}:waiver_arbitrage`,
        target: `${branchId}:optimizer`,
        sourceHandle: "right-source",
        targetHandle: "right-target",
        type: "smoothstep",
        animated:
          isActive && branch.nodes.waiver_arbitrage.status === "running",
        label: "ROI loop",
        style: {
          stroke: isActive ? "var(--color-success)" : "var(--color-rule)",
          strokeWidth: isActive ? 1.4 : 0.9,
          strokeDasharray: "3 3",
        },
        labelStyle: {
          fill: isActive ? "var(--color-success)" : "var(--color-muted-2)",
          fontFamily: "var(--font-outlier)",
          fontSize: 8.5,
        },
        labelBgStyle: {
          fill: "var(--color-paper-3)",
          fillOpacity: 0.9,
        },
        labelBgPadding: [3, 1],
      });
    });
  }

  return { nodes, edges };
}

export const GRAPH_LAYOUT_METRICS = {
  nodeWidth: NODE_WIDTH,
  nodeHeight: NODE_HEIGHT,
  laneStepX: LANE_STEP_X,
  rowStepY: ROW_STEP_Y,
} as const;
