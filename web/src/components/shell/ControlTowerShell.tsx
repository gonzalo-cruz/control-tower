"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import type * as maplibregl from "maplibre-gl";
import {
  GRAPH_PIPELINE_NODES,
  HEADLINE_SCENARIOS,
  type AppRuntimeMode,
  type BranchSnapshot,
  type CascadeCompareMode,
  type ContradictionInput,
  type ContradictionRecord,
  type ControlTowerSseEvent,
  type ControlTowerView,
  type DataRegionState,
  type ErpExecutionReceipt,
  type HitlDecision,
  type HitlInterruptPayload,
  type InspectorTab,
  type LakehouseHealthResponse,
  type NetworkTelemetryResponse,
  type NodeRunStatus,
  type ParetoBranchSnapshot,
  type RunOutcome,
  type ScenarioId,
  type SensitivityReportSummary,
  type SolverStatus,
  type StreamConnectionState,
  type UnlockMoveInput,
  type UnlockMoveSummary,
  type UnlockMoveType,
} from "@/types/control-tower";
import {
  ApiClientError,
  fetchIncidentBranches,
  fetchLakehouseHealth,
  fetchNetworkTelemetry,
  fetchPendingHitl,
  fetchThreadState,
  getApiBaseUrl,
  openHitlResumeStream,
  openScenarioSseStream,
  openTimeTravelForkStream,
} from "@/lib/api";
import { buildFeedTickers } from "@/lib/feeds";
import {
  applySseEventToGraphStore,
  createInitialGraphStore,
  mergeBackendBranches,
  normalizeNodeId,
  selectBranch,
  type GraphStoreState,
} from "@/lib/graph-state";
import {
  getUnlockMoveLabel,
  isBackendUnlockMove,
} from "@/lib/forensics";
import {
  buildStructuredUnlockAction,
  resolveEffectiveBranchReliefEur,
} from "@/lib/pareto-chart";
import {
  CASCADE_BUCKET_COUNT,
  clampBucketIndex,
  computeCascadeTelemetry,
  extractBannedNodeIds,
} from "@/lib/cascade-model";
import { CommandRail } from "@/components/shell/CommandRail";
import { IberianMapCanvas } from "@/components/map/IberianMapCanvas";
import { IberianDeckOverlay } from "@/components/map/IberianDeckOverlay";
import { BleedHud } from "@/components/map/BleedHud";
import { CascadeScrubber } from "@/components/map/CascadeScrubber";
import { AgentGraphPanel } from "@/components/graph/AgentGraphPanel";
import {
  ParetoPanel,
  TimeTravelCommandBar,
  type ForkReceiptMeta,
} from "@/components/inspector/ParetoPanel";
import { DiffCommitPanel } from "@/components/inspector/DiffCommitPanel";
import { ForensicEvidencePanel } from "@/components/inspector/ForensicEvidencePanel";
import { ForensicsWorkbench } from "@/components/workbench/ForensicsWorkbench";
import { CtButton } from "@/components/ui/Primitives";

const DEFAULT_VALENCIA_FORK_CMD = "No uses el almacén de Valencia";

function normalizeUnlockMoveForPareto(move: UnlockMoveInput): UnlockMoveSummary {
  if (!isBackendUnlockMove(move)) {
    return move;
  }
  const moveType: UnlockMoveType =
    move.move_type === "INVOKE_FORCE_MAJEURE" ||
    move.move_type === "SPOT_CHARTER" ||
    move.move_type === "APPLY_WAIVER"
      ? move.move_type
      : "APPLY_WAIVER";
  return {
    waiver_id: move.unlock_id,
    move_type: moveType,
    title: getUnlockMoveLabel(move),
    mechanism:
      moveType === "INVOKE_FORCE_MAJEURE"
        ? "FORCE_MAJEURE"
        : moveType === "SPOT_CHARTER"
          ? "SPOT_CHARTER"
          : "RAIL_WAIVER",
    clause_id: move.clause_id,
    entity_id: move.entity_id,
    fee_eur: move.fee_eur,
    gross_savings_eur: move.gross_savings_eur,
    net_roi_eur: move.net_roi_eur,
    roi_multiple: move.roi_ratio,
    baseline_cost_eur: move.baseline_cost_eur,
    counterfactual_cost_eur: move.counterfactual_cost_eur,
    counterfactual_status: (move.counterfactual_status as SolverStatus) ?? null,
    rescues_infeasible: move.rescues_infeasible,
    unmet_avoided_tonnes: move.unmet_avoided_tonnes,
    roi_verified: move.roi_verified,
    verified: move.verified,
    solve_time_ms: move.solve_time_ms,
    source_bottleneck_ids: move.source_bottleneck_ids,
    telemetry_sha256: move.telemetry_sha256,
    notice_deadline_hours: moveType === "INVOKE_FORCE_MAJEURE" ? 12 : null,
    citation: {
      pdf_id: move.pdf_id,
      page_number: move.page_number,
      clause_id: move.clause_id,
      bbox: move.bbox_json,
      verbatim_quote: move.verbatim_quote,
      doc_type: move.doc_type,
    },
  };
}

interface PendingForkMeta {
  startedAtMs: number;
  label: string;
  branchKind: "nl_constraint" | "unlock_move";
  nlHint: string | null;
  expectedWaiverSavingsEur: number;
  parentBranchId: string;
  recomputedEvidenceCalls: number;
}

function isContradictionRecord(
  item: ContradictionInput,
): item is ContradictionRecord {
  return "citation" in item && "erp_value" in item;
}

function extractReceiptFromThreadState(
  state: Record<string, unknown> | null | undefined,
): ErpExecutionReceipt | null {
  const raw = state?.erp_execution;
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const record = raw as Record<string, unknown>;
  if (typeof record.idempotency_key !== "string" || !record.idempotency_key) {
    return null;
  }
  return {
    idempotency_key: record.idempotency_key,
    applied: Boolean(record.applied),
    already_executed: Boolean(record.already_executed),
    rows_affected:
      typeof record.rows_affected === "number" ? record.rows_affected : 0,
    diff_sha256:
      typeof record.diff_sha256 === "string" ? record.diff_sha256 : "",
    legal_notice_sha256:
      typeof record.legal_notice_sha256 === "string"
        ? record.legal_notice_sha256
        : "",
    selected_plan:
      typeof record.selected_plan === "string"
        ? record.selected_plan
        : "COMMITTED",
    executed_by:
      typeof record.executed_by === "string" ? record.executed_by : "operator",
    executed_at:
      typeof record.executed_at === "string" ? record.executed_at : "",
  };
}

function extractDecisionOutcomeFromThreadState(
  state: Record<string, unknown> | null | undefined,
): RunOutcome | null {
  const raw = state?.hitl_decision;
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const decision = (raw as Record<string, unknown>).decision;
  if (decision === "REJECTED") {
    return "rejected";
  }
  if (decision === "APPROVED") {
    return "approved_no_commit";
  }
  return null;
}

function parseViewParam(raw: string | null): ControlTowerView {
  return raw === "workbench" ? "workbench" : "theatre";
}

function parseTabParam(raw: string | null): InspectorTab {
  if (raw === "pareto" || raw === "forensics" || raw === "commit") {
    return raw;
  }
  return "graph";
}

function initialNodeStatuses(): Record<string, NodeRunStatus> {
  const map: Record<string, NodeRunStatus> = {};
  for (const node of GRAPH_PIPELINE_NODES) {
    map[node.id] = "pending";
  }
  return map;
}

export function ControlTowerShell() {
  const router = useRouter();
  const searchParams = useSearchParams();

  const activeView = parseViewParam(searchParams.get("view"));
  const activeTab = parseTabParam(searchParams.get("tab"));

  const [runtimeMode, setRuntimeMode] = useState<AppRuntimeMode>("replay");
  const [adminApiKey, setAdminApiKey] = useState("");
  const [selectedScenarioId, setSelectedScenarioId] = useState<ScenarioId>("S1");

  /* Progressive disclosure controls: keep base 2.5D map clean and focused */
  const [disruptionsOpen, setDisruptionsOpen] = useState(
    () => searchParams.get("drawer") === "disruptions",
  );
  const [pipelineExpanded, setPipelineExpanded] = useState(false);

  /* Lakehouse health + 5 Iberian feeds + Deck.gl geospatial telemetry state */
  const [lakehouseHealth, setLakehouseHealth] =
    useState<LakehouseHealthResponse | null>(null);
  const [lakehouseState, setLakehouseState] = useState<DataRegionState>("loading");
  const [, setLakehouseError] = useState<string | null>(null);
  const [networkTelemetry, setNetworkTelemetry] =
    useState<NetworkTelemetryResponse | null>(null);
  const [telemetryState, setTelemetryState] =
    useState<DataRegionState>("loading");
  const [telemetryError, setTelemetryError] = useState<string | null>(null);
  const [mapInstance, setMapInstance] = useState<maplibregl.Map | null>(null);

  /* Live SSE execution state + immutable multi-branch snapshot registry */
  const streamHandleRef = useRef<{ cancel: () => void } | null>(null);
  const pendingForkMetaRef = useRef<PendingForkMeta | null>(null);
  const [streamState, setStreamState] = useState<StreamConnectionState>("idle");
  const [streamError, setStreamError] = useState<string | null>(null);
  const [activeBranchId, setActiveBranchId] = useState<string>("v1");
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [nodeStatuses, setNodeStatuses] = useState<Record<string, NodeRunStatus>>(
    initialNodeStatuses,
  );
  const [contradictions, setContradictions] = useState<ContradictionInput[]>([]);
  const [branchSnapshots, setBranchSnapshots] = useState<
    Record<string, BranchSnapshot>
  >({});
  const [selectedPlanByBranch, setSelectedPlanByBranch] = useState<
    Record<string, string | null>
  >({});
  const [hoveredPlanId, setHoveredPlanId] = useState<string | null>(null);
  const [sensitivityReport, setSensitivityReport] =
    useState<SensitivityReportSummary | null>(null);
  const [ghostBranch, setGhostBranch] = useState<ParetoBranchSnapshot | null>(
    null,
  );
  const [unlockMoves, setUnlockMoves] = useState<UnlockMoveInput[]>([]);
  const [appliedUnlock, setAppliedUnlock] = useState<UnlockMoveSummary | null>(
    null,
  );
  const [appliedUnlockIds, setAppliedUnlockIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [pendingUnlockId, setPendingUnlockId] = useState<string | null>(null);
  const pendingUnlockMoveRef = useRef<UnlockMoveSummary | null>(null);
  const [lastForkMeta, setLastForkMeta] = useState<ForkReceiptMeta | null>(null);
  const [pendingHitl, setPendingHitl] = useState<HitlInterruptPayload | null>(
    null,
  );
  const [erpReceipt, setErpReceipt] = useState<ErpExecutionReceipt | null>(
    null,
  );
  const [hitlOutcome, setHitlOutcome] = useState<RunOutcome | null>(null);
  const [hitlSubmitting, setHitlSubmitting] = useState(false);
  const [hitlError, setHitlError] = useState<string | null>(null);
  const [graphStore, setGraphStore] = useState<GraphStoreState>(() =>
    createInitialGraphStore(HEADLINE_SCENARIOS[0]!.incidentId),
  );
  const [eventCount, setEventCount] = useState(0);

  /* 72-hour Cascade Scrubber & Counterfactual comparison state */
  const [cascadeMode, setCascadeMode] = useState<CascadeCompareMode>("no_action");
  const [activeBucketIndex, setActiveBucketIndex] = useState<number>(0);
  const [isPlayingCascade, setIsPlayingCascade] = useState<boolean>(false);

  /* NL Time-Travel command state */
  const [nlInput, setNlInput] = useState("");
  const [nlError, setNlError] = useState<string | null>(null);

  const selectedScenario = useMemo(
    () =>
      HEADLINE_SCENARIOS.find((item) => item.id === selectedScenarioId) ??
      HEADLINE_SCENARIOS[0]!,
    [selectedScenarioId],
  );

  const feedTickers = useMemo(
    () => buildFeedTickers(lakehouseHealth),
    [lakehouseHealth],
  );

  const displayedBranchSnapshot = useMemo(() => {
    if (cascadeMode === "no_action") {
      return null;
    }
    return branchSnapshots[cascadeMode] ?? branchSnapshots[activeBranchId] ?? null;
  }, [activeBranchId, branchSnapshots, cascadeMode]);

  const v1BranchSnapshot = branchSnapshots["v1"] ?? null;

  const v1BaselinePlan = useMemo(() => {
    if (!v1BranchSnapshot) {
      return null;
    }
    const chosenId = selectedPlanByBranch["v1"] ?? v1BranchSnapshot.selectedPlanId;
    return (
      v1BranchSnapshot.paretoPoints.find((pt) => pt.plan_id === chosenId) ??
      v1BranchSnapshot.paretoPoints[0] ??
      null
    );
  }, [selectedPlanByBranch, v1BranchSnapshot]);

  const normalizedUnlockMoves = useMemo(
    () => unlockMoves.map(normalizeUnlockMoveForPareto),
    [unlockMoves],
  );

  const paretoPoints = useMemo(
    () => displayedBranchSnapshot?.paretoPoints ?? v1BranchSnapshot?.paretoPoints ?? [],
    [displayedBranchSnapshot, v1BranchSnapshot],
  );

  const activePlan = useMemo(() => {
    const snap = displayedBranchSnapshot ?? v1BranchSnapshot;
    if (!snap) {
      return null;
    }
    const chosenId = selectedPlanByBranch[snap.branchId] ?? snap.selectedPlanId;
    return (
      snap.paretoPoints.find((pt) => pt.plan_id === chosenId) ??
      snap.paretoPoints[0] ??
      null
    );
  }, [displayedBranchSnapshot, selectedPlanByBranch, v1BranchSnapshot]);

  /* Hovering a Pareto SVG node or ledger row morphs the 2.5D Iberian map live */
  const displayedMapPlan = useMemo(() => {
    if (hoveredPlanId) {
      const hovered = paretoPoints.find((pt) => pt.plan_id === hoveredPlanId);
      if (hovered) {
        return hovered;
      }
    }
    return cascadeMode === "no_action" ? null : activePlan;
  }, [activePlan, cascadeMode, hoveredPlanId, paretoPoints]);

  const appliedReliefEur = useMemo(
    () => resolveEffectiveBranchReliefEur(paretoPoints, appliedUnlock),
    [appliedUnlock, paretoPoints],
  );

  const cascadeTelemetry = useMemo(
    () =>
      computeCascadeTelemetry({
        mode: cascadeMode,
        bucketIndex: activeBucketIndex,
        scenarioId: selectedScenario.id,
        disruptedNodeId: selectedScenario.code,
        telemetry: networkTelemetry,
        branches: branchSnapshots,
        selectedPlanByBranch,
      }),
    [
      activeBucketIndex,
      branchSnapshots,
      cascadeMode,
      networkTelemetry,
      selectedPlanByBranch,
      selectedScenario.code,
      selectedScenario.id,
    ],
  );

  const handleBucketChange = useCallback((nextBucket: number) => {
    setActiveBucketIndex(clampBucketIndex(nextBucket));
  }, []);

  const handleTogglePlayCascade = useCallback(() => {
    setIsPlayingCascade((playing) => !playing);
  }, []);

  const handleMapReady = useCallback((map: maplibregl.Map) => {
    setMapInstance(map);
  }, []);

  const completedNodesCount = useMemo(
    () =>
      GRAPH_PIPELINE_NODES.filter((n) => {
        const st = nodeStatuses[n.id];
        return st === "completed" || st === "cached";
      }).length,
    [nodeStatuses],
  );

  const updateUrlParams = useCallback(
    (patch: { view?: ControlTowerView; tab?: InspectorTab }) => {
      const params = new URLSearchParams(searchParams.toString());
      if (patch.view) {
        params.set("view", patch.view);
      }
      if (patch.tab) {
        params.set("tab", patch.tab);
      }
      router.replace(`?${params.toString()}`, { scroll: false });
    },
    [router, searchParams],
  );

  /* Console keyboard shortcuts (Esc, 1/2 views, d disruptions, Space play/pause, Arrows scrub) */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (event.key === "Escape") {
        setDisruptionsOpen(false);
        setPipelineExpanded(false);
      } else if (event.key === "1") {
        updateUrlParams({ view: "theatre" });
      } else if (event.key === "2") {
        updateUrlParams({ view: "workbench" });
      } else if (event.key.toLowerCase() === "d" && activeView === "theatre") {
        setDisruptionsOpen((open) => !open);
      } else if (event.key === " " && activeView === "theatre") {
        event.preventDefault();
        setIsPlayingCascade((playing) => !playing);
      } else if (event.key === "ArrowRight" && activeView === "theatre") {
        event.preventDefault();
        setIsPlayingCascade(false);
        setActiveBucketIndex((prev) =>
          Math.min(CASCADE_BUCKET_COUNT - 1, prev + 1),
        );
      } else if (event.key === "ArrowLeft" && activeView === "theatre") {
        event.preventDefault();
        setIsPlayingCascade(false);
        setActiveBucketIndex((prev) => Math.max(0, prev - 1));
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeView, updateUrlParams]);

  const effectiveAdminKey = useMemo(() => {
    const trimmed = adminApiKey.trim();
    return runtimeMode === "live" && trimmed.length > 0 ? trimmed : undefined;
  }, [adminApiKey, runtimeMode]);

  const loadLakehouseHealth = useCallback(async () => {
    setLakehouseState("loading");
    setLakehouseError(null);
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    try {
      const payload = await fetchLakehouseHealth({
        signal: controller.signal,
        adminApiKey: effectiveAdminKey,
      });
      setLakehouseHealth(payload);
      setLakehouseState("ready");
    } catch (err) {
      setLakehouseHealth(null);
      setLakehouseState("error");
      setLakehouseError(
        err instanceof Error
          ? `${err.message} (${getApiBaseUrl()}/lakehouse/health)`
          : "Unable to query /lakehouse/health.",
      );
    } finally {
      window.clearTimeout(timeout);
    }
  }, [effectiveAdminKey]);

  const loadNetworkTelemetry = useCallback(
    async (options?: { allowAutoRetry?: boolean }) => {
      setTelemetryState("loading");
      setTelemetryError(null);
      const timeoutMs = runtimeMode === "live" ? 15000 : 10000;
      const attemptOnce = async (): Promise<NetworkTelemetryResponse> => {
        const controller = new AbortController();
        const timeout = window.setTimeout(() => controller.abort(), timeoutMs);
        try {
          return await fetchNetworkTelemetry({
            signal: controller.signal,
            adminApiKey: effectiveAdminKey,
          });
        } finally {
          window.clearTimeout(timeout);
        }
      };

      try {
        const payload = await attemptOnce();
        setNetworkTelemetry(payload);
        setTelemetryState("ready");
      } catch (firstErr) {
        const isAuthFailure =
          firstErr instanceof ApiClientError &&
          (firstErr.status === 401 || firstErr.status === 403);
        if (options?.allowAutoRetry && !isAuthFailure) {
          await new Promise<void>((resolve) => {
            window.setTimeout(resolve, 1500);
          });
          try {
            const retried = await attemptOnce();
            setNetworkTelemetry(retried);
            setTelemetryState("ready");
            return;
          } catch (retryErr) {
            setNetworkTelemetry(null);
            setTelemetryState("error");
            setTelemetryError(
              retryErr instanceof Error
                ? retryErr.message
                : "Unable to query /network/telemetry.",
            );
            return;
          }
        }
        setNetworkTelemetry(null);
        setTelemetryState("error");
        setTelemetryError(
          isAuthFailure
            ? "X-Admin-Key required in Live mode (open Live mode drawer)."
            : firstErr instanceof Error
              ? firstErr.message
              : "Unable to query /network/telemetry.",
        );
      }
    },
    [effectiveAdminKey, runtimeMode],
  );

  useEffect(() => {
    const timer = window.setTimeout(
      () => {
        void loadLakehouseHealth();
        void loadNetworkTelemetry({ allowAutoRetry: true });
      },
      runtimeMode === "live" ? 350 : 0,
    );
    return () => window.clearTimeout(timer);
  }, [loadLakehouseHealth, loadNetworkTelemetry, runtimeMode]);

  useEffect(() => {
    return () => {
      streamHandleRef.current?.cancel();
    };
  }, []);

  const handleSelectBranch = useCallback((branchId: string) => {
    setGraphStore((prev) => selectBranch(prev, branchId));
    setActiveBranchId(branchId);
  }, []);

  const hydrateBranchesFromBackend = useCallback(
    async (incidentId: string, threadId: string) => {
      try {
        const response = await fetchIncidentBranches(
          incidentId,
          threadId,
          runtimeMode === "live" ? adminApiKey : undefined,
        );
        setGraphStore((prev) =>
          prev.threadId === threadId
            ? mergeBackendBranches(prev, response.branches)
            : prev,
        );
      } catch {
        /* Keep live SSE branch state if optional lineage hydration fails */
      }
    },
    [adminApiKey, runtimeMode],
  );

  const handleSseEvent = useCallback((event: ControlTowerSseEvent) => {
    setGraphStore((prev) => applySseEventToGraphStore(prev, event));
    setEventCount((count) => count + 1);
    if (event.thread_id) {
      setActiveThreadId(event.thread_id);
    }
    if (event.branch_id) {
      setActiveBranchId(event.branch_id);
    }

    switch (event.event) {
      case "node_started": {
        const nodeId = normalizeNodeId(event.node) ?? event.node;
        setNodeStatuses((prev) => ({
          ...prev,
          [nodeId]: event.cached ? "cached" : "running",
        }));
        break;
      }
      case "node_completed": {
        const nodeId = normalizeNodeId(event.node) ?? event.node;
        setNodeStatuses((prev) => ({
          ...prev,
          [nodeId]: event.cached ? "cached" : "completed",
        }));
        break;
      }
      case "contradiction_detected":
        setContradictions((prev) => [...prev, event.contradiction]);
        break;
      case "pareto_ready": {
        const branchId = event.branch_id || "v1";
        const pending = pendingForkMetaRef.current;
        const isForkBranch = branchId !== "v1";
        const measuredLatencyMs =
          isForkBranch && pending
            ? Math.max(1, Math.round(performance.now() - pending.startedAtMs))
            : null;
        const appliedConstraints = event.applied_constraint_ids ?? [];
        const appliedWaivers = event.applied_waiver_ids ?? [];
        const bannedNodeIds = extractBannedNodeIds(
          appliedConstraints,
          isForkBranch ? pending?.nlHint : null,
        );
        const recPlanId =
          event.recommended_plan_id ?? event.points[0]?.plan_id ?? null;

        setHoveredPlanId(null);
        setSensitivityReport(event.sensitivity ?? null);
        const pendingUnlock = pendingUnlockMoveRef.current;
        if (isForkBranch && pendingUnlock) {
          setAppliedUnlock(pendingUnlock);
          setAppliedUnlockIds(new Set([pendingUnlock.waiver_id]));
          pendingUnlockMoveRef.current = null;
        } else if (!isForkBranch) {
          setAppliedUnlock(null);
          setAppliedUnlockIds(new Set());
        }
        setPendingUnlockId(null);
        if (measuredLatencyMs !== null) {
          setLastForkMeta((prev) =>
            prev ? { ...prev, latencyMs: measuredLatencyMs } : prev,
          );
        }

        setBranchSnapshots((prev) => {
          const existing = prev[branchId];
          const nextSnapshot: BranchSnapshot = {
            branchId,
            parentBranchId: isForkBranch
              ? (pending?.parentBranchId ?? existing?.parentBranchId ?? "v1")
              : null,
            label: isForkBranch
              ? (pending?.label ??
                existing?.label ??
                (bannedNodeIds.length > 0
                  ? `${branchId} · Ban ${bannedNodeIds.join(",")}`
                  : `${branchId} · Counterfactual`))
              : "v1 · Baseline MILP",
            branchKind: isForkBranch
              ? (pending?.branchKind ?? existing?.branchKind ?? "nl_constraint")
              : "baseline",
            status: event.status,
            paretoPoints: event.points,
            selectedPlanId: recPlanId,
            exposureEur:
              typeof event.exposure_at_risk_eur === "number"
                ? event.exposure_at_risk_eur
                : null,
            appliedWaiverSavingsEur:
              isForkBranch && (appliedWaivers.length > 0 || pending?.branchKind === "unlock_move")
                ? (pending?.expectedWaiverSavingsEur ??
                  existing?.appliedWaiverSavingsEur ??
                  0)
                : 0,
            appliedConstraintIds: appliedConstraints,
            appliedWaiverIds: appliedWaivers,
            bannedNodeIds,
            infeasibleReason: event.infeasible_reason ?? null,
            unlockMoves: existing?.unlockMoves ?? [],
            latencyMs: measuredLatencyMs ?? existing?.latencyMs ?? null,
            recomputedEvidenceCalls: isForkBranch
              ? (pending?.recomputedEvidenceCalls ??
                existing?.recomputedEvidenceCalls ??
                0)
              : 0,
          };
          return {
            ...prev,
            [branchId]: nextSnapshot,
          };
        });

        setSelectedPlanByBranch((prev) => ({
          ...prev,
          [branchId]: recPlanId,
        }));

        if (branchId === "v1" || branchId === "fork-1" || branchId === "fork-2") {
          setCascadeMode(branchId);
        }
        if (isForkBranch) {
          pendingForkMetaRef.current = null;
        }
        break;
      }
      case "unlock_moves_ready": {
        const branchId = event.branch_id || "v1";
        setUnlockMoves(event.unlock_moves);
        setBranchSnapshots((prev) => {
          const existing = prev[branchId];
          if (!existing) {
            return prev;
          }
          return {
            ...prev,
            [branchId]: {
              ...existing,
              unlockMoves: event.unlock_moves,
            },
          };
        });
        break;
      }
      case "interrupt_waiting": {
        setStreamState("interrupted");
        setHitlSubmitting(false);
        setHitlError(null);
        setHitlOutcome("interrupted");
        setNodeStatuses((prev) => ({ ...prev, hitl_approval: "interrupted" }));
        const payload: HitlInterruptPayload = event.payload ?? {
          incident_id: event.incident_id,
          thread_id: event.thread_id ?? `thread-${event.incident_id}`,
          branch_id: event.branch_id,
          idempotency_key: event.idempotency_key ?? "",
          dry_run_diff: event.idempotency_key
            ? {
                idempotency_key: event.idempotency_key,
                sql_diff: "",
                diff_sha256: event.diff_sha256 ?? null,
                legal_notice_sha256: event.legal_notice_sha256 ?? null,
              }
            : null,
        };
        setPendingHitl(payload);
        setErpReceipt(null);
        if (event.thread_id && event.incident_id) {
          void hydrateBranchesFromBackend(event.incident_id, event.thread_id);
        }
        break;
      }
      case "fork_created": {
        setActiveBranchId(event.branch_id);
        setPendingHitl(null);
        setErpReceipt(null);
        setHitlOutcome(null);
        setHitlError(null);
        setHitlSubmitting(false);
        const pendingMeta = pendingForkMetaRef.current;
        const measuredMs =
          typeof event.latency_ms === "number"
            ? event.latency_ms
            : pendingMeta
              ? Math.max(1, Math.round(performance.now() - pendingMeta.startedAtMs))
              : null;
        setLastForkMeta({
          branchId: event.branch_id,
          parentBranchId: event.parent_branch_id || "v1",
          branchKind:
            event.branch_kind === "unlock_move" ? "unlock_move" : "nl_constraint",
          forkReason: event.fork_reason ?? "Time-Travel fork",
          recomputedEvidenceCalls:
            typeof event.recomputed_evidence_calls === "number"
              ? event.recomputed_evidence_calls
              : 0,
          latencyMs: measuredMs,
        });
        if (event.branch_kind !== "unlock_move" && !pendingUnlockMoveRef.current) {
          setAppliedUnlock(null);
          setAppliedUnlockIds(new Set());
        }
        if (pendingMeta) {
          pendingForkMetaRef.current = {
            ...pendingMeta,
            parentBranchId: event.parent_branch_id || "v1",
            recomputedEvidenceCalls:
              typeof event.recomputed_evidence_calls === "number"
                ? event.recomputed_evidence_calls
                : 0,
          };
        }
        setNodeStatuses((prev) => ({
          ...prev,
          impact_sql_agent: "cached",
          contracts_rag_agent: "cached",
          evidence_join: "cached",
          constraint_parser: "running",
          optimizer: "pending",
          waiver_arbitrage: "pending",
          verifier_guardrail: "pending",
          dry_run_diff: "pending",
          hitl_approval: "pending",
          erp_executor: "pending",
        }));
        break;
      }
      case "erp_committed": {
        setStreamState("completed");
        setHitlSubmitting(false);
        setHitlError(null);
        setNodeStatuses((prev) => ({ ...prev, erp_executor: "completed" }));
        const rawReceipt = event.receipt;
        const receipt: ErpExecutionReceipt = {
          idempotency_key:
            rawReceipt?.idempotency_key ?? event.idempotency_key ?? "",
          applied: rawReceipt?.applied ?? !event.already_executed,
          already_executed:
            rawReceipt?.already_executed ?? Boolean(event.already_executed),
          rows_affected:
            rawReceipt?.rows_affected ?? event.rows_affected ?? 0,
          diff_sha256: rawReceipt?.diff_sha256 ?? event.diff_sha256 ?? "",
          legal_notice_sha256:
            rawReceipt?.legal_notice_sha256 ?? event.legal_notice_sha256 ?? "",
          selected_plan: rawReceipt?.selected_plan ?? "COMMITTED",
          executed_by: rawReceipt?.executed_by ?? "operator",
          executed_at: rawReceipt?.executed_at ?? event.timestamp_utc,
        };
        setErpReceipt(receipt);
        break;
      }
      case "run_started":
        setStreamState("streaming");
        break;
      case "run_completed":
        setHitlSubmitting(false);
        setHitlOutcome(event.outcome);
        if (event.outcome === "interrupted" || event.interrupt) {
          setStreamState("interrupted");
        } else if (event.outcome === "error") {
          setStreamState("error");
        } else {
          setStreamState((prev) =>
            prev === "interrupted" || prev === "error" ? prev : "completed",
          );
        }
        if (event.thread_id && event.incident_id) {
          void hydrateBranchesFromBackend(event.incident_id, event.thread_id);
        }
        break;
      case "error": {
        const errText = `${event.error_type ?? event.code ?? "ERROR"}: ${event.message}`;
        setStreamState("error");
        setStreamError(errText);
        setHitlSubmitting(false);
        setHitlError(errText);
        break;
      }
      default:
        break;
    }
  }, [hydrateBranchesFromBackend]);

  const launchScenarioStream = useCallback(() => {
    setDisruptionsOpen(false);
    streamHandleRef.current?.cancel();
    pendingForkMetaRef.current = null;
    setStreamState("connecting");
    setStreamError(null);
    setActiveBranchId("v1");
    setNodeStatuses(initialNodeStatuses());
    setContradictions([]);
    setBranchSnapshots({});
    setSelectedPlanByBranch({});
    setHoveredPlanId(null);
    setSensitivityReport(null);
    setGhostBranch(null);
    setUnlockMoves([]);
    setAppliedUnlock(null);
    setAppliedUnlockIds(new Set());
    setPendingUnlockId(null);
    pendingUnlockMoveRef.current = null;
    setLastForkMeta(null);
    setPendingHitl(null);
    setErpReceipt(null);
    setHitlOutcome(null);
    setHitlError(null);
    setHitlSubmitting(false);
    setGraphStore(createInitialGraphStore(selectedScenario.incidentId));
    setEventCount(0);
    setIsPlayingCascade(false);

    const handle = openScenarioSseStream({
      scenarioId: selectedScenario.id,
      incidentId: selectedScenario.incidentId,
      mode: runtimeMode,
      adminApiKey: runtimeMode === "live" ? adminApiKey : undefined,
      onOpen: () => setStreamState("streaming"),
      onEvent: handleSseEvent,
      onError: (err) => {
        setStreamState("error");
        setStreamError(err.message);
      },
      onComplete: () => {
        setStreamState((prev) => (prev === "streaming" ? "completed" : prev));
      },
    });

    streamHandleRef.current = handle;
  }, [adminApiKey, handleSseEvent, runtimeMode, selectedScenario]);

  const reconcileHitlOutcome = useCallback(
    async (params: {
      incidentId: string;
      threadId: string;
      branchId?: string | null;
      adminApiKey?: string;
    }): Promise<boolean> => {
      try {
        const snapshot = await fetchThreadState({
          incidentId: params.incidentId,
          threadId: params.threadId,
          branchId: params.branchId,
          adminApiKey: params.adminApiKey,
        });
        const receipt = extractReceiptFromThreadState(snapshot.state);
        if (receipt) {
          setErpReceipt(receipt);
          setHitlOutcome("committed");
          setStreamState("completed");
          setHitlSubmitting(false);
          setHitlError(null);
          setStreamError(null);
          setNodeStatuses((prev) => ({
            ...prev,
            hitl_approval: "completed",
            erp_executor: "completed",
          }));
          return true;
        }
        const outcome = extractDecisionOutcomeFromThreadState(snapshot.state);
        if (outcome) {
          setHitlOutcome(outcome);
          setStreamState("completed");
          setHitlSubmitting(false);
          setHitlError(null);
          setStreamError(null);
          setNodeStatuses((prev) => ({
            ...prev,
            hitl_approval: "completed",
          }));
          return true;
        }
        const pending = snapshot.pending_interrupts?.[0]?.value;
        if (pending) {
          setPendingHitl(pending);
          setStreamState("interrupted");
          setHitlSubmitting(false);
          setHitlError(null);
          setStreamError(null);
          return true;
        }
        return false;
      } catch {
        return false;
      }
    },
    [],
  );

  const handleHitlDecision = useCallback(
    (params: {
      decision: HitlDecision;
      actor: string;
      notes: string;
      selectedPlanId?: string | null;
    }) => {
      const threadId = pendingHitl?.thread_id ?? activeThreadId;
      const incidentId = pendingHitl?.incident_id ?? selectedScenario.incidentId;
      const branchId = pendingHitl?.branch_id ?? activeBranchId;
      if (!threadId) {
        setHitlError("No active thread ID available for HITL resume.");
        return;
      }

      streamHandleRef.current?.cancel();
      setHitlSubmitting(true);
      setHitlError(null);
      setStreamError(null);
      setStreamState("connecting");

      const adminKeyForReconcile =
        runtimeMode === "live" ? adminApiKey : undefined;
      let terminalEventSeen = false;
      const reconcile = () =>
        reconcileHitlOutcome({
          incidentId,
          threadId,
          branchId,
          adminApiKey: adminKeyForReconcile,
        });

      const handle = openHitlResumeStream({
        incidentId,
        threadId,
        request: {
          decision: params.decision,
          actor: params.actor,
          notes: params.notes,
          selected_plan_id: params.selectedPlanId ?? null,
          branch_id: branchId,
        },
        mode: runtimeMode,
        adminApiKey: adminKeyForReconcile,
        onOpen: () => setStreamState("streaming"),
        onEvent: (event) => {
          if (
            event.event === "erp_committed" ||
            event.event === "run_completed" ||
            event.event === "interrupt_waiting"
          ) {
            terminalEventSeen = true;
          }
          handleSseEvent(event);
        },
        onError: (err) => {
          setHitlSubmitting(false);
          setHitlError(err.message);
          setStreamState("error");
          setStreamError(err.message);
          void reconcile();
        },
        onComplete: () => {
          if (terminalEventSeen) {
            setHitlSubmitting(false);
            setStreamState((prev) => (prev === "streaming" ? "completed" : prev));
            return;
          }
          void reconcile().then((recovered) => {
            if (recovered) {
              return;
            }
            setHitlSubmitting(false);
            setHitlError(
              "HITL resume stream ended before a terminal receipt arrived.",
            );
            setStreamState("error");
          });
        },
      });

      streamHandleRef.current = handle;
    },
    [
      activeBranchId,
      activeThreadId,
      adminApiKey,
      handleSseEvent,
      pendingHitl,
      reconcileHitlOutcome,
      runtimeMode,
      selectedScenario.incidentId,
    ],
  );

  const handleRetryHitl = useCallback(async () => {
    const threadId = pendingHitl?.thread_id ?? activeThreadId;
    const incidentId = pendingHitl?.incident_id ?? selectedScenario.incidentId;
    if (!threadId) {
      launchScenarioStream();
      return;
    }
    setHitlError(null);
    const branchId = pendingHitl?.branch_id ?? activeBranchId;
    const adminKeyForRequest =
      runtimeMode === "live" ? adminApiKey : undefined;
    try {
      const response = await fetchPendingHitl({
        incidentId,
        threadId,
        branchId,
        adminApiKey: adminKeyForRequest,
      });
      setPendingHitl(response.payload);
      setStreamError(null);
    } catch (err) {
      // A 409 means the thread was already resumed (e.g. the resume stream
      // dropped after the server committed); reconcile the ledger receipt
      // from checkpoint state instead of leaving the operator without proof.
      const recovered = await reconcileHitlOutcome({
        incidentId,
        threadId,
        branchId,
        adminApiKey: adminKeyForRequest,
      });
      if (!recovered) {
        setHitlError(
          err instanceof Error
            ? err.message
            : "Unable to reload pending HITL payload.",
        );
      }
    }
  }, [
    activeBranchId,
    activeThreadId,
    adminApiKey,
    launchScenarioStream,
    pendingHitl,
    reconcileHitlOutcome,
    runtimeMode,
    selectedScenario.incidentId,
  ]);

  const triggerForkStream = useCallback(
    (options: {
      nlConstraint?: string;
      unlockMove?: UnlockMoveInput;
      label: string;
      parentBranchId?: string;
    }) => {
      if (!activeThreadId) {
        setNlError("Inject a disruption first to anchor evidence_join.");
        return;
      }
      setNlError(null);
      if (paretoPoints.length > 0) {
        setGhostBranch({
          branchId: activeBranchId,
          points: paretoPoints,
          selectedPlanId: activePlan?.plan_id ?? null,
          appliedReliefEur,
        });
      }
      streamHandleRef.current?.cancel();
      setHoveredPlanId(null);
      setStreamState("connecting");
      setStreamError(null);
      setIsPlayingCascade(false);

      const normalizedMove = options.unlockMove
        ? normalizeUnlockMoveForPareto(options.unlockMove)
        : null;
      if (normalizedMove) {
        pendingUnlockMoveRef.current = normalizedMove;
        setPendingUnlockId(normalizedMove.waiver_id);
      } else {
        const lower = (options.nlConstraint ?? "").toLowerCase();
        const matchedUnlock =
          normalizedUnlockMoves.find((move) => {
            const hasClause =
              move.clause_id &&
              move.clause_id !== "—" &&
              lower.includes(move.clause_id.toLowerCase());
            const mentionsUnlock =
              lower.includes("fuerza mayor") ||
              lower.includes("force majeure") ||
              lower.includes("waiver") ||
              lower.includes("charter");
            return Boolean(hasClause && mentionsUnlock);
          }) ?? null;
        pendingUnlockMoveRef.current = matchedUnlock;
        setPendingUnlockId(matchedUnlock?.waiver_id ?? null);
      }

      const parentId = options.parentBranchId ?? "v1";
      pendingForkMetaRef.current = {
        startedAtMs: performance.now(),
        label: options.label,
        branchKind: normalizedMove ? "unlock_move" : "nl_constraint",
        nlHint: options.nlConstraint ?? null,
        expectedWaiverSavingsEur: normalizedMove?.net_roi_eur ?? 0,
        parentBranchId: parentId,
        recomputedEvidenceCalls: 0,
      };

      const handle = openTimeTravelForkStream({
        incidentId: selectedScenario.incidentId,
        threadId: activeThreadId,
        parentBranchId: parentId,
        nlConstraint: options.nlConstraint,
        structuredUnlockAction: normalizedMove
          ? buildStructuredUnlockAction(normalizedMove)
          : undefined,
        forkReason: normalizedMove
          ? `${normalizedMove.move_type}:${normalizedMove.clause_id}`
          : undefined,
        mode: runtimeMode,
        adminApiKey: runtimeMode === "live" ? adminApiKey : undefined,
        onOpen: () => setStreamState("streaming"),
        onEvent: handleSseEvent,
        onError: (err) => {
          pendingForkMetaRef.current = null;
          pendingUnlockMoveRef.current = null;
          setPendingUnlockId(null);
          setStreamState("error");
          setStreamError(err.message);
        },
        onComplete: () => {
          setPendingUnlockId(null);
          setStreamState((prev) => (prev === "streaming" ? "completed" : prev));
        },
      });
      streamHandleRef.current = handle;
    },
    [
      activeBranchId,
      activePlan?.plan_id,
      activeThreadId,
      adminApiKey,
      appliedReliefEur,
      handleSseEvent,
      normalizedUnlockMoves,
      paretoPoints,
      runtimeMode,
      selectedScenario.incidentId,
    ],
  );

  const executeTimeTravelCommand = useCallback(
    (rawCommand: string) => {
      const trimmed = rawCommand.trim();
      if (!trimmed) {
        setNlError("Enter a constraint instruction before forking.");
        return;
      }
      triggerForkStream({
        nlConstraint: trimmed,
        label: `NL fork · ${trimmed.slice(0, 28)}`,
        parentBranchId: "v1",
      });
    },
    [triggerForkStream],
  );

  const handleSelectParetoPlan = useCallback(
    (planId: string) => {
      const targetBranchId = displayedBranchSnapshot?.branchId ?? "v1";
      setSelectedPlanByBranch((prev) => ({
        ...prev,
        [targetBranchId]: planId,
      }));
      setHoveredPlanId(null);
    },
    [displayedBranchSnapshot?.branchId],
  );

  const handleSelectCascadeMode = useCallback(
    (nextMode: CascadeCompareMode) => {
      if (nextMode === "no_action") {
        setCascadeMode("no_action");
        return;
      }
      if (branchSnapshots[nextMode]) {
        setCascadeMode(nextMode);
        setActiveBranchId(nextMode);
        return;
      }
      if (nextMode === "v1") {
        launchScenarioStream();
        return;
      }
      if (nextMode === "fork-1" && branchSnapshots["v1"]) {
        setNlInput(DEFAULT_VALENCIA_FORK_CMD);
        triggerForkStream({
          nlConstraint: DEFAULT_VALENCIA_FORK_CMD,
          label: "fork-1 · Ban Valencia (HUB-VAL)",
          parentBranchId: "v1",
        });
        return;
      }
      if (nextMode === "fork-2" && branchSnapshots["v1"] && unlockMoves[0]) {
        const move = unlockMoves[0];
        triggerForkStream({
          unlockMove: move,
          label: `fork-2 · Clause ${move.clause_id} Unlock`,
          parentBranchId: "v1",
        });
      }
    },
    [branchSnapshots, launchScenarioStream, triggerForkStream, unlockMoves],
  );

  const inspectorDataState: DataRegionState =
    streamState === "connecting"
      ? "loading"
      : streamState === "error"
        ? "error"
        : eventCount === 0
          ? "empty"
          : "ready";

  const paretoDataState: DataRegionState =
    paretoPoints.length > 0 || sensitivityReport !== null
      ? "ready"
      : inspectorDataState;

  const evidenceDataState: DataRegionState =
    contradictions.length > 0 ? "ready" : inspectorDataState;

  const activeBranchStatus =
    displayedBranchSnapshot?.status ?? v1BranchSnapshot?.status ?? null;

  return (
    <div
      className={`min-h-dvh flex flex-col bg-paper text-ink ${
        activeView === "theatre" ? "lg:h-dvh lg:overflow-hidden" : ""
      }`}
    >
      <CommandRail
        activeView={activeView}
        onViewChange={(view) => updateUrlParams({ view })}
        feeds={feedTickers}
        feedsLoading={lakehouseState === "loading"}
        onRefreshFeeds={() => {
          void loadLakehouseHealth();
          void loadNetworkTelemetry();
        }}
        runtimeMode={runtimeMode}
        onRuntimeModeChange={setRuntimeMode}
        adminApiKey={adminApiKey}
        onAdminApiKeyChange={setAdminApiKey}
        streamState={streamState}
      />

      {activeView === "theatre" ? (
        <main className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-[minmax(0,68fr)_minmax(0,32fr)] lg:overflow-hidden">
          {/* LEFT 68%: Full-Bleed 2.5D Iberian WebGL Theatre */}
          <section
            id="theatre-map-slot"
            aria-label="Iberian 2.5D Operations Theatre"
            className="relative bg-paper-3 border-b lg:border-b-0 lg:border-r border-rule min-h-[540px] lg:min-h-0 overflow-hidden"
          >
            {/* Full-bleed MapLibre GL 2.5D Iberia base map + Deck.gl WebGL overlay */}
            <IberianMapCanvas
              selectedScenarioId={selectedScenario.id}
              disruptedNodeId={selectedScenario.code}
              onMapReady={handleMapReady}
            />
            <IberianDeckOverlay
              map={mapInstance}
              telemetry={networkTelemetry}
              telemetryState={telemetryState}
              telemetryError={telemetryError}
              onRetryTelemetry={() => void loadNetworkTelemetry()}
              selectedScenarioId={selectedScenario.id}
              disruptedNodeId={selectedScenario.code}
              streamState={streamState}
              activeBranchId={
                cascadeMode === "no_action" ? "v1" : displayedBranchSnapshot?.branchId ?? activeBranchId
              }
              activePlan={displayedMapPlan}
              contradictions={contradictions.filter(isContradictionRecord)}
              activeBucketIndex={activeBucketIndex}
              cascadeMode={cascadeMode}
              v1BaselinePlan={v1BaselinePlan}
              bannedNodeIds={displayedBranchSnapshot?.bannedNodeIds ?? []}
            />

            {/* Top-Left Perimeter Overlay: Heroic Scale-Jump Financial Bleed HUD (Rim L-ticks) */}
            <BleedHud
              telemetry={cascadeTelemetry}
              scenarioCode={selectedScenario.code}
              scenarioCorridor={selectedScenario.corridor}
              onJumpToBucket={(targetBucket) => {
                setIsPlayingCascade(false);
                handleBucketChange(targetBucket);
              }}
            />

            {/* Expandable Disruption & Simulation Drawer */}
            {disruptionsOpen ? (
              <div
                role="region"
                aria-label="Disruption scenario drawer"
                className="ct-ticks absolute bottom-[92px] left-md right-md sm:right-auto sm:w-[460px] z-[30] bg-paper/95 border border-rule-2"
              >
                <div className="flex items-center justify-between px-md py-xs border-b border-rule">
                  <div>
                    <h1 className="text-sm font-medium text-ink">
                      Disruption scenarios
                    </h1>
                    <p className="text-xs text-muted">
                      Select an incident to inspect its corridor and run the closed-loop solver.
                    </p>
                  </div>
                  <CtButton
                    variant="ghost"
                    onClick={() => setDisruptionsOpen(false)}
                  >
                    Close
                  </CtButton>
                </div>

                <div className="divide-y divide-rule">
                  {HEADLINE_SCENARIOS.map((item) => {
                    const isSelected = item.id === selectedScenario.id;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => {
                          setSelectedScenarioId(item.id);
                          setCascadeMode("no_action");
                          setActiveBucketIndex(0);
                          setIsPlayingCascade(false);
                          setBranchSnapshots({});
                          setSelectedPlanByBranch({});
                        }}
                        className={`w-full text-left px-md py-sm flex items-start justify-between gap-sm transition-colors duration-micro ease-ct-out cursor-pointer ${
                          isSelected
                            ? "bg-paper-2 border-l-2 border-l-accent"
                            : "bg-paper hover:bg-paper-2"
                        }`}
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-xs">
                            <span className="ct-measure text-xs font-medium text-error">
                              {item.code}
                            </span>
                            <span className="text-xs text-muted">
                              {item.corridor}
                            </span>
                          </div>
                          <p className="text-xs font-medium text-ink mt-3xs">
                            {item.title}
                          </p>
                          <p className="text-xs text-muted mt-3xs">
                            {item.primaryMechanism}
                          </p>
                        </div>
                        <span className="ct-measure text-xs text-muted shrink-0">
                          {isSelected ? "Active" : "Select"}
                        </span>
                      </button>
                    );
                  })}
                </div>

                <div className="flex items-center justify-between gap-sm px-md py-sm border-t border-rule bg-paper-2">
                  <span className="ct-measure text-xs text-muted">
                    {selectedScenario.code} / {selectedScenario.shortTitle}
                  </span>
                  <CtButton
                    variant="primary"
                    onClick={launchScenarioStream}
                    loading={streamState === "connecting"}
                  >
                    Inject disruption
                  </CtButton>
                </div>
              </div>
            ) : null}

            {/* Bottom Interactive 12-Step Cascade Scrubber + Counterfactual Branch Switcher */}
            <CascadeScrubber
              bucketIndex={activeBucketIndex}
              onBucketChange={handleBucketChange}
              isPlaying={isPlayingCascade}
              onTogglePlay={handleTogglePlayCascade}
              cascadeMode={cascadeMode}
              onSelectMode={handleSelectCascadeMode}
              telemetry={cascadeTelemetry}
              branches={branchSnapshots}
              hasV1Baseline={Boolean(branchSnapshots["v1"])}
              hasUnlockMove={unlockMoves.length > 0}
              streamState={streamState}
              selectedScenarioShortTitle={selectedScenario.shortTitle}
              disruptionsOpen={disruptionsOpen}
              onToggleDisruptions={() => setDisruptionsOpen((open) => !open)}
              onInjectDisruption={launchScenarioStream}
            />
          </section>

          {/* RIGHT 32%: Silent, Minimal Control Inspector */}
          <aside
            aria-label="Control Console Inspector"
            className="flex flex-col bg-paper min-w-0 min-h-0"
          >
            {/* Single-row Execution Strip (expandable on click) */}
            <section
              id="execution-rail-slot"
              aria-label="Closed-loop agent pipeline"
              className="border-b border-rule bg-paper shrink-0"
            >
              <button
                type="button"
                aria-expanded={pipelineExpanded}
                onClick={() => setPipelineExpanded((open) => !open)}
                className="w-full px-md py-sm flex items-center justify-between gap-sm text-left hover:bg-paper-2 transition-colors duration-micro ease-ct-out cursor-pointer"
              >
                <div className="flex items-center gap-sm min-w-0">
                  <span className="text-xs font-medium text-ink">Pipeline</span>
                  <div
                    className="flex items-center gap-3xs"
                    aria-label={`${completedNodesCount} of ${GRAPH_PIPELINE_NODES.length} nodes complete`}
                  >
                    {GRAPH_PIPELINE_NODES.map((node) => {
                      const st = nodeStatuses[node.id] ?? "pending";
                      const segColor =
                        st === "running"
                          ? "bg-accent"
                          : st === "completed"
                            ? "bg-success"
                            : st === "cached"
                              ? "bg-accent-2"
                              : st === "interrupted"
                                ? "bg-warn"
                                : st === "failed"
                                  ? "bg-error"
                                  : "bg-rule-2";
                      return (
                        <span
                          key={node.id}
                          className={`w-2.5 h-1.5 ${segColor}`}
                        />
                      );
                    })}
                  </div>
                </div>
                <span className="ct-measure text-xs text-muted shrink-0">
                  {completedNodesCount}/{GRAPH_PIPELINE_NODES.length}{" "}
                  {pipelineExpanded ? "Hide" : "Trace"}
                </span>
              </button>

              {pipelineExpanded ? (
                <ol className="border-t border-rule divide-y divide-rule-2 bg-paper-3 px-md py-2xs">
                  {GRAPH_PIPELINE_NODES.map((node) => {
                    const status = nodeStatuses[node.id] ?? "pending";
                    const color =
                      status === "running"
                        ? "text-ink"
                        : status === "completed"
                          ? "text-success"
                          : status === "cached"
                            ? "text-accent-2"
                            : status === "interrupted"
                              ? "text-warn"
                              : status === "failed"
                                ? "text-error"
                                : "text-muted-2";
                    return (
                      <li
                        key={node.id}
                        className="py-2xs flex items-center justify-between text-xs"
                      >
                        <span className="text-ink-2">{node.label}</span>
                        <span className={`ct-measure ${color}`}>
                          {status === "cached" ? "0 ms cached" : status}
                        </span>
                      </li>
                    );
                  })}
                </ol>
              ) : null}
            </section>

            {/* Four Hairline Inspector Tabs (incl. live Agent Graph visualizer) */}
            <div
              role="tablist"
              aria-label="Inspector modes"
              className="grid grid-cols-4 border-b border-rule bg-paper shrink-0"
            >
              {(
                [
                  { id: "graph", label: "Graph", count: completedNodesCount },
                  { id: "pareto", label: "Pareto", count: paretoPoints.length },
                  {
                    id: "forensics",
                    label: "Evidence",
                    count: contradictions.length,
                  },
                  {
                    id: "commit",
                    label: "Commit",
                    count: pendingHitl || erpReceipt ? 1 : 0,
                  },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={activeTab === tab.id}
                  onClick={() => updateUrlParams({ tab: tab.id })}
                  className={`flex items-center justify-between px-xs xl:px-sm py-sm text-xs font-medium border-r last:border-r-0 border-rule transition-colors duration-micro ease-ct-out cursor-pointer ${
                    activeTab === tab.id
                      ? "bg-paper-2 text-ink border-b-2 border-b-accent"
                      : "bg-paper text-muted hover:text-ink hover:bg-paper-2"
                  }`}
                >
                  <span className="truncate">{tab.label}</span>
                  <span className="ct-measure text-muted-2">{tab.count}</span>
                </button>
              ))}
            </div>

            {/* Active Inspector Tab Body */}
            <div className="flex-1 min-h-0 overflow-y-auto">
              {activeTab === "graph" ? (
                <AgentGraphPanel
                  graphStore={graphStore}
                  onSelectBranch={handleSelectBranch}
                  onJumpToTab={(tab) => updateUrlParams({ tab })}
                />
              ) : null}

              {activeTab === "pareto" ? (
                <div className="h-full flex flex-col min-h-0">
                  {streamError && paretoDataState === "ready" ? (
                    <div
                      role="alert"
                      className="px-md py-xs border-b border-error bg-error-soft flex items-center justify-between gap-sm shrink-0"
                    >
                      <span className="text-xs text-ink truncate">
                        {streamError}
                      </span>
                      <button
                        type="button"
                        onClick={() => setStreamError(null)}
                        className="ct-measure text-xs text-ink underline underline-offset-2 shrink-0 cursor-pointer"
                      >
                        Dismiss
                      </button>
                    </div>
                  ) : null}
                  <ParetoPanel
                    dataState={paretoDataState}
                    scenario={selectedScenario}
                    streamState={streamState}
                    streamError={streamError}
                    onRetry={launchScenarioStream}
                    activeBranchId={
                      displayedBranchSnapshot?.branchId ?? activeBranchId
                    }
                    paretoStatus={activeBranchStatus}
                    paretoPoints={paretoPoints}
                    selectedPlanId={activePlan?.plan_id ?? null}
                    hoveredPlanId={hoveredPlanId}
                    onSelectPlan={handleSelectParetoPlan}
                    onHoverPlan={setHoveredPlanId}
                    ghostBranch={ghostBranch}
                    sensitivity={sensitivityReport}
                    unlockMoves={normalizedUnlockMoves}
                    appliedUnlock={appliedUnlock}
                    appliedUnlockIds={appliedUnlockIds}
                    pendingUnlockId={pendingUnlockId}
                    onApplyUnlockMove={(move) =>
                      triggerForkStream({
                        unlockMove: move,
                        label: `fork-2 · Clause ${move.clause_id} Unlock`,
                        parentBranchId: "v1",
                      })
                    }
                    canFork={Boolean(activeThreadId)}
                    nlInput={nlInput}
                    nlError={nlError}
                    onNlInputChange={(value) => {
                      setNlInput(value);
                      if (nlError) {
                        setNlError(null);
                      }
                    }}
                    onSubmitTimeTravel={executeTimeTravelCommand}
                    lastForkMeta={lastForkMeta}
                    showTimeTravelBar={false}
                  />
                </div>
              ) : null}

              {activeTab === "forensics" ? (
                <div id="forensic-evidence-slot" className="h-full flex flex-col min-h-0">
                  {streamError && evidenceDataState === "ready" ? (
                    <div
                      role="alert"
                      className="px-md py-xs border-b border-error bg-error-soft flex items-center justify-between gap-sm shrink-0"
                    >
                      <span className="text-xs text-ink truncate">
                        {streamError}
                      </span>
                      <button
                        type="button"
                        onClick={() => setStreamError(null)}
                        className="ct-measure text-xs text-ink underline underline-offset-2 shrink-0 cursor-pointer"
                      >
                        Dismiss
                      </button>
                    </div>
                  ) : null}
                  <ForensicEvidencePanel
                    contradictions={contradictions}
                    unlockMoves={unlockMoves}
                    scenarioId={selectedScenario.id}
                    scenarioTitle={selectedScenario.title}
                    dataState={evidenceDataState}
                    errorMessage={streamError}
                    onRetry={launchScenarioStream}
                    adminApiKey={runtimeMode === "live" ? adminApiKey : undefined}
                  />
                </div>
              ) : null}

              {activeTab === "commit" ? (
                <div id="diff-commit-slot" className="h-full">
                  <DiffCommitPanel
                    state={inspectorDataState}
                    hitlPayload={pendingHitl}
                    receipt={erpReceipt}
                    outcome={hitlOutcome}
                    submitting={hitlSubmitting}
                    errorMessage={hitlError ?? streamError}
                    onRetry={() => void handleRetryHitl()}
                    onSubmitDecision={handleHitlDecision}
                    onInspectCitation={() => updateUrlParams({ tab: "forensics" })}
                  />
                </div>
              ) : null}
            </div>

            {/* Pinned Time-Travel Counterfactual Fork Prompt + Verified ES/EN Quick Chips */}
            <TimeTravelCommandBar
              scenarioId={selectedScenario.id}
              unlockMoves={normalizedUnlockMoves}
              nlInput={nlInput}
              nlError={nlError}
              onNlInputChange={(value) => {
                setNlInput(value);
                if (nlError) {
                  setNlError(null);
                }
              }}
              onSubmitCommand={executeTimeTravelCommand}
              canFork={Boolean(activeThreadId)}
              isBusy={
                streamState === "connecting" || streamState === "streaming"
              }
              activeBranchId={
                displayedBranchSnapshot?.branchId ?? activeBranchId
              }
              lastForkMeta={lastForkMeta}
            />
          </aside>
        </main>
      ) : (
        /* FORENSICS WORKBENCH VIEW (?view=workbench) */
        <ForensicsWorkbench onReloadHealth={loadLakehouseHealth} />
      )}
    </div>
  );
}
