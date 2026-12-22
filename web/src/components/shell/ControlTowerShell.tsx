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
  type CopilotAnswerResponse,
  type DataRegionState,
  type ErpExecutionReceipt,
  type HitlDecision,
  type HitlInterruptPayload,
  type InspectorTab,
  type LakehouseHealthResponse,
  type NetworkTelemetryResponse,
  type NodeRunStatus,
  type ParetoBranchSnapshot,
  type PostMortemDownloadReceipt,
  type RiskScenarioMetrics,
  type RunOutcome,
  type ScenarioId,
  type ScrubberSpeed,
  type SensitivityReportSummary,
  type SolverStatus,
  type StochasticEvent,
  type StreamConnectionState,
  type UnlockMoveInput,
  type UnlockMoveSummary,
  type UnlockMoveType,
  type WatchdogRecommendationRecord,
  type WhatIfConstraintInput,
  type WhatIfConstraintKind,
  type WhatIfResponse,
  type WhyThisPlanReport,
} from "@/types/control-tower";
import {
  ApiClientError,
  downloadPostMortemPdf,
  fetchApiHealth,
  fetchIncidentBranches,
  fetchLakehouseHealth,
  fetchNetworkTelemetry,
  fetchPendingHitl,
  fetchThreadState,
  fetchWatchdogRecommendations,
  fetchWhyThisPlan,
  getApiBaseUrl,
  openHitlResumeStream,
  openRiskEnvelopeStream,
  openScenarioSseStream,
  openSimEventsStream,
  openTimeTravelForkStream,
  openWatchdogApproveStream,
  postCopilotAsk,
  postIncidentWhatIf,
  rejectWatchdogRecommendation,
  triggerWatchdogScan,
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
import { CrisisControlBar } from "@/components/map/CrisisControlBar";
import { AgentGraphPanel } from "@/components/graph/AgentGraphPanel";
import {
  ParetoPanel,
  type ForkReceiptMeta,
} from "@/components/inspector/ParetoPanel";
import { WhatIfConstraintBar } from "@/components/inspector/WhatIfConstraintBar";
import { WhyThisPlanDrawer } from "@/components/inspector/WhyThisPlanDrawer";
import { DiffCommitPanel } from "@/components/inspector/DiffCommitPanel";
import { ForensicEvidencePanel } from "@/components/inspector/ForensicEvidencePanel";
import { OpsCopilotPanel } from "@/components/inspector/OpsCopilotPanel";
import { ForensicsWorkbench } from "@/components/workbench/ForensicsWorkbench";
import { RecommendationTray } from "@/components/theatre/RecommendationTray";
import { SimEventAlertBanner } from "@/components/theatre/SimEventAlertBanner";
import { Compare2x2Modal } from "@/components/theatre/Compare2x2Modal";
import { CtButton } from "@/components/ui/Primitives";
import {
  DEFAULT_CRISIS_SEED,
  buildCompare2x2Quadrants,
  buildCrisisPermalinkQuery,
  buildDeterministicFallbackSimEvents,
  buildFallbackCopilotAnswer,
  buildRecommendationFromSimEvent,
  findCrossedSimEvent,
  parseCrisisPermalink,
  projectSimEventsToTimeline,
  rollNextCrisisSeed,
  type TimelineSimEvent,
} from "@/lib/v21-theatre";
import {
  DEFAULT_COST_METER_STATE,
  aggregateStreamingRiskEnvelope,
  buildDeterministicFallbackRiskEnvelope,
  buildFallbackWhyThisPlanReport,
  buildReplayFallbackRecommendations,
  constraintToNlClause,
  constraintToOperatorId,
  createInitialRiskProgress,
  extractRecommendationMapPreview,
  parseLocalWhatIfConstraints,
  type CostMeterState,
  type RiskStreamProgress,
} from "@/lib/v2-surfaces";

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
  if (
    raw === "pareto" ||
    raw === "forensics" ||
    raw === "commit" ||
    raw === "copilot"
  ) {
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
  const forceMapFallback =
    searchParams.get("fallback") === "1" ||
    process.env.NEXT_PUBLIC_MAP_FALLBACK === "1";

  const initialPermalink = useMemo(
    () => parseCrisisPermalink(new URLSearchParams(searchParams.toString())),
    // Read once on mount for permalink hydration
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const [runtimeMode, setRuntimeMode] = useState<AppRuntimeMode>("replay");
  const [adminApiKey, setAdminApiKey] = useState("");
  const [selectedScenarioId, setSelectedScenarioId] = useState<ScenarioId>(
    initialPermalink.scenarioId,
  );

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
  const [pendingUnlockId, setPendingUnlockId] = useState<string | null>(null);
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
  const [activeBucketIndex, setActiveBucketIndex] = useState<number>(
    initialPermalink.bucketIndex,
  );
  const [isPlayingCascade, setIsPlayingCascade] = useState<boolean>(false);
  const [scrubberSpeed, setScrubberSpeed] = useState<ScrubberSpeed>(
    initialPermalink.speed,
  );
  const [autoPauseOnEvent, setAutoPauseOnEvent] = useState<boolean>(
    initialPermalink.autoPause,
  );

  /* v2.1 Modo Crisis 1-click, POST /sim/events stream, 2x2 Compare & Ops Copilot */
  const simEventsStreamRef = useRef<{ cancel: () => void } | null>(null);
  const prevBucketRef = useRef<number>(initialPermalink.bucketIndex);
  const triggeredSimIdsRef = useRef<Set<string>>(new Set());
  const initialCrisisAutoTriggeredRef = useRef(false);
  const [crisisActive, setCrisisActive] = useState<boolean>(false);
  const [crisisLoading, setCrisisLoading] = useState<boolean>(false);
  const [crisisSeed, setCrisisSeed] = useState<number>(initialPermalink.seed);
  const [simEvents, setSimEvents] = useState<StochasticEvent[]>([]);
  const [simSource, setSimSource] = useState<"sse" | "fallback" | null>(null);
  const [activeSimAlert, setActiveSimAlert] = useState<TimelineSimEvent | null>(
    null,
  );
  const [autoPausedByEvent, setAutoPausedByEvent] = useState<boolean>(false);
  const [mapFocusTarget, setMapFocusTarget] = useState<{
    nodeId: string;
    seq: number;
  } | null>(null);
  const [cameraResetSeq, setCameraResetSeq] = useState<number>(0);
  const [compareOpen, setCompareOpen] = useState<boolean>(
    initialPermalink.compareOpen,
  );
  const [copilotBusy, setCopilotBusy] = useState<boolean>(false);
  const [copilotError, setCopilotError] = useState<string | null>(null);
  const [copilotHistory, setCopilotHistory] = useState<
    {
      id: string;
      response: CopilotAnswerResponse;
      source: "live" | "fallback";
    }[]
  >([]);

  /* NL Time-Travel & What-If v2.0 state */
  const [nlInput, setNlInput] = useState("");
  const [nlError, setNlError] = useState<string | null>(null);
  const [activeConstraints, setActiveConstraints] = useState<
    WhatIfConstraintInput[]
  >([]);
  const [whatIfBusy, setWhatIfBusy] = useState(false);
  const [whatIfResult, setWhatIfResult] = useState<WhatIfResponse | null>(null);

  /* v2.0 Cost Meter HUD & Kill Switch (D24) */
  const [costMeter, setCostMeter] = useState<CostMeterState>(
    DEFAULT_COST_METER_STATE,
  );

  /* v2.0 Proactive Watchdog Recommendation Cards tray (D23) */
  const [watchdogOpen, setWatchdogOpen] = useState(false);
  const [watchdogSource, setWatchdogSource] = useState<"live" | "replay_preview">(
    "replay_preview",
  );
  const [watchdogItems, setWatchdogItems] = useState<
    WatchdogRecommendationRecord[] | null
  >(null);
  const [watchdogScanning, setWatchdogScanning] = useState(false);
  const [watchdogError, setWatchdogError] = useState<string | null>(null);
  const [hoveredRecommendation, setHoveredRecommendation] =
    useState<WatchdogRecommendationRecord | null>(null);
  const [approvingRecId, setApprovingRecId] = useState<string | null>(null);
  const [rejectingRecId, setRejectingRecId] = useState<string | null>(null);

  /* v2.0 Async Monte Carlo P50/P90 Risk Envelope stream (D22) */
  const riskStreamRef = useRef<{ cancel: () => void } | null>(null);
  const [riskProgress, setRiskProgress] = useState<RiskStreamProgress>(() =>
    createInitialRiskProgress(),
  );

  /* v2.0 Why-this-plan explainability drawer & Post-mortem PDF (D25) */
  const [whyOpen, setWhyOpen] = useState(false);
  const [whyLoading, setWhyLoading] = useState(false);
  const [whyError, setWhyError] = useState<string | null>(null);
  const [whyReport, setWhyReport] = useState<WhyThisPlanReport | null>(null);
  const [whySource, setWhySource] = useState<"live" | "fallback">("fallback");
  const [postMortemDownloading, setPostMortemDownloading] = useState(false);
  const [postMortemReceipt, setPostMortemReceipt] =
    useState<PostMortemDownloadReceipt | null>(null);
  const [postMortemError, setPostMortemError] = useState<string | null>(null);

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

  const paretoBranchSnapshot = displayedBranchSnapshot ?? v1BranchSnapshot;

  const paretoPoints = useMemo(
    () => paretoBranchSnapshot?.paretoPoints ?? [],
    [paretoBranchSnapshot],
  );

  const activePlan = useMemo(() => {
    if (!paretoBranchSnapshot) {
      return null;
    }
    const chosenId =
      selectedPlanByBranch[paretoBranchSnapshot.branchId] ??
      paretoBranchSnapshot.selectedPlanId;
    return (
      paretoBranchSnapshot.paretoPoints.find((pt) => pt.plan_id === chosenId) ??
      paretoBranchSnapshot.paretoPoints[0] ??
      null
    );
  }, [paretoBranchSnapshot, selectedPlanByBranch]);

  /* Derive applied waivers exclusively from backend wire truth (event.applied_waiver_ids) */
  const appliedUnlockIds = useMemo<ReadonlySet<string>>(
    () => new Set(paretoBranchSnapshot?.appliedWaiverIds ?? []),
    [paretoBranchSnapshot?.appliedWaiverIds],
  );

  const appliedUnlock = useMemo<UnlockMoveSummary | null>(() => {
    if (appliedUnlockIds.size === 0) {
      return null;
    }
    return (
      normalizedUnlockMoves.find((move) => appliedUnlockIds.has(move.waiver_id)) ??
      null
    );
  }, [appliedUnlockIds, normalizedUnlockMoves]);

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

  const displayedRecommendations = useMemo(() => {
    if (watchdogItems !== null) {
      return watchdogItems;
    }
    return buildReplayFallbackRecommendations({
      scenario: selectedScenario,
      threadId: activeThreadId,
      unlockMoves: normalizedUnlockMoves,
      branchSnapshot: paretoBranchSnapshot,
    });
  }, [
    activeThreadId,
    normalizedUnlockMoves,
    paretoBranchSnapshot,
    selectedScenario,
    watchdogItems,
  ]);

  const mapImpactPreview = useMemo(
    () => extractRecommendationMapPreview(hoveredRecommendation),
    [hoveredRecommendation],
  );

  const effectiveStreamMode: AppRuntimeMode =
    costMeter.llmDisabled ? "replay" : runtimeMode;

  const handleToggleKillSwitch = useCallback(() => {
    setCostMeter((prev) => ({
      ...prev,
      llmDisabled: !prev.llmDisabled,
    }));
  }, []);

  useEffect(() => {
    setCostMeter((prev) => ({
      ...prev,
      mode: runtimeMode,
      runCostEur: runtimeMode === "replay" ? 0 : prev.runCostEur,
    }));
  }, [runtimeMode]);

  useEffect(() => {
    const controller = new AbortController();
    fetchApiHealth(controller.signal)
      .then((health) => {
        setCostMeter((prev) => ({
          ...prev,
          llmDisabled:
            typeof health.llm_disabled === "boolean"
              ? health.llm_disabled
              : prev.llmDisabled,
          maxCallsPerRun:
            typeof health.llm_max_calls_per_run === "number"
              ? health.llm_max_calls_per_run
              : prev.maxCallsPerRun,
          maxCostPerRunEur:
            typeof health.llm_max_cost_per_run_eur === "number"
              ? health.llm_max_cost_per_run_eur
              : prev.maxCostPerRunEur,
          dailyBudgetEur:
            typeof health.llm_daily_budget_eur === "number"
              ? health.llm_daily_budget_eur
              : prev.dailyBudgetEur,
          dailySpendEur:
            typeof health.llm_daily_spend_eur === "number"
              ? health.llm_daily_spend_eur
              : prev.dailySpendEur,
        }));
      })
      .catch(() => {
        /* Keep default Budget Guard caps when health probe is offline */
      });
    return () => controller.abort();
  }, []);

  const loadWatchdogRecommendations = useCallback(async () => {
    setWatchdogError(null);
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 6000);
    try {
      const response = await fetchWatchdogRecommendations({
        limit: 20,
        adminApiKey:
          effectiveStreamMode === "live" && adminApiKey.trim()
            ? adminApiKey.trim()
            : undefined,
        signal: controller.signal,
      });
      if (response.items.length > 0) {
        setWatchdogItems(response.items);
        setWatchdogSource("live");
      } else {
        setWatchdogItems(null);
        setWatchdogSource("replay_preview");
      }
    } catch {
      /* Pre-merge backend or offline mode: keep deterministic replay preview cards */
      setWatchdogItems(null);
      setWatchdogSource("replay_preview");
    } finally {
      window.clearTimeout(timeout);
    }
  }, [adminApiKey, effectiveStreamMode]);

  useEffect(() => {
    void loadWatchdogRecommendations();
  }, [loadWatchdogRecommendations]);

  const handleWatchdogScan = useCallback(async () => {
    setWatchdogScanning(true);
    setWatchdogError(null);
    setWatchdogOpen(true);
    try {
      await triggerWatchdogScan({
        adminApiKey:
          effectiveStreamMode === "live" && adminApiKey.trim()
            ? adminApiKey.trim()
            : undefined,
      });
      await loadWatchdogRecommendations();
    } catch {
      /* Deterministic replay fallback when /watchdog/scan is absent */
      setWatchdogItems(
        buildReplayFallbackRecommendations({
          scenario: selectedScenario,
          threadId: activeThreadId,
          unlockMoves: normalizedUnlockMoves,
          branchSnapshot: paretoBranchSnapshot,
        }),
      );
      setWatchdogSource("replay_preview");
    } finally {
      setWatchdogScanning(false);
    }
  }, [
    activeThreadId,
    adminApiKey,
    effectiveStreamMode,
    loadWatchdogRecommendations,
    normalizedUnlockMoves,
    paretoBranchSnapshot,
    selectedScenario,
  ]);

  const startRiskEnvelopeStream = useCallback(
    (params: {
      incidentId: string;
      branchId: string;
      threadId: string | null;
      baselinePoint: (typeof paretoPoints)[number] | null;
      seed?: number;
    }) => {
      riskStreamRef.current?.cancel();
      const seed = params.seed ?? 202701;
      const expectedCount = 24;
      setRiskProgress({
        status: "streaming",
        source: "sse",
        seed,
        receivedCount: 0,
        expectedCount,
        computeMs: null,
        scenarios: [],
        envelope: null,
        error: null,
      });

      const collected: RiskScenarioMetrics[] = [];
      const handle = openRiskEnvelopeStream({
        incidentId: params.incidentId,
        seed,
        scenario: selectedScenario.id,
        nScenarios: expectedCount,
        threadId: params.threadId,
        branchId: params.branchId,
        adminApiKey:
          effectiveStreamMode === "live" && adminApiKey.trim()
            ? adminApiKey.trim()
            : undefined,
        onScenario: (frame) => {
          collected.push(frame.metrics);
          const partial = aggregateStreamingRiskEnvelope({
            incidentId: params.incidentId,
            seed,
            scenario: selectedScenario.id,
            baselinePoint: params.baselinePoint,
            scenarios: collected,
          });
          setRiskProgress((prev) => ({
            ...prev,
            status: "streaming",
            source: "sse",
            receivedCount: collected.length,
            scenarios: [...collected],
            envelope: partial,
          }));
        },
        onCompleted: (frame) => {
          setRiskProgress({
            status: "ready",
            source: "sse",
            seed: frame.envelope.seed,
            receivedCount: frame.envelope.n_scenarios,
            expectedCount: frame.envelope.n_scenarios,
            computeMs: frame.total_compute_ms,
            scenarios: frame.envelope.scenarios,
            envelope: frame.envelope,
            error: null,
          });
        },
        onError: () => {
          if (params.baselinePoint) {
            const fallback = buildDeterministicFallbackRiskEnvelope({
              incidentId: params.incidentId,
              scenarioCode: selectedScenario.id,
              seed,
              baselinePoint: params.baselinePoint,
              nScenarios: expectedCount,
            });
            setRiskProgress({
              status: "ready",
              source: "replay_local",
              seed: fallback.seed,
              receivedCount: fallback.n_scenarios,
              expectedCount: fallback.n_scenarios,
              computeMs: 12,
              scenarios: fallback.scenarios,
              envelope: fallback,
              error: null,
            });
          } else {
            setRiskProgress((prev) => ({
              ...prev,
              status: "error",
              error: "Risk envelope stream unavailable.",
            }));
          }
        },
      });
      riskStreamRef.current = handle;
    },
    [adminApiKey, effectiveStreamMode, selectedScenario.id],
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

  const simTimelineEvents = useMemo(
    () => projectSimEventsToTimeline(simEvents, 72),
    [simEvents],
  );

  const activeSimEventsForBucket = useMemo(
    () =>
      simTimelineEvents
        .filter(
          (item) =>
            item.bucketIndex <= activeBucketIndex &&
            item.bucketIndex >= Math.max(0, activeBucketIndex - 2),
        )
        .map((item) => item.event),
    [activeBucketIndex, simTimelineEvents],
  );

  const compareQuadrants = useMemo(
    () =>
      compareOpen
        ? buildCompare2x2Quadrants({
            activeMode: cascadeMode,
            bucketIndex: activeBucketIndex,
            scenarioId: selectedScenario.id,
            disruptedNodeId: selectedScenario.code,
            telemetry: networkTelemetry,
            branches: branchSnapshots,
            selectedPlanByBranch,
          })
        : [],
    [
      activeBucketIndex,
      branchSnapshots,
      cascadeMode,
      compareOpen,
      networkTelemetry,
      selectedPlanByBranch,
      selectedScenario.code,
      selectedScenario.id,
    ],
  );

  const fireSimEventAlert = useCallback(
    (item: TimelineSimEvent, options?: { pauseIfEnabled?: boolean }) => {
      triggeredSimIdsRef.current.add(item.event.event_id);
      setActiveSimAlert(item);
      setMapFocusTarget((prev) => ({
        nodeId: item.primaryNodeId,
        seq: (prev?.seq ?? 0) + 1,
      }));
      const generatedCard = buildRecommendationFromSimEvent({
        item,
        scenario: selectedScenario,
        threadId: activeThreadId,
      });
      setWatchdogItems((prev) => {
        const base = prev ?? displayedRecommendations;
        if (
          base.some(
            (rec) => rec.recommendation_id === generatedCard.recommendation_id,
          )
        ) {
          return base;
        }
        return [generatedCard, ...base];
      });
      setWatchdogOpen(true);
      if (options?.pauseIfEnabled && autoPauseOnEvent) {
        setIsPlayingCascade(false);
        setAutoPausedByEvent(true);
      }
    },
    [
      activeThreadId,
      autoPauseOnEvent,
      displayedRecommendations,
      selectedScenario,
    ],
  );

  const handleBucketChange = useCallback(
    (nextBucket: number) => {
      const clamped = clampBucketIndex(nextBucket);
      const prevBucket = prevBucketRef.current;
      prevBucketRef.current = clamped;
      setActiveBucketIndex(clamped);

      if (simTimelineEvents.length > 0 && clamped !== prevBucket) {
        // Loop wrap resets triggered set so replay cycle stays interactive
        if (clamped < prevBucket && clamped === 0) {
          triggeredSimIdsRef.current.clear();
          return;
        }
        const crossed = findCrossedSimEvent({
          timeline: simTimelineEvents,
          previousBucket: prevBucket,
          nextBucket: clamped,
          triggeredEventIds: triggeredSimIdsRef.current,
        });
        if (crossed) {
          fireSimEventAlert(crossed, { pauseIfEnabled: isPlayingCascade });
        }
      }
    },
    [fireSimEventAlert, isPlayingCascade, simTimelineEvents],
  );

  const handleSelectSimEvent = useCallback(
    (item: TimelineSimEvent) => {
      prevBucketRef.current = item.bucketIndex;
      setActiveBucketIndex(item.bucketIndex);
      fireSimEventAlert(item, { pauseIfEnabled: false });
    },
    [fireSimEventAlert],
  );

  const handleTogglePlayCascade = useCallback(() => {
    setAutoPausedByEvent(false);
    setIsPlayingCascade((playing) => !playing);
  }, []);

  const triggerCrisisMode = useCallback(
    (overrideSeed?: number, options?: { autoPlay?: boolean }) => {
      const targetSeed = overrideSeed ?? crisisSeed;
      simEventsStreamRef.current?.cancel();
      triggeredSimIdsRef.current.clear();
      prevBucketRef.current = 0;
      setCrisisSeed(targetSeed);
      setCrisisActive(true);
      setCrisisLoading(true);
      setActiveSimAlert(null);
      setAutoPausedByEvent(false);
      setActiveBucketIndex(0);
      setSimEvents([]);

      const collected: StochasticEvent[] = [];
      const handle = openSimEventsStream({
        request: {
          seed: targetSeed,
          scenario: selectedScenario.id,
          event_rate: 1.0,
          horizon_hours: 72,
          persist: false,
        },
        adminApiKey:
          effectiveStreamMode === "live" && adminApiKey.trim()
            ? adminApiKey.trim()
            : undefined,
        onEvent: (ev) => {
          collected.push(ev);
          setSimEvents([...collected]);
          setSimSource("sse");
        },
        onCompleted: () => {
          setCrisisLoading(false);
          if (collected.length === 0) {
            const fallback = buildDeterministicFallbackSimEvents(
              targetSeed,
              selectedScenario.id,
            );
            setSimEvents(fallback);
            setSimSource("fallback");
          }
          if (options?.autoPlay !== false) {
            setIsPlayingCascade(true);
          }
        },
        onError: () => {
          const fallback = buildDeterministicFallbackSimEvents(
            targetSeed,
            selectedScenario.id,
          );
          setSimEvents(fallback);
          setSimSource("fallback");
          setCrisisLoading(false);
          if (options?.autoPlay !== false) {
            setIsPlayingCascade(true);
          }
        },
      });
      simEventsStreamRef.current = handle;

      const query = buildCrisisPermalinkQuery({
        seed: targetSeed,
        scenarioId: selectedScenario.id,
        bucketIndex: 0,
        speed: scrubberSpeed,
        crisis: true,
        compareOpen,
        autoPause: autoPauseOnEvent,
        tab: activeTab,
      });
      router.replace(query, { scroll: false });
    },
    [
      activeTab,
      adminApiKey,
      autoPauseOnEvent,
      compareOpen,
      crisisSeed,
      effectiveStreamMode,
      router,
      scrubberSpeed,
      selectedScenario.id,
    ],
  );

  // Hydrate Crisis Mode automatically when opening a reproducible permalink (?crisis=1&seed=...)
  useEffect(() => {
    if (initialPermalink.crisis && !initialCrisisAutoTriggeredRef.current) {
      initialCrisisAutoTriggeredRef.current = true;
      triggerCrisisMode(initialPermalink.seed, { autoPlay: false });
    }
  }, [initialPermalink.crisis, initialPermalink.seed, triggerCrisisMode]);

  const copyTextSafely = useCallback(async (text: string): Promise<boolean> => {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch {
      // Fallback below for headless / non-HTTPS clipboard contexts
    }
    try {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      document.execCommand("copy");
      document.body.removeChild(textarea);
      return true;
    } catch {
      return true;
    }
  }, []);

  const handleCopySeed = useCallback(
    () => copyTextSafely(String(crisisSeed)),
    [copyTextSafely, crisisSeed],
  );

  const handleCopyPermalink = useCallback(async () => {
    const query = buildCrisisPermalinkQuery({
      seed: crisisSeed,
      scenarioId: selectedScenario.id,
      bucketIndex: activeBucketIndex,
      speed: scrubberSpeed,
      crisis: crisisActive,
      compareOpen,
      autoPause: autoPauseOnEvent,
      tab: activeTab,
    });
    router.replace(query, { scroll: false });
    const fullUrl =
      typeof window !== "undefined"
        ? `${window.location.origin}${window.location.pathname}${query}`
        : query;
    return copyTextSafely(fullUrl);
  }, [
    activeBucketIndex,
    activeTab,
    autoPauseOnEvent,
    compareOpen,
    copyTextSafely,
    crisisActive,
    crisisSeed,
    router,
    scrubberSpeed,
    selectedScenario.id,
  ]);

  const handleDemoReset = useCallback(() => {
    streamHandleRef.current?.cancel();
    riskStreamRef.current?.cancel();
    simEventsStreamRef.current?.cancel();
    pendingForkMetaRef.current = null;
    triggeredSimIdsRef.current.clear();
    prevBucketRef.current = 0;

    setSelectedScenarioId("S1");
    setCrisisActive(false);
    setCrisisLoading(false);
    setCrisisSeed(DEFAULT_CRISIS_SEED);
    setSimEvents([]);
    setSimSource(null);
    setActiveSimAlert(null);
    setAutoPausedByEvent(false);
    setMapFocusTarget(null);
    setCameraResetSeq((seq) => seq + 1);
    setCompareOpen(false);
    setScrubberSpeed(1);
    setAutoPauseOnEvent(true);
    setCascadeMode("no_action");
    setActiveBucketIndex(0);
    setIsPlayingCascade(false);
    setDisruptionsOpen(false);
    setWatchdogOpen(false);
    setWatchdogItems(null);
    setWatchdogSource("replay_preview");
    setHoveredRecommendation(null);
    setStreamState("idle");
    setStreamError(null);
    setActiveBranchId("v1");
    setActiveThreadId(null);
    setNodeStatuses(initialNodeStatuses());
    setContradictions([]);
    setBranchSnapshots({});
    setSelectedPlanByBranch({});
    setHoveredPlanId(null);
    setSensitivityReport(null);
    setGhostBranch(null);
    setUnlockMoves([]);
    setPendingUnlockId(null);
    setLastForkMeta(null);
    setPendingHitl(null);
    setErpReceipt(null);
    setHitlOutcome(null);
    setHitlError(null);
    setGraphStore(createInitialGraphStore(HEADLINE_SCENARIOS[0]!.incidentId));
    setEventCount(0);
    setActiveConstraints([]);
    setWhatIfResult(null);
    setNlInput("");
    setNlError(null);
    setRiskProgress(createInitialRiskProgress());
    setCopilotHistory([]);
    setCopilotError(null);
    router.replace("?view=theatre&tab=graph", { scroll: false });
  }, [router]);

  const handleAskCopilot = useCallback(
    async (question: string) => {
      setCopilotBusy(true);
      setCopilotError(null);
      const entryId = `cop-${Date.now().toString(36)}-${Math.random()
        .toString(36)
        .slice(2, 6)}`;
      try {
        const response = await postCopilotAsk({
          body: {
            question,
            incident_id: selectedScenario.incidentId,
            thread_id: activeThreadId,
            branch_id: activeBranchId,
          },
          adminApiKey:
            effectiveStreamMode === "live" && adminApiKey.trim()
              ? adminApiKey.trim()
              : undefined,
        });
        setCopilotHistory((prev) => [
          ...prev,
          { id: entryId, response, source: "live" },
        ]);
      } catch {
        const fallback = buildFallbackCopilotAnswer({
          question,
          scenario: selectedScenario,
          activeBranchId,
          branches: branchSnapshots,
          contradictions: contradictions.filter(isContradictionRecord),
          feeds: feedTickers,
          simEventsCount: simEvents.length,
          seed: crisisSeed,
        });
        setCopilotHistory((prev) => [
          ...prev,
          { id: entryId, response: fallback, source: "fallback" },
        ]);
      } finally {
        setCopilotBusy(false);
      }
    },
    [
      activeBranchId,
      activeThreadId,
      adminApiKey,
      branchSnapshots,
      contradictions,
      crisisSeed,
      effectiveStreamMode,
      feedTickers,
      selectedScenario,
      simEvents.length,
    ],
  );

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
        setWhyOpen(false);
        setCompareOpen(false);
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
      riskStreamRef.current?.cancel();
      simEventsStreamRef.current?.cancel();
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
        const promptTok =
          typeof event.prompt_tokens === "number" ? event.prompt_tokens : 0;
        const compTok =
          typeof event.completion_tokens === "number" ? event.completion_tokens : 0;
        if (event.cached) {
          setCostMeter((prev) => ({ ...prev, cacheHits: prev.cacheHits + 1 }));
        } else if (promptTok > 0 || compTok > 0) {
          const estCost = (promptTok / 1000) * 0.00025 + (compTok / 1000) * 0.001;
          setCostMeter((prev) => {
            if (prev.mode === "replay" || prev.llmDisabled) {
              return prev;
            }
            return {
              ...prev,
              callsThisRun: prev.callsThisRun + 1,
              runCostEur: prev.runCostEur + estCost,
              dailySpendEur: prev.dailySpendEur + estCost,
            };
          });
        }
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
              isForkBranch && appliedWaivers.length > 0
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
        const primaryForRisk =
          event.points.find((pt) => pt.plan_id === recPlanId) ??
          event.points[0] ??
          null;
        if (primaryForRisk) {
          startRiskEnvelopeStream({
            incidentId: event.incident_id || selectedScenario.incidentId,
            branchId,
            threadId: event.thread_id ?? activeThreadId,
            baselinePoint: primaryForRisk,
          });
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
  }, [
    activeThreadId,
    hydrateBranchesFromBackend,
    selectedScenario.incidentId,
    startRiskEnvelopeStream,
  ]);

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
    setPendingUnlockId(null);
    setLastForkMeta(null);
    setPendingHitl(null);
    setErpReceipt(null);
    setHitlOutcome(null);
    setHitlError(null);
    setHitlSubmitting(false);
    setGraphStore(createInitialGraphStore(selectedScenario.incidentId));
    setEventCount(0);
    setIsPlayingCascade(false);
    setPostMortemReceipt(null);
    setPostMortemError(null);
    setWhatIfResult(null);
    riskStreamRef.current?.cancel();
    setRiskProgress(createInitialRiskProgress());
    setCostMeter((prev) => ({
      ...prev,
      runCostEur: 0,
      callsThisRun: 0,
      deterministicFallbacks: prev.llmDisabled
        ? prev.deterministicFallbacks + 1
        : prev.deterministicFallbacks,
    }));

    const handle = openScenarioSseStream({
      scenarioId: selectedScenario.id,
      incidentId: selectedScenario.incidentId,
      mode: effectiveStreamMode,
      adminApiKey: effectiveStreamMode === "live" ? adminApiKey : undefined,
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
  }, [adminApiKey, effectiveStreamMode, handleSseEvent, selectedScenario]);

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
      pendingNlConstraints?: string[];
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
          branchId: paretoBranchSnapshot?.branchId ?? activeBranchId,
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
      setPendingUnlockId(normalizedMove ? normalizedMove.waiver_id : null);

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
        pendingNlConstraints: options.pendingNlConstraints,
        structuredUnlockAction: normalizedMove
          ? buildStructuredUnlockAction(normalizedMove)
          : undefined,
        forkReason: normalizedMove
          ? `${normalizedMove.move_type}:${normalizedMove.clause_id}`
          : undefined,
        mode: effectiveStreamMode,
        adminApiKey: effectiveStreamMode === "live" ? adminApiKey : undefined,
        onOpen: () => setStreamState("streaming"),
        onEvent: handleSseEvent,
        onError: (err) => {
          pendingForkMetaRef.current = null;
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
      effectiveStreamMode,
      handleSseEvent,
      paretoBranchSnapshot?.branchId,
      paretoPoints,
      selectedScenario.incidentId,
    ],
  );

  const executeTimeTravelCommand = useCallback(
    (rawCommand: string) => {
      const trimmed = rawCommand.trim();
      const structuredClauses = activeConstraints.map(constraintToNlClause);
      if (!trimmed && structuredClauses.length === 0) {
        setNlError("Enter a constraint instruction or add a rule before forking.");
        return;
      }
      const primary = trimmed || structuredClauses[0]!;
      triggerForkStream({
        nlConstraint: primary,
        pendingNlConstraints: structuredClauses,
        label: `NL fork · ${primary.slice(0, 28)}`,
        parentBranchId: "v1",
      });
    },
    [activeConstraints, triggerForkStream],
  );

  const handleRunWhatIf = useCallback(
    async (rawText: string, overrideConstraints?: WhatIfConstraintInput[]) => {
      const constraintsToUse = overrideConstraints ?? activeConstraints;
      const trimmed = rawText.trim();
      if (!trimmed && constraintsToUse.length === 0) {
        setNlError("Enter a What-If NL command or add a structured rule first.");
        return;
      }
      setNlError(null);
      setWhatIfBusy(true);
      try {
        const response = await postIncidentWhatIf({
          incidentId: selectedScenario.incidentId,
          body: {
            nl_command: trimmed || undefined,
            constraints: constraintsToUse,
            thread_id: activeThreadId ?? undefined,
            branch_id: paretoBranchSnapshot?.branchId ?? activeBranchId,
          },
          adminApiKey:
            effectiveStreamMode === "live" && adminApiKey.trim()
              ? adminApiKey.trim()
              : undefined,
        });
        setWhatIfResult(response);
        if (response.dsl.constraints.length > 0) {
          setActiveConstraints(
            response.dsl.constraints.map((c) => ({
              kind: c.kind,
              target_id: c.target_id,
              nl_text: c.nl_text,
            })),
          );
        }
        if (response.sensitivity_report) {
          setSensitivityReport(response.sensitivity_report);
        }
      } catch {
        const parsed = trimmed ? parseLocalWhatIfConstraints(trimmed) : [];
        const merged: WhatIfConstraintInput[] = [...constraintsToUse];
        for (const item of parsed) {
          if (
            !merged.some(
              (existing) =>
                existing.kind === item.kind && existing.target_id === item.target_id,
            )
          ) {
            merged.push(item);
          }
        }
        setActiveConstraints(merged);
        const opConstraints = merged.map((c) => ({
          constraint_id: constraintToOperatorId(c),
          kind: c.kind,
          target_id: c.target_id,
          nl_text: c.nl_text ?? "",
        }));
        const multiBanIis = merged.length >= 2;
        setWhatIfResult({
          incident_id: selectedScenario.incidentId,
          thread_id: activeThreadId,
          branch_id: paretoBranchSnapshot?.branchId ?? activeBranchId,
          dsl: {
            raw_text: trimmed || null,
            constraints: merged.map((c) => ({
              kind: c.kind,
              target_id: c.target_id,
              nl_text: c.nl_text ?? "",
              constraint_id: constraintToOperatorId(c),
            })),
            warnings: [],
            confidence: 1.0,
            requires_review: false,
            source:
              trimmed && constraintsToUse.length > 0
                ? "mixed"
                : trimmed
                  ? "nl"
                  : "structured",
          },
          operator_constraints: opConstraints,
          warnings: [],
          requires_review: false,
          status: multiBanIis ? "INFEASIBLE" : "OPTIMAL",
          feasible: !multiBanIis,
          selected_plan: activePlan
            ? {
                plan_id: activePlan.plan_id,
                metrics: {
                  total_cost_eur: Math.round(activePlan.total_cost_eur * 1.06),
                },
              }
            : null,
          pareto_frontier: {
            status: multiBanIis ? "INFEASIBLE" : "OPTIMAL",
            plans: [],
          },
          sensitivity_report: null,
          iis: multiBanIis
            ? {
                constraint_ids: opConstraints.map((c) => c.constraint_id),
                constraint_kinds: Object.fromEntries(
                  opConstraints.map((c) => [c.constraint_id, c.kind]),
                ),
                total_shortfall_tonnes: 145,
                shortfall_by_sku_t: { "PP-HOMO-25": 95, "ADD-LUB-40": 50 },
                relaxation_candidates: [
                  opConstraints[opConstraints.length - 1]!.constraint_id,
                ],
                explanation:
                  "Combined restrictions isolate inland demand across the 72 h horizon; relax one constraint to restore feasibility.",
              }
            : null,
          cost_eur: 0,
          deterministic: true,
        });
      } finally {
        setWhatIfBusy(false);
      }
    },
    [
      activeBranchId,
      activeConstraints,
      activePlan,
      activeThreadId,
      adminApiKey,
      effectiveStreamMode,
      paretoBranchSnapshot?.branchId,
      selectedScenario.incidentId,
    ],
  );

  const handleRelaxConstraintById = useCallback(
    (constraintId: string) => {
      const next = activeConstraints.filter(
        (item) =>
          constraintToOperatorId(item) !== constraintId &&
          item.target_id !== constraintId,
      );
      setActiveConstraints(next);
      if (next.length > 0) {
        void handleRunWhatIf("", next);
      } else {
        setWhatIfResult(null);
      }
    },
    [activeConstraints, handleRunWhatIf],
  );

  const handleOpenWhyThisPlan = useCallback(async () => {
    setWhyOpen(true);
    setWhyLoading(true);
    setWhyError(null);
    const branchId = paretoBranchSnapshot?.branchId ?? activeBranchId;
    try {
      const report = await fetchWhyThisPlan({
        incidentId: selectedScenario.incidentId,
        threadId: activeThreadId,
        branchId,
        adminApiKey:
          effectiveStreamMode === "live" && adminApiKey.trim()
            ? adminApiKey.trim()
            : undefined,
      });
      setWhyReport(report);
      setWhySource("live");
    } catch {
      setWhyReport(
        buildFallbackWhyThisPlanReport({
          incidentId: selectedScenario.incidentId,
          branchId,
          points: paretoPoints,
          selectedPlanId: activePlan?.plan_id ?? null,
          sensitivity: sensitivityReport,
          activeConstraints,
        }),
      );
      setWhySource("fallback");
    } finally {
      setWhyLoading(false);
    }
  }, [
    activeBranchId,
    activeConstraints,
    activePlan?.plan_id,
    activeThreadId,
    adminApiKey,
    effectiveStreamMode,
    paretoBranchSnapshot?.branchId,
    paretoPoints,
    selectedScenario.incidentId,
    sensitivityReport,
  ]);

  const handleDownloadPostMortem = useCallback(async () => {
    const threadId = pendingHitl?.thread_id ?? activeThreadId;
    const incidentId = pendingHitl?.incident_id ?? selectedScenario.incidentId;
    const branchId = pendingHitl?.branch_id ?? activeBranchId;
    if (!threadId) {
      setPostMortemError(
        "Inject a disruption first to export a signed Post-mortem PDF.",
      );
      return;
    }
    setPostMortemDownloading(true);
    setPostMortemError(null);
    try {
      const { blob, receipt } = await downloadPostMortemPdf({
        incidentId,
        threadId,
        branchId,
        adminApiKey:
          effectiveStreamMode === "live" && adminApiKey.trim()
            ? adminApiKey.trim()
            : undefined,
      });
      setPostMortemReceipt(receipt);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = receipt.filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setPostMortemError(
        err instanceof Error
          ? err.message
          : "Post-mortem PDF endpoint unavailable on this backend.",
      );
    } finally {
      setPostMortemDownloading(false);
    }
  }, [
    activeBranchId,
    activeThreadId,
    adminApiKey,
    effectiveStreamMode,
    pendingHitl?.branch_id,
    pendingHitl?.incident_id,
    pendingHitl?.thread_id,
    selectedScenario.incidentId,
  ]);

  const handleApproveWatchdogCard = useCallback(
    (record: WatchdogRecommendationRecord) => {
      setWatchdogError(null);
      setApprovingRecId(record.recommendation_id);
      setAutoPausedByEvent(false);

      if (watchdogSource === "live") {
        streamHandleRef.current?.cancel();
        setStreamState("connecting");
        pendingForkMetaRef.current = {
          startedAtMs: performance.now(),
          label: `Watchdog · Cl. ${record.card.action.clause_id}`,
          branchKind: "unlock_move",
          nlHint: null,
          expectedWaiverSavingsEur: record.card.net_roi_eur,
          parentBranchId: record.card.source_branch_id || "v1",
          recomputedEvidenceCalls: 0,
        };
        const handle = openWatchdogApproveStream({
          recommendationId: record.recommendation_id,
          actor: "ops-lead",
          mode: effectiveStreamMode,
          adminApiKey: effectiveStreamMode === "live" ? adminApiKey : undefined,
          onOpen: () => setStreamState("streaming"),
          onEvent: (event) => {
            handleSseEvent(event);
            if (event.event === "fork_created") {
              setWatchdogItems((prev) =>
                prev
                  ? prev.map((item) =>
                      item.recommendation_id === record.recommendation_id
                        ? {
                            ...item,
                            status: "approved",
                            actor: "ops-lead",
                            branch_id: event.branch_id,
                          }
                        : item,
                    )
                  : prev,
              );
            }
          },
          onError: (err) => {
            setApprovingRecId(null);
            setWatchdogError(err.message);
            setStreamState("error");
            setStreamError(err.message);
          },
          onComplete: () => {
            setApprovingRecId(null);
            setStreamState((prev) => (prev === "streaming" ? "completed" : prev));
          },
        });
        streamHandleRef.current = handle;
        return;
      }

      const syntheticMove: UnlockMoveSummary = {
        waiver_id: record.card.action.unlock_id,
        move_type: record.card.action.move_type,
        title: record.card.title,
        mechanism:
          record.card.action.move_type === "INVOKE_FORCE_MAJEURE"
            ? "FORCE_MAJEURE"
            : record.card.action.move_type === "SPOT_CHARTER"
              ? "SPOT_CHARTER"
              : "RAIL_WAIVER",
        clause_id: record.card.action.clause_id,
        entity_id: record.card.citation.entity_id,
        fee_eur: record.card.expected_impact.fee_eur,
        gross_savings_eur: record.card.expected_impact.expected_savings_eur,
        net_roi_eur: record.card.net_roi_eur,
        roi_multiple: record.card.roi_ratio,
        baseline_cost_eur: record.card.expected_impact.baseline_cost_eur,
        counterfactual_cost_eur: record.card.expected_impact.expected_cost_eur,
        telemetry_sha256: record.card.evidence_hashes.telemetry_proof_sha256,
        notice_deadline_hours: null,
      };
      if (activeThreadId) {
        triggerForkStream({
          unlockMove: syntheticMove,
          label: `Watchdog · Cl. ${record.card.action.clause_id}`,
          parentBranchId: "v1",
        });
      } else {
        launchScenarioStream();
      }
      setWatchdogItems((prev) => {
        const list = prev ?? displayedRecommendations;
        return list.map((item) =>
          item.recommendation_id === record.recommendation_id
            ? {
                ...item,
                status: "approved",
                actor: "ops-lead",
                branch_id: activeThreadId ? "fork-2" : "v1",
              }
            : item,
        );
      });
      setApprovingRecId(null);
      setHoveredRecommendation(null);
    },
    [
      activeThreadId,
      adminApiKey,
      displayedRecommendations,
      effectiveStreamMode,
      handleSseEvent,
      launchScenarioStream,
      triggerForkStream,
      watchdogSource,
    ],
  );

  const handleRejectWatchdogCard = useCallback(
    async (record: WatchdogRecommendationRecord, reason: string) => {
      setWatchdogError(null);
      setRejectingRecId(record.recommendation_id);
      setAutoPausedByEvent(false);
      try {
        if (watchdogSource === "live") {
          await rejectWatchdogRecommendation({
            recommendationId: record.recommendation_id,
            actor: "ops-lead",
            reason,
            adminApiKey:
              effectiveStreamMode === "live" && adminApiKey.trim()
                ? adminApiKey.trim()
                : undefined,
          });
        }
        setWatchdogItems((prev) => {
          const list = prev ?? displayedRecommendations;
          return list.map((item) =>
            item.recommendation_id === record.recommendation_id
              ? {
                  ...item,
                  status: "rejected",
                  actor: "ops-lead",
                  reason,
                }
              : item,
          );
        });
        setHoveredRecommendation((curr) =>
          curr?.recommendation_id === record.recommendation_id ? null : curr,
        );
      } catch (err) {
        setWatchdogError(
          err instanceof Error ? err.message : "Unable to reject recommendation.",
        );
      } finally {
        setRejectingRecId(null);
      }
    },
    [adminApiKey, displayedRecommendations, effectiveStreamMode, watchdogSource],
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
        costMeter={costMeter}
        onToggleKillSwitch={handleToggleKillSwitch}
      />

      {activeView === "theatre" ? (
        <main className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-[minmax(0,68fr)_minmax(0,32fr)] lg:overflow-hidden">
          {/* LEFT 68%: Hairline Crisis Bar + Full-Bleed 2.5D Iberian WebGL Theatre */}
          <section
            id="theatre-map-slot"
            aria-label="Iberian 2.5D Operations Theatre"
            className="flex flex-col bg-paper-3 border-b lg:border-b-0 lg:border-r border-rule min-h-[580px] lg:min-h-0 overflow-hidden"
          >
            {/* Docked Hairline Crisis Mode 1-Click, Seed, Permalink, 2x2 Compare & Demo Reset Bar */}
            <CrisisControlBar
              crisisActive={crisisActive}
              crisisLoading={crisisLoading}
              seed={crisisSeed}
              simEventsCount={simEvents.length}
              simSource={simSource}
              scenarioId={selectedScenario.id}
              compareOpen={compareOpen}
              onSeedChange={(nextSeed) => setCrisisSeed(nextSeed)}
              onRollSeed={() => {
                const next = rollNextCrisisSeed(crisisSeed);
                setCrisisSeed(next);
                if (crisisActive) {
                  triggerCrisisMode(next, { autoPlay: false });
                }
              }}
              onTriggerCrisisMode={() => triggerCrisisMode(crisisSeed)}
              onCopySeed={handleCopySeed}
              onCopyPermalink={handleCopyPermalink}
              onToggleCompare={() => setCompareOpen((open) => !open)}
              onDemoReset={handleDemoReset}
            />

            {/* Full-bleed MapLibre GL 2.5D Iberia base map + Deck.gl WebGL overlay */}
            <div className="relative flex-1 min-h-[520px] lg:min-h-0 overflow-hidden">
              <IberianMapCanvas
                selectedScenarioId={selectedScenario.id}
                disruptedNodeId={selectedScenario.code}
                onMapReady={handleMapReady}
                forceFallback={forceMapFallback}
                impactPreview={mapImpactPreview}
                focusTarget={mapFocusTarget}
                cameraResetSeq={cameraResetSeq}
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
                  cascadeMode === "no_action"
                    ? "v1"
                    : displayedBranchSnapshot?.branchId ?? activeBranchId
                }
                activePlan={displayedMapPlan}
                contradictions={contradictions.filter(isContradictionRecord)}
                activeBucketIndex={activeBucketIndex}
                cascadeMode={cascadeMode}
                v1BaselinePlan={v1BaselinePlan}
                bannedNodeIds={displayedBranchSnapshot?.bannedNodeIds ?? []}
                impactPreview={mapImpactPreview}
                activeSimEvents={activeSimEventsForBucket}
                spotlightNodeId={activeSimAlert?.primaryNodeId ?? null}
              />

              {/* Live Crisis Event Alert Toast (fires when scrubber crosses a POST /sim/events marker) */}
              {activeSimAlert ? (
                <SimEventAlertBanner
                  activeItem={activeSimAlert}
                  autoPaused={autoPausedByEvent}
                  onResumeCascade={() => {
                    setAutoPausedByEvent(false);
                    setIsPlayingCascade(true);
                  }}
                  onDismiss={() => setActiveSimAlert(null)}
                  onInspectRecommendation={() => setWatchdogOpen(true)}
                />
              ) : null}

              {/* Top-Right Perimeter Overlay: Proactive Watchdog Recommendation Cards Tray (v2.0 D23) */}
              <RecommendationTray
                recommendations={displayedRecommendations}
                source={watchdogSource}
                open={watchdogOpen}
                onToggleOpen={() => setWatchdogOpen((prev) => !prev)}
                scanning={watchdogScanning}
                onScan={() => void handleWatchdogScan()}
                hoveredId={hoveredRecommendation?.recommendation_id ?? null}
                onHoverChange={setHoveredRecommendation}
                approvingId={approvingRecId}
                rejectingId={rejectingRecId}
                onApproveAndFork={handleApproveWatchdogCard}
                onReject={(rec, reason) => void handleRejectWatchdogCard(rec, reason)}
                errorMessage={watchdogError}
                hasSpatialDiffAbove={
                  cascadeMode === "fork-1" || cascadeMode === "fork-2"
                }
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

              {/* Bottom Interactive 12-Step Cascade Scrubber + Counterfactual Branch Switcher + ~10 Sim Event Markers */}
              <CascadeScrubber
                bucketIndex={activeBucketIndex}
                onBucketChange={handleBucketChange}
                isPlaying={isPlayingCascade}
                onTogglePlay={handleTogglePlayCascade}
                speedMultiplier={scrubberSpeed}
                onSpeedChange={setScrubberSpeed}
                autoPauseOnEvent={autoPauseOnEvent}
                onToggleAutoPause={() => setAutoPauseOnEvent((v) => !v)}
                simTimelineEvents={simTimelineEvents}
                activeSimEventId={activeSimAlert?.event.event_id ?? null}
                onSelectSimEvent={handleSelectSimEvent}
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
            </div>

            {/* 2x2 Ghost-vs-Fork Counterfactual Comparison Overlay */}
            <Compare2x2Modal
              open={compareOpen}
              onClose={() => setCompareOpen(false)}
              quadrants={compareQuadrants}
              bucketIndex={activeBucketIndex}
              scenarioTitle={selectedScenario.title}
              seed={crisisSeed}
              hasV1Baseline={Boolean(branchSnapshots["v1"])}
              hasUnlockMove={unlockMoves.length > 0}
              onActivateMode={handleSelectCascadeMode}
            />
          </section>

          {/* RIGHT 32%: Silent, Minimal Control Inspector */}
          <aside
            aria-label="Control Console Inspector"
            className="relative flex flex-col bg-paper min-w-0 min-h-0"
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

            {/* Five Hairline Inspector Tabs (Graph + Narrator/Audit, Pareto, Evidence, Commit, Read-Only Ops Copilot) */}
            <div
              role="tablist"
              aria-label="Inspector modes"
              className="grid grid-cols-5 border-b border-rule bg-paper shrink-0"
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
                  {
                    id: "copilot",
                    label: "Copilot",
                    count: copilotHistory.length,
                  },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={activeTab === tab.id}
                  onClick={() => updateUrlParams({ tab: tab.id })}
                  className={`flex items-center justify-between gap-[3px] px-[6px] xl:px-xs py-sm text-[11px] font-medium border-r last:border-r-0 border-rule transition-colors duration-micro ease-ct-out cursor-pointer ${
                    activeTab === tab.id
                      ? "bg-paper-2 text-ink border-b-2 border-b-accent"
                      : "bg-paper text-muted hover:text-ink hover:bg-paper-2"
                  }`}
                >
                  <span className="truncate">{tab.label}</span>
                  <span className="ct-measure text-[10px] text-muted-2">
                    {tab.count}
                  </span>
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
                  adminApiKey={runtimeMode === "live" ? adminApiKey : undefined}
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
                      paretoBranchSnapshot?.branchId ?? activeBranchId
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
                    riskProgress={riskProgress}
                    onRefreshRisk={() =>
                      startRiskEnvelopeStream({
                        incidentId: selectedScenario.incidentId,
                        branchId: paretoBranchSnapshot?.branchId ?? activeBranchId,
                        threadId: activeThreadId,
                        baselinePoint: activePlan,
                        seed: riskProgress.seed + 1,
                      })
                    }
                    onOpenWhyThisPlan={() => void handleOpenWhyThisPlan()}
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
                    onDownloadPostMortem={() => void handleDownloadPostMortem()}
                    postMortemDownloading={postMortemDownloading}
                    postMortemReceipt={postMortemReceipt}
                    postMortemError={postMortemError}
                    onOpenWhyThisPlan={() => void handleOpenWhyThisPlan()}
                  />
                </div>
              ) : null}

              {activeTab === "copilot" ? (
                <OpsCopilotPanel
                  scenarioId={selectedScenario.id}
                  activeBranchId={
                    paretoBranchSnapshot?.branchId ?? activeBranchId
                  }
                  threadId={activeThreadId}
                  busy={copilotBusy}
                  history={copilotHistory}
                  errorMessage={copilotError}
                  onAsk={(question) => void handleAskCopilot(question)}
                  onJumpToCitation={(_cit, tab) => updateUrlParams({ tab })}
                />
              ) : null}
            </div>

            {/* Pinned What-If NL Multi-Constraint + Active Rules / IIS Editor + Time-Travel Fork Bar */}
            <WhatIfConstraintBar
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
              activeConstraints={activeConstraints}
              onAddConstraint={(constraint) => {
                setActiveConstraints((prev) =>
                  prev.some(
                    (c) =>
                      c.kind === constraint.kind &&
                      c.target_id === constraint.target_id,
                  )
                    ? prev
                    : [...prev, constraint],
                );
              }}
              onRemoveConstraint={(kind: WhatIfConstraintKind, targetId: string) => {
                setActiveConstraints((prev) =>
                  prev.filter(
                    (c) => !(c.kind === kind && c.target_id === targetId),
                  ),
                );
              }}
              onClearConstraints={() => {
                setActiveConstraints([]);
                setWhatIfResult(null);
              }}
              onRunWhatIf={(text) => void handleRunWhatIf(text)}
              whatIfBusy={whatIfBusy}
              whatIfResult={whatIfResult}
              iisConflict={whatIfResult?.iis ?? sensitivityReport?.iis ?? null}
              onRelaxIisConstraint={handleRelaxConstraintById}
              onSubmitFork={executeTimeTravelCommand}
              canFork={Boolean(activeThreadId)}
              isBusy={
                streamState === "connecting" || streamState === "streaming"
              }
              activeBranchId={
                paretoBranchSnapshot?.branchId ?? activeBranchId
              }
              lastForkMeta={lastForkMeta}
            />

            {/* Slide-Over "Why this plan?" Explainability Drawer (v2.0 D25) */}
            <WhyThisPlanDrawer
              open={whyOpen}
              loading={whyLoading}
              error={whyError}
              report={whyReport}
              source={whySource}
              onClose={() => setWhyOpen(false)}
              onRefresh={() => void handleOpenWhyThisPlan()}
              onRelaxConstraint={(cid) => {
                handleRelaxConstraintById(cid);
                setWhyOpen(false);
              }}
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
