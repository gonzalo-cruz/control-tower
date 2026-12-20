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
  type RunOutcome,
  type ScenarioId,
  type StreamConnectionState,
  type UnlockMoveInput,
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
  selectBranch,
  type GraphStoreState,
} from "@/lib/graph-state";
import {
  getUnlockMoveId,
  getUnlockMoveLabel,
  isBackendUnlockMove,
} from "@/lib/forensics";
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
import { DiffCommitPanel } from "@/components/inspector/DiffCommitPanel";
import { ForensicEvidencePanel } from "@/components/inspector/ForensicEvidencePanel";
import { CtButton, CtStateFrame } from "@/components/ui/Primitives";

const EUR_FORMATTER = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 0,
});

const DEFAULT_VALENCIA_FORK_CMD = "No uses el almacén de Valencia";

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
  const [lakehouseError, setLakehouseError] = useState<string | null>(null);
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
  const [unlockMoves, setUnlockMoves] = useState<UnlockMoveInput[]>([]);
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

  const paretoPoints = useMemo(
    () => displayedBranchSnapshot?.paretoPoints ?? v1BranchSnapshot?.paretoPoints ?? [],
    [displayedBranchSnapshot, v1BranchSnapshot],
  );

  const activePlan = useMemo(() => {
    if (!displayedBranchSnapshot) {
      return null;
    }
    const chosenId =
      selectedPlanByBranch[displayedBranchSnapshot.branchId] ??
      displayedBranchSnapshot.selectedPlanId;
    return (
      displayedBranchSnapshot.paretoPoints.find((pt) => pt.plan_id === chosenId) ??
      displayedBranchSnapshot.paretoPoints[0] ??
      null
    );
  }, [displayedBranchSnapshot, selectedPlanByBranch]);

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
    const timeout = window.setTimeout(() => controller.abort(), 6000);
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
      case "node_started":
        setNodeStatuses((prev) => ({
          ...prev,
          [event.node]: event.cached ? "cached" : "running",
        }));
        break;
      case "node_completed":
        setNodeStatuses((prev) => ({
          ...prev,
          [event.node]: event.cached ? "cached" : "completed",
        }));
        break;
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
      case "fork_created":
        setActiveBranchId(event.branch_id);
        setPendingHitl(null);
        setErpReceipt(null);
        setHitlOutcome(null);
        setHitlError(null);
        setHitlSubmitting(false);
        if (pendingForkMetaRef.current) {
          pendingForkMetaRef.current = {
            ...pendingForkMetaRef.current,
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
          optimizer_node: "pending",
          waiver_arbitrage_node: "pending",
          verifier_guardrail: "pending",
          dry_run_diff: "pending",
          hitl_approval: "pending",
          erp_executor: "pending",
        }));
        break;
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
    setUnlockMoves([]);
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
      streamHandleRef.current?.cancel();
      setStreamState("connecting");
      setStreamError(null);
      setIsPlayingCascade(false);

      const parentId = options.parentBranchId ?? "v1";
      pendingForkMetaRef.current = {
        startedAtMs: performance.now(),
        label: options.label,
        branchKind: options.unlockMove ? "unlock_move" : "nl_constraint",
        nlHint: options.nlConstraint ?? null,
        expectedWaiverSavingsEur: options.unlockMove?.net_roi_eur ?? 0,
        parentBranchId: parentId,
        recomputedEvidenceCalls: 0,
      };

      const handle = openTimeTravelForkStream({
        incidentId: selectedScenario.incidentId,
        threadId: activeThreadId,
        parentBranchId: parentId,
        nlConstraint: options.nlConstraint,
        unlockWaiverId: options.unlockMove
          ? isBackendUnlockMove(options.unlockMove)
            ? options.unlockMove.unlock_id
            : options.unlockMove.waiver_id
          : undefined,
        unlockMoveType: options.unlockMove
          ? isBackendUnlockMove(options.unlockMove)
            ? options.unlockMove.move_type
            : options.unlockMove.mechanism
          : undefined,
        mode: runtimeMode,
        adminApiKey: runtimeMode === "live" ? adminApiKey : undefined,
        onOpen: () => setStreamState("streaming"),
        onEvent: handleSseEvent,
        onError: (err) => {
          pendingForkMetaRef.current = null;
          setStreamState("error");
          setStreamError(err.message);
        },
        onComplete: () => {
          setStreamState((prev) => (prev === "streaming" ? "completed" : prev));
        },
      });
      streamHandleRef.current = handle;
    },
    [
      activeThreadId,
      adminApiKey,
      handleSseEvent,
      runtimeMode,
      selectedScenario.incidentId,
    ],
  );

  const submitTimeTravel = useCallback(
    (event: React.FormEvent) => {
      event.preventDefault();
      const trimmed = nlInput.trim();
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
    [nlInput, triggerForkStream],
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
              activePlan={activePlan}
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
                <div id="pareto-unlocks-slot" className="h-full">
                  <CtStateFrame
                    state={inspectorDataState}
                    emptyTitle={selectedScenario.title}
                    emptyDescription={`${selectedScenario.primaryMechanism}. Open Disruptions or press Inject to compute the 3-axis MILP Pareto frontier and contractual waivers.`}
                    errorMessage={streamError}
                    onRetry={launchScenarioStream}
                  >
                    <div className="p-md flex flex-col gap-md">
                      <div>
                        <p className="text-xs text-muted mb-xs">
                          Pareto frontier (EUR / Delay h / Scope 3 tCO2e)
                        </p>
                        <div className="divide-y divide-rule border-t border-b border-rule">
                          {paretoPoints.map((pt) => {
                            const isSelectedPlan = pt.plan_id === activePlan?.plan_id;
                            return (
                              <button
                                key={pt.plan_id}
                                type="button"
                                onClick={() => {
                                  const targetBranchId =
                                    displayedBranchSnapshot?.branchId ?? "v1";
                                  setSelectedPlanByBranch((prev) => ({
                                    ...prev,
                                    [targetBranchId]: pt.plan_id,
                                  }));
                                }}
                                className={`w-full flex items-center justify-between py-xs px-xs text-left transition-colors duration-micro ease-ct-out cursor-pointer ${
                                  isSelectedPlan
                                    ? "bg-paper-2 border-l-2 border-l-accent-2"
                                    : "bg-transparent hover:bg-paper-2"
                                }`}
                              >
                                <span className="text-xs font-medium text-ink">
                                  {pt.anchor}
                                </span>
                                <span className="ct-measure text-xs text-ink-2">
                                  {EUR_FORMATTER.format(pt.total_cost_eur)} /{" "}
                                  {pt.total_delay_hours.toFixed(1)} h /{" "}
                                  {pt.total_scope3_tco2e.toFixed(1)} t
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>

                      {unlockMoves.length > 0 ? (
                        <div>
                          <p className="text-xs text-muted mb-xs">
                            Solver-proven waiver moves
                          </p>
                          <div className="divide-y divide-rule border-t border-b border-success">
                            {unlockMoves.map((move) => (
                              <div
                                key={getUnlockMoveId(move)}
                                className="py-sm flex items-center justify-between gap-sm"
                              >
                                <div>
                                  <p className="text-xs font-medium text-ink">
                                    {getUnlockMoveLabel(move)}
                                  </p>
                                  <p className="ct-measure text-xs text-success">
                                    Clause {move.clause_id} / Net{" "}
                                    {EUR_FORMATTER.format(move.net_roi_eur)}
                                  </p>
                                </div>
                                <CtButton
                                  variant="default"
                                  onClick={() =>
                                    triggerForkStream({
                                      unlockMove: move,
                                      label: `fork-2 · Clause ${move.clause_id} Unlock`,
                                      parentBranchId: "v1",
                                    })
                                  }
                                >
                                  Apply fork
                                </CtButton>
                              </div>
                            ))}
                          </div>
                        </div>
                      ) : null}
                    </div>
                  </CtStateFrame>
                </div>
              ) : null}

              {activeTab === "forensics" ? (
                <div id="forensic-evidence-slot">
                  <ForensicEvidencePanel
                    contradictions={contradictions}
                    unlockMoves={unlockMoves}
                    scenarioId={selectedScenario.id}
                    scenarioTitle={selectedScenario.title}
                    dataState={inspectorDataState}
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

            {/* Pinned Time-Travel Counterfactual Fork Prompt */}
            <form
              onSubmit={submitTimeTravel}
              className="border-t border-rule bg-paper-2 px-md py-sm flex flex-col gap-2xs shrink-0"
              noValidate
            >
              <label
                htmlFor="ct-time-travel-input"
                className="text-xs text-muted"
              >
                Time-Travel fork (ES / EN)
              </label>
              <div className="flex items-stretch gap-xs">
                <input
                  id="ct-time-travel-input"
                  type="text"
                  value={nlInput}
                  onChange={(e) => {
                    setNlInput(e.target.value);
                    if (nlError) {
                      setNlError(null);
                    }
                  }}
                  aria-invalid={nlError ? "true" : undefined}
                  aria-describedby="ct-time-travel-helper"
                  placeholder="No uses el almacén de Valencia"
                  className="ct-input"
                />
                <CtButton type="submit" variant="default">
                  Fork
                </CtButton>
              </div>
              <p
                id="ct-time-travel-helper"
                className={`text-xs min-h-[1.125rem] ${
                  nlError ? "text-error" : "text-muted-2"
                }`}
              >
                {nlError ?? "Forks at evidence_join with 0 SQL or RAG recalls."}
              </p>
            </form>
          </aside>
        </main>
      ) : (
        /* FORENSICS WORKBENCH VIEW (?view=workbench) */
        <main
          id="forensics-workbench-slot"
          aria-label="Lakehouse and AgentOps Forensics Workbench"
          className="flex-1 flex flex-col bg-paper"
        >
          <div className="flex flex-wrap items-center justify-between gap-md px-md py-sm border-b border-rule bg-paper-2">
            <div>
              <h1 className="text-section font-medium text-ink">
                Lakehouse & AgentOps Forensics
              </h1>
              <p className="text-xs text-muted mt-3xs">
                Delta Lake _delta_log Time Travel (v0 to v2), Silver quarantine
                counterfactuals, five Iberian feed hashes, MLflow ablation, and Chaos 6/6.
              </p>
            </div>
            <CtButton
              onClick={() => void loadLakehouseHealth()}
              loading={lakehouseState === "loading"}
            >
              Reload feeds
            </CtButton>
          </div>

          <section
            aria-label="Five Iberian feeds provenance ledger"
            className="border-b border-rule p-md"
          >
            <div className="flex items-center justify-between gap-sm mb-sm">
              <h2 className="text-sm font-medium text-ink">
                Iberian public telemetry ledger (SHA-256)
              </h2>
              <span className="ct-measure text-xs text-muted">
                {getApiBaseUrl()}/lakehouse/health
              </span>
            </div>

            <CtStateFrame
              state={lakehouseState}
              emptyTitle="No feed provenance loaded"
              emptyDescription="Start the FastAPI backend to inspect live MITECO, Open-Meteo, OSRM, DGT DATEX II, and REData SHA-256 digests."
              errorMessage={lakehouseError}
              onRetry={() => void loadLakehouseHealth()}
              loadingRows={5}
            >
              <div className="overflow-x-auto border-t border-b border-rule">
                <table className="w-full border-collapse text-left">
                  <thead>
                    <tr className="border-b border-rule text-xs font-medium text-muted">
                      <th className="py-xs pr-md font-medium">Feed</th>
                      <th className="py-xs pr-md font-medium">Measurement</th>
                      <th className="py-xs pr-md font-medium">Mode</th>
                      <th className="py-xs pr-md font-medium">Status</th>
                      <th className="py-xs pr-md font-medium">Snapshot SHA-256</th>
                      <th className="py-xs font-medium text-right">
                        Fetched (UTC)
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {feedTickers.map((feed) => (
                      <tr
                        key={feed.id}
                        className="border-b border-rule-2 last:border-b-0"
                      >
                        <td className="py-xs pr-md text-sm font-medium text-ink">
                          {feed.shortName}
                        </td>
                        <td
                          className={`py-xs pr-md ct-measure text-xs ${
                            feed.thresholdBreached ? "text-error" : "text-ink-2"
                          }`}
                        >
                          {feed.valueDisplay} {feed.unitDisplay}
                        </td>
                        <td className="py-xs pr-md ct-measure text-xs text-accent-2">
                          {feed.provenanceMode}
                        </td>
                        <td
                          className={`py-xs pr-md ct-measure text-xs ${
                            feed.status === "ok"
                              ? "text-success"
                              : feed.status === "offline"
                                ? "text-muted"
                                : "text-warn"
                          }`}
                        >
                          {feed.status}
                        </td>
                        <td className="py-xs pr-md ct-measure text-xs text-muted">
                          {feed.sha256Short ?? "—"}
                        </td>
                        <td className="py-xs ct-measure text-xs text-muted text-right">
                          {feed.fetchedAtUtc ?? "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CtStateFrame>
          </section>

          <div className="grid grid-cols-1 lg:grid-cols-2 divide-y lg:divide-y-0 lg:divide-x divide-rule flex-1">
            <section className="p-md flex flex-col gap-xs">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-medium text-ink">
                  Delta Lake _delta_log Time Travel (v0 to v2)
                </h2>
                <span className="ct-measure text-xs text-muted">
                  /lakehouse/delta-diff
                </span>
              </div>
              <p className="text-xs text-muted max-w-[58ch]">
                Interactive VERSION AS OF Bronze diffs and Silver quarantine
                counterfactual impact load from the lakehouse service.
              </p>
            </section>

            <section className="p-md flex flex-col gap-xs">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-medium text-ink">
                  MLflow 3 System 1 vs System 2 & Chaos 6/6
                </h2>
                <span className="ct-measure text-xs text-muted">
                  /evals/ablation
                </span>
              </div>
              <p className="text-xs text-muted max-w-[58ch]">
                Calibrated Jev vs DeepSeek latency, cost, and Brier/ECE ablation
                alongside the six-scenario Chaos resilience matrix.
              </p>
            </section>
          </div>
        </main>
      )}
    </div>
  );
}
