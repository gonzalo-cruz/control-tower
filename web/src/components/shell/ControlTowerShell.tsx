"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import type * as maplibregl from "maplibre-gl";
import {
  GRAPH_PIPELINE_NODES,
  HEADLINE_SCENARIOS,
  type AppRuntimeMode,
  type ContradictionRecord,
  type ControlTowerSseEvent,
  type ControlTowerView,
  type DataRegionState,
  type InspectorTab,
  type LakehouseHealthResponse,
  type NetworkTelemetryResponse,
  type NodeRunStatus,
  type ParetoPointSummary,
  type ScenarioId,
  type StreamConnectionState,
  type UnlockMoveSummary,
} from "@/types/control-tower";
import {
  ApiClientError,
  fetchLakehouseHealth,
  fetchNetworkTelemetry,
  getApiBaseUrl,
  openScenarioSseStream,
  openTimeTravelForkStream,
} from "@/lib/api";
import { buildFeedTickers } from "@/lib/feeds";
import { CommandRail } from "@/components/shell/CommandRail";
import { IberianMapCanvas } from "@/components/map/IberianMapCanvas";
import { IberianDeckOverlay } from "@/components/map/IberianDeckOverlay";
import { AgentGraphPanel } from "@/components/graph/AgentGraphPanel";
import { CtButton, CtStateFrame } from "@/components/ui/Primitives";

const EUR_FORMATTER = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 0,
});

const HORIZON_TICKS = [0, 6, 12, 18, 24, 30, 36, 42, 48, 54, 60, 66, 72] as const;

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

  /* Live SSE execution state */
  const streamHandleRef = useRef<{ cancel: () => void } | null>(null);
  const [streamState, setStreamState] = useState<StreamConnectionState>("idle");
  const [streamError, setStreamError] = useState<string | null>(null);
  const [activeBranchId, setActiveBranchId] = useState<string>("v1");
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [nodeStatuses, setNodeStatuses] = useState<Record<string, NodeRunStatus>>(
    initialNodeStatuses,
  );
  const [contradictions, setContradictions] = useState<ContradictionRecord[]>([]);
  const [paretoPoints, setParetoPoints] = useState<ParetoPointSummary[]>([]);
  const [selectedPlanId, setSelectedPlanId] = useState<string | null>(null);
  const [unlockMoves, setUnlockMoves] = useState<UnlockMoveSummary[]>([]);
  const [exposureEur, setExposureEur] = useState<number | null>(null);
  const [hitlReceipt, setHitlReceipt] = useState<{
    idempotencyKey: string;
    diffSha256: string | null;
    legalNoticeSha256: string | null;
    committed: boolean;
  } | null>(null);
  const [eventCount, setEventCount] = useState(0);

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

  const activePlan = useMemo(
    () =>
      paretoPoints.find((point) => point.plan_id === selectedPlanId) ??
      paretoPoints[0] ??
      null,
    [paretoPoints, selectedPlanId],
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

  /* Console keyboard shortcuts (Esc closes drawer, 1/2 switch views, d toggles disruptions) */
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

  const handleSseEvent = useCallback((event: ControlTowerSseEvent) => {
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
      case "pareto_ready":
        setParetoPoints(event.points);
        setSelectedPlanId(
          event.recommended_plan_id ?? event.points[0]?.plan_id ?? null,
        );
        if (typeof event.exposure_at_risk_eur === "number") {
          setExposureEur(event.exposure_at_risk_eur);
        }
        break;
      case "unlock_moves_ready":
        setUnlockMoves(event.unlock_moves);
        break;
      case "interrupt_waiting":
        setStreamState("interrupted");
        setNodeStatuses((prev) => ({ ...prev, hitl_approval: "interrupted" }));
        setHitlReceipt({
          idempotencyKey: event.idempotency_key,
          diffSha256: event.diff_sha256,
          legalNoticeSha256: event.legal_notice_sha256,
          committed: false,
        });
        break;
      case "fork_created":
        setActiveBranchId(event.branch_id);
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
      case "erp_committed":
        setStreamState("completed");
        setNodeStatuses((prev) => ({ ...prev, erp_executor: "completed" }));
        setHitlReceipt({
          idempotencyKey: event.idempotency_key,
          diffSha256: event.diff_sha256,
          legalNoticeSha256: event.legal_notice_sha256,
          committed: true,
        });
        break;
      case "run_started":
        setStreamState("streaming");
        break;
      case "run_completed":
        if (event.interrupt) {
          setStreamState("interrupted");
        } else {
          setStreamState((prev) =>
            prev === "interrupted" || prev === "error" ? prev : "completed",
          );
        }
        break;
      case "error":
        setStreamState("error");
        setStreamError(`${event.code}: ${event.message}`);
        break;
      default:
        break;
    }
  }, []);

  const launchScenarioStream = useCallback(() => {
    setDisruptionsOpen(false);
    streamHandleRef.current?.cancel();
    setStreamState("connecting");
    setStreamError(null);
    setActiveBranchId("v1");
    setNodeStatuses(initialNodeStatuses());
    setContradictions([]);
    setParetoPoints([]);
    setSelectedPlanId(null);
    setUnlockMoves([]);
    setExposureEur(null);
    setHitlReceipt(null);
    setEventCount(0);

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

  const submitTimeTravel = useCallback(
    (event: React.FormEvent) => {
      event.preventDefault();
      const trimmed = nlInput.trim();
      if (!trimmed) {
        setNlError("Enter a constraint instruction before forking.");
        return;
      }
      if (!activeThreadId) {
        setNlError("Inject a disruption first to anchor evidence_join.");
        return;
      }
      setNlError(null);
      streamHandleRef.current?.cancel();
      setStreamState("connecting");
      setStreamError(null);

      const handle = openTimeTravelForkStream({
        incidentId: selectedScenario.incidentId,
        threadId: activeThreadId,
        parentBranchId: activeBranchId,
        nlConstraint: trimmed,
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
    },
    [
      activeBranchId,
      activeThreadId,
      adminApiKey,
      handleSseEvent,
      nlInput,
      runtimeMode,
      selectedScenario.incidentId,
    ],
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
              activeBranchId={activeBranchId}
              activePlan={activePlan}
              contradictions={contradictions}
            />

            {/* Top-Left Perimeter Overlay: Heroic Scale-Jump Financial Bleed HUD (Rim L-ticks) */}
            <div
              id="bleed-hud-slot"
              className="ct-ticks absolute top-md left-md z-[20] bg-paper/90 border border-rule px-md py-sm min-w-[232px]"
            >
              <div className="flex items-center justify-between gap-md">
                <span className="text-xs text-muted">72 h exposure</span>
                <span className="ct-measure text-xs text-error">
                  {selectedScenario.code}
                </span>
              </div>
              <div className="flex items-baseline gap-xs mt-2xs">
                <span
                  className={`ct-measure text-hud-hero font-medium ${
                    exposureEur !== null && exposureEur > 0
                      ? "text-error"
                      : "text-ink"
                  }`}
                >
                  {exposureEur !== null
                    ? EUR_FORMATTER.format(exposureEur)
                    : "€ —"}
                </span>
              </div>
              <p className="text-xs text-muted mt-2xs">
                {selectedScenario.corridor}
              </p>
            </div>

            {/* Expandable Disruption & Simulation Drawer */}
            {disruptionsOpen ? (
              <div
                role="region"
                aria-label="Disruption scenario drawer"
                className="ct-ticks absolute bottom-[52px] left-md right-md sm:right-auto sm:w-[460px] z-[30] bg-paper/95 border border-rule-2"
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
                        onClick={() => setSelectedScenarioId(item.id)}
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

            {/* Bottom Ultra-Slim 42px Horizon Dock + Expandable Disruption Trigger */}
            <div
              id="cascade-scrubber-slot"
              className="absolute bottom-0 inset-x-0 z-[20] h-[42px] bg-paper/92 border-t border-rule px-md flex items-center justify-between gap-md"
            >
              <div className="flex items-center gap-sm flex-1 min-w-0">
                <span className="ct-measure text-xs text-ink shrink-0">
                  T+0h
                </span>
                <div
                  className="hidden sm:flex items-center justify-between flex-1 max-w-[260px] h-3 border-b border-rule-2"
                  aria-hidden="true"
                >
                  {HORIZON_TICKS.map((hour) => (
                    <span
                      key={hour}
                      className={`w-px ${
                        hour % 24 === 0
                          ? "h-2.5 bg-muted"
                          : "h-1.5 bg-rule-2"
                      }`}
                    />
                  ))}
                </div>
                <span className="ct-measure text-xs text-muted shrink-0">
                  T+72h
                </span>
                <span className="ct-measure text-xs text-accent-2 hidden xl:inline whitespace-nowrap">
                  Branch {activeBranchId}
                </span>
              </div>

              <div className="flex items-center gap-xs shrink-0">
                <CtButton
                  onClick={() => setDisruptionsOpen((open) => !open)}
                  aria-expanded={disruptionsOpen}
                >
                  Disruptions: {selectedScenario.shortTitle}
                </CtButton>
                {!disruptionsOpen ? (
                  <CtButton
                    variant="primary"
                    onClick={launchScenarioStream}
                    loading={streamState === "connecting"}
                  >
                    Inject
                  </CtButton>
                ) : null}
              </div>
            </div>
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
                    count: hitlReceipt ? 1 : 0,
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
                  nodeStatuses={nodeStatuses}
                  activeBranchId={activeBranchId}
                  eventCount={eventCount}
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
                                onClick={() => setSelectedPlanId(pt.plan_id)}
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
                                key={move.waiver_id}
                                className="py-sm flex items-center justify-between gap-sm"
                              >
                                <div>
                                  <p className="text-xs font-medium text-ink">
                                    {move.title}
                                  </p>
                                  <p className="ct-measure text-xs text-success">
                                    Clause {move.clause_id} / Net{" "}
                                    {EUR_FORMATTER.format(move.net_roi_eur)}
                                  </p>
                                </div>
                                <CtButton variant="default">Apply fork</CtButton>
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
                  <CtStateFrame
                    state={inspectorDataState}
                    emptyTitle="No legal contradictions flagged"
                    emptyDescription="Verified PyMuPDF bounding-box citations and contradicting Postgres erp.* rows appear here once contracts_rag_agent finishes."
                    errorMessage={streamError}
                    onRetry={launchScenarioStream}
                  >
                    <div className="divide-y divide-rule">
                      {contradictions.map((item) => (
                        <article
                          key={item.contradiction_id}
                          className="p-md flex flex-col gap-xs"
                        >
                          <div className="flex items-center justify-between gap-sm">
                            <span className="ct-measure text-xs font-medium text-error">
                              {item.severity}
                            </span>
                            <span className="ct-measure text-xs text-muted">
                              {item.citation.pdf_id} p.{item.citation.page_number}
                            </span>
                          </div>
                          <p className="text-sm text-ink">
                            ERP {item.erp_value} vs Contract {item.contract_value}
                          </p>
                          <p className="ct-measure text-xs text-muted">
                            Clause {item.citation.clause_id} / bbox [
                            {item.citation.bbox.map((v) => v.toFixed(2)).join(", ")}]
                          </p>
                        </article>
                      ))}
                    </div>
                  </CtStateFrame>
                </div>
              ) : null}

              {activeTab === "commit" ? (
                <div id="diff-commit-slot">
                  <CtStateFrame
                    state={inspectorDataState}
                    emptyTitle="No SQL diff queued"
                    emptyDescription="Git-style Postgres dry-run diffs, Auto-Drafted Legal Notices, and idempotency_key commit receipts surface here at the HITL gate."
                    errorMessage={streamError}
                    onRetry={launchScenarioStream}
                  >
                    {hitlReceipt ? (
                      <div className="p-md flex flex-col gap-xs">
                        <span className="text-xs text-muted">
                          Idempotency ledger key
                        </span>
                        <span className="ct-measure text-xs text-ink break-all">
                          {hitlReceipt.idempotencyKey}
                        </span>
                        <span className="ct-measure text-xs text-muted">
                          SQL diff sha256: {hitlReceipt.diffSha256 ?? "pending"}
                        </span>
                        <span className="ct-measure text-xs text-muted">
                          Legal packet sha256:{" "}
                          {hitlReceipt.legalNoticeSha256 ?? "none"}
                        </span>
                      </div>
                    ) : (
                      <p className="p-md text-xs text-muted">
                        Stream active. Awaiting dry_run_diff and HITL interrupt payload.
                      </p>
                    )}
                  </CtStateFrame>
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
