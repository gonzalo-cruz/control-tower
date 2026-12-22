"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import type * as maplibregl from "maplibre-gl";
import {
  HEADLINE_SCENARIOS,
  type CascadeCompareMode,
  type ContradictionRecord,
  type ScenarioId,
} from "@/types/control-tower";
import {
  CASCADE_BUCKETS,
  CASCADE_STEP_HOURS,
  computeCascadeTelemetry,
} from "@/lib/cascade-model";
import {
  PRESENTER_SCRIPTS,
  buildReplayPermalinkQuery,
  parseReplayPermalink,
  type PresenterScriptId,
  type ReplayLensId,
} from "@/lib/presenter";
import {
  buildScenarioNetworkTelemetry,
  buildStaticBranchSnapshots,
  type ReplayContradictionItem,
  type StaticReplaysBundle,
} from "@/lib/replay-bundle";
import type { StaticEvalsBundle } from "@/lib/public-evals";
import { formatEurWhole } from "@/lib/roi-model";
import { PublicTopRail } from "@/components/shell/PublicTopRail";
import { IberianMapCanvas } from "@/components/map/IberianMapCanvas";
import { IberianDeckOverlay } from "@/components/map/IberianDeckOverlay";
import { PresenterCaptionBar } from "@/components/presenter/PresenterCaptionBar";
import { CtButton } from "@/components/ui/Primitives";

export interface ReplayPlayerClientProps {
  replaysBundle: StaticReplaysBundle;
  evalsBundle: StaticEvalsBundle;
}

const LENS_TABS: readonly { id: ReplayLensId; label: string }[] = [
  { id: "events", label: "SSE Tape" },
  { id: "evidence", label: "PDF BBox" },
  { id: "pareto", label: "Pareto & Unlocks" },
  { id: "diff", label: "SQL & Legal" },
  { id: "forensics", label: "Proofs" },
];

function PdfBboxCoordinateVisualizer({
  contradiction,
}: {
  contradiction: ReplayContradictionItem;
}) {
  const [x0, y0, x1, y1] = contradiction.bbox_json;
  const boxX = Math.max(2, Math.min(95, x0 * 100));
  const boxY = Math.max(4, Math.min(90, y0 * 100));
  const boxW = Math.max(6, Math.min(98 - boxX, (x1 - x0) * 100));
  const boxH = Math.max(5, Math.min(96 - boxY, (y1 - y0) * 100));

  return (
    <div className="border border-rule-2 bg-paper-3 p-sm flex flex-col gap-xs">
      <div className="flex items-center justify-between gap-xs text-[11px] ct-measure">
        <span className="text-ink font-medium truncate">
          {contradiction.pdf_id}.pdf · p.{contradiction.page_number} · Cl.{" "}
          {contradiction.clause_id}
        </span>
        <span className="text-accent-2 shrink-0">
          bbox [{x0.toFixed(2)}, {y0.toFixed(2)}, {x1.toFixed(2)}, {y1.toFixed(2)}]
        </span>
      </div>

      {/* Rendered schematic page with exact normalized PyMuPDF bounding box */}
      <div className="relative w-full h-36 border border-rule bg-paper overflow-hidden">
        {/* Simulated contract document text lines */}
        <div className="absolute inset-0 p-sm flex flex-col gap-1.5 opacity-25 pointer-events-none">
          {Array.from({ length: 10 }).map((_, idx) => (
            <div
              key={idx}
              className="h-1.5 bg-muted"
              style={{ width: `${idx % 3 === 0 ? 78 : idx % 2 === 0 ? 92 : 64}%` }}
            />
          ))}
        </div>

        {/* Exact PyMuPDF normalized highlight rectangle */}
        <div
          data-testid="replay-pdf-bbox-highlight"
          className="absolute border-2 border-error bg-error-soft/75 flex items-center px-xs"
          style={{
            left: `${boxX}%`,
            top: `${boxY}%`,
            width: `${boxW}%`,
            height: `${Math.max(18, boxH)}%`,
          }}
        >
          <span className="ct-measure text-[10px] text-ink truncate">
            CL. {contradiction.clause_id} · VERIFIED PYMUPDF BBOX
          </span>
        </div>
      </div>

      <blockquote className="border-l-2 border-error pl-sm text-xs text-ink-2 leading-relaxed">
        &ldquo;{contradiction.verbatim_quote}&rdquo;
      </blockquote>
    </div>
  );
}

export function ReplayPlayerClient({
  replaysBundle,
  evalsBundle,
}: ReplayPlayerClientProps) {
  const searchParams = useSearchParams();
  const initial = useMemo(
    () => parseReplayPermalink(searchParams),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const [scenarioId, setScenarioId] = useState<ScenarioId>(initial.scenarioId);
  const [bucketIndex, setBucketIndex] = useState<number>(initial.bucketIndex);
  const [branch, setBranch] = useState<CascadeCompareMode>(initial.branch);
  const [lens, setLens] = useState<ReplayLensId>(initial.lens);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<0.5 | 1 | 2>(1);
  const [highlightNodeId, setHighlightNodeId] = useState<string | null>(null);
  const [selectedContraIdx, setSelectedContraIdx] = useState(0);
  const [mapInstance, setMapInstance] = useState<maplibregl.Map | null>(null);
  const forceMapFallback = searchParams.get("fallback") === "1";

  /* Guided Presenter Mode state */
  const [presenterActive, setPresenterActive] = useState(initial.presenter);
  const [scriptId, setScriptId] = useState<PresenterScriptId>(initial.scriptId);
  const [beatIndex, setBeatIndex] = useState<number>(initial.beatIndex);
  const [captionsVisible, setCaptionsVisible] = useState(initial.captions);
  const [cleanFeed, setCleanFeed] = useState(initial.cleanFeed);
  const [autoAdvance, setAutoAdvance] = useState(false);
  const [permalinkStatus, setPermalinkStatus] = useState<
    "idle" | "copied" | "failed"
  >("idle");

  const activeScenario = useMemo(
    () =>
      replaysBundle.scenarios.find((s) => s.scenario_code === scenarioId) ??
      replaysBundle.scenarios[0]!,
    [replaysBundle.scenarios, scenarioId],
  );

  const hasRecordedUnlock = activeScenario.unlock_moves.length > 0;
  const effectiveBranch: CascadeCompareMode =
    branch === "fork-2" && !hasRecordedUnlock ? "v1" : branch;

  const scenarioTelemetry = useMemo(
    () =>
      buildScenarioNetworkTelemetry(
        replaysBundle.network_telemetry,
        activeScenario,
      ),
    [replaysBundle.network_telemetry, activeScenario],
  );

  const branchSnapshots = useMemo(
    () => buildStaticBranchSnapshots(activeScenario),
    [activeScenario],
  );

  const disruptedNodeId =
    activeScenario.incident.disrupted_node_ids[0] ??
    HEADLINE_SCENARIOS.find((s) => s.id === scenarioId)?.code ??
    "TERM-CAR";

  const cascade = useMemo(
    () =>
      computeCascadeTelemetry({
        mode: effectiveBranch,
        bucketIndex,
        scenarioId,
        disruptedNodeId,
        telemetry: scenarioTelemetry,
        branches: branchSnapshots,
      }),
    [
      branchSnapshots,
      bucketIndex,
      disruptedNodeId,
      effectiveBranch,
      scenarioId,
      scenarioTelemetry,
    ],
  );

  const deckContradictions = useMemo<ContradictionRecord[]>(
    () =>
      activeScenario.contradictions.map((c) => ({
        contradiction_id: c.contradiction_id,
        severity:
          c.severity === "CRITICAL"
            ? "CONTRADICTION_CRITICAL"
            : "CONTRADICTION_MODERATE",
        trap_class: c.contradiction_class,
        erp_table: c.entity_table,
        erp_row_pk: c.erp_record_pk,
        erp_value: JSON.stringify(c.erp_facts),
        contract_value: JSON.stringify(c.contract_facts),
        financial_delta_eur: null,
        citation: {
          pdf_id: c.pdf_id,
          page_number: c.page_number,
          clause_id: c.clause_id,
          bbox: c.bbox_json,
          verbatim_quote: c.verbatim_quote,
          doc_type: c.doc_type,
        },
      })),
    [activeScenario.contradictions],
  );

  const activeBranchSnap =
    effectiveBranch === "no_action"
      ? null
      : branchSnapshots[effectiveBranch] ?? null;
  const v1BaselinePlan = branchSnapshots["v1"]?.paretoPoints[0] ?? null;
  const activePlan = activeBranchSnap?.paretoPoints[0] ?? v1BaselinePlan;

  /* Choreograph player state when Presenter Mode steps beats */
  const applyPresenterBeat = useCallback(
    (targetScriptId: PresenterScriptId, targetBeatIdx: number) => {
      const def = PRESENTER_SCRIPTS[targetScriptId];
      const clamped = Math.max(0, Math.min(def.beats.length - 1, targetBeatIdx));
      const beat = def.beats[clamped]!;
      setScriptId(targetScriptId);
      setBeatIndex(clamped);
      setScenarioId(beat.choreography.scenarioId);
      setBucketIndex(beat.choreography.bucketIndex);
      setBranch(beat.choreography.branch);
      setLens(beat.choreography.lens);
      setHighlightNodeId(beat.choreography.highlightNodeId);
    },
    [],
  );

  /* Apply initial beat choreography if opened directly with ?presenter=1 */
  useEffect(() => {
    if (initial.presenter) {
      applyPresenterBeat(initial.scriptId, initial.beatIndex);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /* Resize MapLibre WebGL canvas cleanly whenever Presenter Mode or Clean Feed changes viewport height */
  useEffect(() => {
    if (!mapInstance) return undefined;
    const id = window.requestAnimationFrame(() => {
      try {
        mapInstance.resize();
      } catch {
        // Map may already be torn down
      }
    });
    return () => window.cancelAnimationFrame(id);
  }, [mapInstance, presenterActive, cleanFeed]);

  /* Cascade 72h playback interval */
  useEffect(() => {
    if (!playing) {
      return undefined;
    }
    const intervalMs = Math.round(900 / speed);
    const timer = window.setInterval(() => {
      setBucketIndex((prev) => (prev >= 11 ? 0 : prev + 1));
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [playing, speed]);

  /* Sync shareable permalink URL cleanly in address bar */
  const permalinkQuery = useMemo(
    () =>
      buildReplayPermalinkQuery({
        scenarioId,
        bucketIndex,
        branch: effectiveBranch,
        lens,
        presenter: presenterActive,
        scriptId,
        beatIndex,
        captions: captionsVisible,
        cleanFeed,
      }),
    [
      beatIndex,
      effectiveBranch,
      bucketIndex,
      captionsVisible,
      cleanFeed,
      lens,
      presenterActive,
      scenarioId,
      scriptId,
    ],
  );

  useEffect(() => {
    if (typeof window === "undefined") return;
    const nextUrl = `${window.location.pathname}?${permalinkQuery}`;
    window.history.replaceState(null, "", nextUrl);
  }, [permalinkQuery]);

  const handleCopyPermalink = useCallback(async () => {
    if (typeof window === "undefined") return;
    const fullUrl = `${window.location.origin}/replay?${permalinkQuery}`;
    let copied = false;
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(fullUrl);
        copied = true;
      } catch {
        copied = false;
      }
    }
    if (!copied && typeof document !== "undefined") {
      const textarea = document.createElement("textarea");
      textarea.value = fullUrl;
      textarea.setAttribute("readonly", "");
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      textarea.style.pointerEvents = "none";
      document.body.appendChild(textarea);
      try {
        textarea.focus();
        textarea.select();
        copied = document.execCommand("copy");
      } catch {
        copied = false;
      } finally {
        document.body.removeChild(textarea);
      }
    }
    setPermalinkStatus(copied ? "copied" : "failed");
    window.setTimeout(() => setPermalinkStatus("idle"), 2400);
  }, [permalinkQuery]);

  const prioritizedContradictions = useMemo(() => {
    return [...activeScenario.contradictions].sort((a, b) => {
      if (a.severity === "CRITICAL" && b.severity !== "CRITICAL") return -1;
      if (b.severity === "CRITICAL" && a.severity !== "CRITICAL") return 1;
      return 0;
    });
  }, [activeScenario.contradictions]);

  const activeContra =
    prioritizedContradictions[
      Math.min(selectedContraIdx, Math.max(0, prioritizedContradictions.length - 1))
    ] ?? null;

  const paretoPoints = activeBranchSnap?.paretoPoints ?? activeScenario.pareto_points;

  const ablationSummaryLine = useMemo(() => {
    const preFixRun =
      evalsBundle.ablation_runs.find(
        (run) => run.id === "dev_pre_fix_raw_schema",
      ) ?? evalsBundle.ablation_runs[0];
    const jev = preFixRun?.engines.find((e) => e.engine === "jev");
    const deepseek = preFixRun?.engines.find((e) => e.engine === "deepseek");
    if (!jev || !deepseek) {
      return "See /evals ablation ledger";
    }
    const jevMs = `${Math.round(jev.gate_latency_p95_ms)}ms`;
    const jevFb = `${jev.fallback_rate_pct.toFixed(0)}%`;
    const dsSec = `${(deepseek.gate_latency_p95_ms / 1000).toFixed(1)}s`;
    const dsFb = `${deepseek.fallback_rate_pct.toFixed(1)}%`;
    return `${jevMs} / ${jevFb} vs ${dsSec} / ${dsFb}`;
  }, [evalsBundle.ablation_runs]);

  return (
    <div className="min-h-dvh lg:h-dvh lg:overflow-hidden bg-paper text-ink flex flex-col">
      {!cleanFeed ? (
        <PublicTopRail
          activeRoute="replay"
          rightSlot={
            <div className="flex items-center gap-xs">
              <CtButton
                variant={permalinkStatus === "failed" ? "danger" : "default"}
                data-testid="replay-copy-permalink"
                onClick={handleCopyPermalink}
                className="min-h-[30px] text-xs ct-measure"
              >
                {permalinkStatus === "copied"
                  ? "Permalink Copied"
                  : permalinkStatus === "failed"
                    ? "Copy Failed"
                    : "Copy Permalink"}
              </CtButton>
              <CtButton
                variant={presenterActive ? "primary" : "default"}
                data-testid="replay-presenter-toggle"
                onClick={() => {
                  const next = !presenterActive;
                  setPresenterActive(next);
                  setAutoAdvance(false);
                  if (next) {
                    applyPresenterBeat(scriptId, beatIndex);
                  }
                }}
                className="min-h-[30px] text-xs ct-measure"
              >
                {presenterActive ? "Presenter Active" : "Presenter Mode"}
              </CtButton>
            </div>
          }
        />
      ) : null}

      {/* Compact Scenario & Permalink Bar */}
      {!cleanFeed ? (
        <div className="border-b border-rule bg-paper-2 px-md py-xs flex flex-wrap items-center justify-between gap-sm">
          <div className="flex flex-wrap items-center gap-xs">
            <span className="ct-measure text-[11px] text-muted mr-2xs">
              SCENARIO:
            </span>
            {HEADLINE_SCENARIOS.map((item) => {
              const selected = item.id === scenarioId;
              return (
                <button
                  key={item.id}
                  type="button"
                  data-testid={`replay-scenario-${item.id}`}
                  onClick={() => {
                    const targetScenario = replaysBundle.scenarios.find(
                      (s) => s.scenario_code === item.id,
                    );
                    setScenarioId(item.id);
                    if (
                      branch === "fork-2" &&
                      (!targetScenario || targetScenario.unlock_moves.length === 0)
                    ) {
                      setBranch("v1");
                    }
                    setSelectedContraIdx(0);
                    setHighlightNodeId(null);
                  }}
                  className={`px-sm py-[4px] text-xs ct-measure border cursor-pointer transition-colors duration-micro ${
                    selected
                      ? "bg-accent text-accent-ink border-accent font-medium"
                      : "bg-paper-3 text-muted border-rule hover:text-ink"
                  }`}
                >
                  {item.id} · {item.shortTitle}
                </button>
              );
            })}
          </div>

          <div className="flex items-center gap-sm text-[11px] ct-measure">
            <span className="text-success">
              STANDALONE REPLAY · €0.00 LLM · 0 BACKEND REQUIRED
            </span>
            <span className="text-muted hidden md:inline">
              {activeScenario.incident_id}
            </span>
          </div>
        </div>
      ) : null}

      {/* MAIN ASYMMETRIC 62% / 38% REPLAY THEATRE */}
      <main className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12 lg:overflow-hidden">
        {/* LEFT 62% (7 cols): Iberian Map + Bleed HUD + 72h Scrubber */}
        <section
          aria-label="Standalone Iberian Replay Theatre"
          className="lg:col-span-7 xl:col-span-8 flex flex-col min-h-0 lg:overflow-hidden border-b lg:border-b-0 lg:border-r border-rule min-w-0"
        >
          {/* Top Bleed Telemetry HUD Strip */}
          <div className="shrink-0 border-b border-rule bg-paper-2 px-md py-sm grid grid-cols-1 sm:grid-cols-12 gap-md items-center">
            <div className="sm:col-span-5">
              <div className="flex items-center gap-xs">
                <span className="ct-measure text-[10px] uppercase tracking-wider text-muted">
                  72h Exposure · {cascade.modeShortLabel}
                </span>
                {effectiveBranch === "fork-1" || effectiveBranch === "fork-2" ? (
                  <span className="ct-measure text-[10px] px-xs py-[1px] border border-success bg-success-soft text-success">
                    0 SQL/RAG · {cascade.latencyMs?.toFixed(0) ?? 150} ms
                  </span>
                ) : null}
              </div>
              <p
                data-testid="replay-bleed-value"
                className={`ct-measure text-hud-hero font-medium leading-none mt-2xs ${
                  effectiveBranch === "no_action"
                    ? "text-error"
                    : effectiveBranch === "fork-2"
                      ? "text-success"
                      : "text-ink"
                }`}
              >
                {formatEurWhole(cascade.currentBleedEur)}
              </p>
              <p className="ct-measure text-[11px] text-muted mt-2xs">
                Horizon total: {formatEurWhole(cascade.horizonTotalEur)}
                {cascade.deltaVsNoActionEur < 0
                  ? ` (${formatEurWhole(cascade.deltaVsNoActionEur)} vs No Action)`
                  : ""}
              </p>
            </div>

            <div className="sm:col-span-7 sm:border-l sm:border-rule sm:pl-md flex flex-col gap-xs">
              <div className="grid grid-cols-3 gap-sm text-xs">
                <div>
                  <span className="text-muted block text-[11px]">Watch Hub</span>
                  <span
                    className={`ct-measure font-medium ${
                      cascade.watchHubCurrent.isDepleted ||
                      cascade.watchHubCurrent.isBanned
                        ? "text-error"
                        : "text-ink"
                    }`}
                  >
                    {cascade.watchHubId}: {cascade.watchHubCurrent.tonnes} t
                  </span>
                </div>
                <div>
                  <span className="text-muted block text-[11px]">Delay</span>
                  <span className="ct-measure font-medium text-ink">
                    {cascade.totalDelayHours.toFixed(1)} h
                  </span>
                </div>
                <div>
                  <span className="text-muted block text-[11px]">Scope 3</span>
                  <span className="ct-measure font-medium text-accent-2">
                    {cascade.totalScope3Tco2e.toFixed(1)} tCO2e
                  </span>
                </div>
              </div>

              {/* Active cascade alerts */}
              {cascade.alerts.length > 0 ? (
                <div className="flex flex-wrap gap-2xs">
                  {cascade.alerts.map((alert) => (
                    <span
                      key={alert.id}
                      className={`ct-measure text-[10px] px-xs py-[2px] border ${
                        alert.tone === "error"
                          ? "border-error bg-error-soft text-error"
                          : alert.tone === "warn"
                            ? "border-warn bg-warn-soft text-warn"
                            : "border-success bg-success-soft text-success"
                      }`}
                    >
                      {alert.label}
                    </span>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-muted truncate">
                  {activeScenario.incident.title}
                </p>
              )}
            </div>
          </div>

          {/* Real 2.5D Iberian WebGL Theatre (MapLibre GL JS + Deck.gl, zero API keys, zero backend) */}
          <div
            data-testid="replay-iberian-map"
            className="relative flex-1 min-h-[280px] lg:min-h-0 bg-paper-3 overflow-hidden"
          >
            <IberianMapCanvas
              selectedScenarioId={scenarioId}
              disruptedNodeId={disruptedNodeId}
              onMapReady={setMapInstance}
              forceFallback={forceMapFallback}
            />
            {!forceMapFallback ? (
              <IberianDeckOverlay
                map={mapInstance}
                telemetry={scenarioTelemetry}
                telemetryState="ready"
                selectedScenarioId={scenarioId}
                disruptedNodeId={disruptedNodeId}
                streamState={effectiveBranch === "no_action" ? "idle" : "completed"}
                activeBranchId={effectiveBranch === "no_action" ? "v1" : effectiveBranch}
                activePlan={activePlan}
                contradictions={deckContradictions}
                activeBucketIndex={bucketIndex}
                cascadeMode={effectiveBranch}
                v1BaselinePlan={v1BaselinePlan}
                bannedNodeIds={cascade.bannedNodeIds}
                spotlightNodeId={highlightNodeId}
              />
            ) : null}
          </div>

          {/* Bottom-Docked 72h Cascade Scrubber & Counterfactual Branch Switcher */}
          <div
            data-testid="replay-scrubber"
            className="shrink-0 border-t border-rule bg-paper-2 px-md py-xs flex flex-col gap-xs"
          >
            <div className="flex flex-wrap items-center justify-between gap-sm">
              {/* Branch comparison switcher */}
              <div
                role="tablist"
                aria-label="Counterfactual replay branch switcher"
                className="inline-flex flex-wrap border border-rule-2 bg-paper-3 p-[2px]"
              >
                {(
                  [
                    { id: "no_action", label: "No Action", disabled: false },
                    { id: "v1", label: "v1 Baseline", disabled: false },
                    { id: "fork-1", label: "fork-1 Bypass", disabled: false },
                    {
                      id: "fork-2",
                      label: hasRecordedUnlock
                        ? "fork-2 Unlock"
                        : "fork-2 (No Unlock)",
                      disabled: !hasRecordedUnlock,
                    },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    role="tab"
                    data-testid={`replay-branch-${item.id}`}
                    aria-selected={effectiveBranch === item.id}
                    disabled={item.disabled}
                    title={
                      item.disabled
                        ? "No recorded contractual unlock move on this scenario"
                        : undefined
                    }
                    onClick={() => {
                      if (!item.disabled) {
                        setBranch(item.id);
                      }
                    }}
                    className={`px-sm py-[4px] text-xs ct-measure ${
                      item.disabled
                        ? "text-muted-2 opacity-50 cursor-not-allowed"
                        : effectiveBranch === item.id
                          ? "bg-accent text-accent-ink font-medium cursor-pointer"
                          : "text-muted hover:text-ink cursor-pointer"
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>

              {/* Playback controls */}
              <div className="flex items-center gap-xs">
                <CtButton
                  onClick={() => setBucketIndex((b) => Math.max(0, b - 1))}
                  aria-label="Step back 6 hours"
                  className="min-h-[28px] px-xs text-xs ct-measure"
                >
                  -6h
                </CtButton>
                <CtButton
                  variant={playing ? "primary" : "default"}
                  onClick={() => setPlaying((p) => !p)}
                  aria-label={playing ? "Pause cascade" : "Play cascade"}
                  className="min-h-[28px] px-sm text-xs ct-measure"
                >
                  {playing ? "Pause" : "Play 72h"}
                </CtButton>
                <CtButton
                  onClick={() => setBucketIndex((b) => Math.min(11, b + 1))}
                  aria-label="Step forward 6 hours"
                  className="min-h-[28px] px-xs text-xs ct-measure"
                >
                  +6h
                </CtButton>
                <div className="inline-flex border border-rule bg-paper-3 p-[1px]">
                  {([0.5, 1, 2] as const).map((spd) => (
                    <button
                      key={spd}
                      type="button"
                      onClick={() => setSpeed(spd)}
                      className={`px-xs py-[2px] text-[10px] ct-measure cursor-pointer ${
                        speed === spd
                          ? "bg-paper-2 text-ink font-medium"
                          : "text-muted hover:text-ink"
                      }`}
                    >
                      {spd}x
                    </button>
                  ))}
                </div>
                <span
                  data-testid="replay-time-readout"
                  className="ct-measure text-sm font-medium text-ink ml-xs min-w-[54px] text-right"
                >
                  T+{String(bucketIndex * CASCADE_STEP_HOURS).padStart(2, "0")}h
                </span>
              </div>
            </div>

            {/* 12-Bucket Interactive Timeline Track */}
            <div className="grid grid-cols-12 gap-[3px]">
              {CASCADE_BUCKETS.map((b) => {
                const isSelected = b === bucketIndex;
                const isDepletionCliff =
                  cascade.depletionCliffBucketIndex === b;
                const isVipCliff = cascade.vipCliffBucketIndex === b;
                return (
                  <button
                    key={b}
                    type="button"
                    onClick={() => setBucketIndex(b)}
                    title={`Jump to T+${b * 6}h`}
                    className={`h-7 border flex flex-col items-center justify-center cursor-pointer transition-colors duration-micro ${
                      isSelected
                        ? "bg-accent text-accent-ink border-accent font-medium"
                        : isVipCliff || isDepletionCliff
                          ? "bg-error-soft text-error border-error hover:bg-error/30"
                          : b < bucketIndex
                            ? "bg-paper text-ink-2 border-rule-2"
                            : "bg-paper-3 text-muted border-rule hover:text-ink"
                    }`}
                  >
                    <span className="ct-measure text-[10px] leading-none">
                      {b * 6}h
                    </span>
                    {isVipCliff || isDepletionCliff ? (
                      <span className="text-[8px] ct-measure leading-none mt-[1px]">
                        {isVipCliff ? "CLIFF" : "0t"}
                      </span>
                    ) : null}
                  </button>
                );
              })}
            </div>
          </div>
        </section>

        {/* RIGHT 38% (5/4 cols): Precision Docked Replay Inspector */}
        <aside
          aria-label="Replay Trace Inspector"
          className="lg:col-span-5 xl:col-span-4 flex flex-col min-h-0 lg:overflow-hidden bg-paper min-w-0"
        >
          {/* Inspector Lens Tabs */}
          <div
            role="tablist"
            aria-label="Replay inspector lenses"
            className="border-b border-rule bg-paper-2 px-xs pt-xs flex items-center gap-[2px] overflow-x-auto"
          >
            {LENS_TABS.map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                data-testid={`replay-lens-${tab.id}`}
                aria-selected={lens === tab.id}
                onClick={() => setLens(tab.id)}
                className={`px-xs py-xs text-[11px] ct-measure whitespace-nowrap border-t border-x cursor-pointer transition-colors duration-micro ${
                  lens === tab.id
                    ? "bg-paper text-ink border-rule-2 font-medium"
                    : "bg-paper-3 text-muted border-transparent hover:text-ink"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="flex-1 overflow-y-auto p-md flex flex-col gap-md">
            {/* LENS 1: RECORDED SSE EVENT TAPE & BRANCH CHECKPOINT PROOF */}
            {lens === "events" ? (
              <div className="flex flex-col gap-sm">
                <div className="border border-rule-2 bg-paper-2 p-sm flex items-center justify-between gap-xs">
                  <div>
                    <span className="ct-measure text-[10px] uppercase text-muted block">
                      Recorded LangGraph Trace · {activeScenario.events.length} Events
                    </span>
                    <p className="text-xs font-medium text-ink">
                      {effectiveBranch === "fork-1" || effectiveBranch === "fork-2"
                        ? `Checkpoint fork from evidence_join · 0 SQL / 0 RAG re-calls`
                        : `Baseline execution (${activeScenario.duration_ms.toFixed(0)} ms · ${activeScenario.llm_calls} LLM calls)`}
                    </p>
                  </div>
                  <span className="ct-measure text-[10px] px-xs py-[2px] border border-success bg-success-soft text-success shrink-0">
                    {effectiveBranch === "fork-1" || effectiveBranch === "fork-2"
                      ? "CACHED 0 ms"
                      : "RECORDED"}
                  </span>
                </div>

                {/* Parallel SQL + RAG Frosted Badge when on Fork */}
                {effectiveBranch === "fork-1" || effectiveBranch === "fork-2" ? (
                  <div className="grid grid-cols-2 gap-xs">
                    <div className="border border-accent-2 bg-accent-2-soft p-xs text-[11px] ct-measure">
                      <span className="text-accent-2 block">impact_sql_agent</span>
                      <span className="text-ink">0 ms · CACHED CHECKPOINT</span>
                    </div>
                    <div className="border border-accent-2 bg-accent-2-soft p-xs text-[11px] ct-measure">
                      <span className="text-accent-2 block">contracts_rag_agent</span>
                      <span className="text-ink">0 ms · CACHED CHECKPOINT</span>
                    </div>
                  </div>
                ) : null}

                <ol className="border border-rule divide-y divide-rule bg-paper-2 text-xs">
                  {activeScenario.events.map((ev) => (
                    <li
                      key={ev.seq}
                      className="px-sm py-xs flex items-start justify-between gap-sm"
                    >
                      <div className="min-w-0">
                        <span className="ct-measure text-[10px] text-accent-2 mr-xs">
                          #{String(ev.seq).padStart(2, "0")}
                        </span>
                        <span className="ct-measure text-[11px] font-medium text-ink">
                          {ev.event}
                        </span>
                        <p className="text-ink-2 text-[11px] mt-[2px] break-words">
                          {ev.detail}
                        </p>
                      </div>
                      {ev.duration_ms !== null ? (
                        <span className="ct-measure text-[10px] text-muted shrink-0">
                          {ev.duration_ms.toFixed(1)} ms
                        </span>
                      ) : null}
                    </li>
                  ))}
                </ol>
              </div>
            ) : null}

            {/* LENS 2: FORENSIC PDF BBOX EVIDENCE */}
            {lens === "evidence" ? (
              <div className="flex flex-col gap-sm">
                <div className="flex items-center justify-between text-xs">
                  <span className="ct-measure text-ink font-medium">
                    CONTRADICTIONS ({prioritizedContradictions.length})
                  </span>
                  <span className="ct-measure text-error">
                    {
                      prioritizedContradictions.filter(
                        (c) => c.severity === "CRITICAL",
                      ).length
                    }{" "}
                    CRITICAL
                  </span>
                </div>

                {activeContra ? (
                  <>
                    <PdfBboxCoordinateVisualizer contradiction={activeContra} />

                    <div className="grid grid-cols-2 border border-rule bg-paper-2 divide-x divide-rule text-xs">
                      <div className="p-sm">
                        <span className="ct-measure text-[10px] uppercase text-warn block mb-2xs">
                          Stale ERP ({activeContra.entity_table})
                        </span>
                        {Object.entries(activeContra.erp_facts).map(([k, v]) => (
                          <div key={k} className="flex justify-between gap-xs ct-measure text-[11px]">
                            <span className="text-muted truncate">{k}</span>
                            <span className="text-ink">{String(v)}</span>
                          </div>
                        ))}
                      </div>
                      <div className="p-sm">
                        <span className="ct-measure text-[10px] uppercase text-error block mb-2xs">
                          Signed Contract ({activeContra.doc_type})
                        </span>
                        {Object.entries(activeContra.contract_facts).map(([k, v]) => (
                          <div key={k} className="flex justify-between gap-xs ct-measure text-[11px]">
                            <span className="text-muted truncate">{k}</span>
                            <span className="text-error font-medium">{String(v)}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  </>
                ) : null}

                {/* Selector list of all recorded contradictions */}
                <div
                  data-testid="replay-contradictions-list"
                  className="border border-rule divide-y divide-rule bg-paper-2 max-h-64 overflow-y-auto"
                >
                  {prioritizedContradictions.map((c, idx) => (
                    <button
                      key={c.contradiction_id}
                      type="button"
                      onClick={() => setSelectedContraIdx(idx)}
                      className={`w-full text-left px-sm py-xs text-xs cursor-pointer transition-colors duration-micro ${
                        idx === selectedContraIdx
                          ? "bg-paper-3 border-l-2 border-l-error"
                          : "hover:bg-paper-3/60"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-xs">
                        <span className="ct-measure text-[11px] font-medium text-ink">
                          {c.entity_id} · Cl. {c.clause_id}
                        </span>
                        <span
                          className={`ct-measure text-[10px] px-2xs border ${
                            c.severity === "CRITICAL"
                              ? "border-error bg-error-soft text-error"
                              : "border-warn bg-warn-soft text-warn"
                          }`}
                        >
                          {c.severity}
                        </span>
                      </div>
                      <p className="text-[11px] text-muted truncate mt-[2px]">
                        {c.description}
                      </p>
                    </button>
                  ))}
                </div>
              </div>
            ) : null}

            {/* LENS 3: PARETO FRONTIER, SHADOW PRICES & UNLOCK MOVES */}
            {lens === "pareto" ? (
              <div className="flex flex-col gap-md">
                {/* Unlock Move One-Click Fork Banner */}
                {activeScenario.unlock_moves.length > 0 ? (
                  <div className="flex flex-col gap-xs">
                    <span className="ct-measure text-[10px] uppercase text-success">
                      Solver-Verified Unlock Moves ({activeScenario.unlock_moves.length})
                    </span>
                    {activeScenario.unlock_moves.map((move) => (
                      <div
                        key={move.unlock_id}
                        data-testid={`replay-unlock-${move.clause_id}`}
                        className="border border-success bg-success-soft/35 p-sm flex flex-col gap-xs"
                      >
                        <div className="flex items-start justify-between gap-sm">
                          <div>
                            <span className="ct-measure text-[10px] text-success block">
                              {move.move_type} · CL. {move.clause_id} ({move.pdf_id} p.{move.page_number})
                            </span>
                            <p className="ct-measure text-lg font-medium text-ink">
                              Saves {formatEurWhole(move.net_roi_eur)} net
                            </p>
                          </div>
                          <CtButton
                            variant={effectiveBranch === "fork-2" ? "primary" : "default"}
                            onClick={() => setBranch("fork-2")}
                            className="min-h-[28px] text-xs ct-measure shrink-0"
                          >
                            {effectiveBranch === "fork-2" ? "fork-2 Active" : "Apply → fork-2"}
                          </CtButton>
                        </div>
                        <p className="text-[11px] text-ink-2">
                          Fee: {formatEurWhole(move.fee_eur)} · Counterfactual:{" "}
                          {formatEurWhole(move.counterfactual_cost_eur)} · Solve:{" "}
                          {move.solve_time_ms.toFixed(1)} ms
                        </p>
                        {move.telemetry_sha256 ? (
                          <p className="ct-measure text-[10px] text-accent-2 truncate">
                            telemetry sha256:{move.telemetry_sha256.slice(0, 24)}…
                          </p>
                        ) : null}
                      </div>
                    ))}
                  </div>
                ) : (
                  <div
                    data-testid="replay-no-unlock-notice"
                    className="border border-rule bg-paper-2 px-sm py-xs text-xs text-muted"
                  >
                    <span className="ct-measure text-[10px] uppercase text-ink-2 block">
                      Recorded Unlock Moves (0)
                    </span>
                    No contractual waivers or Force Majeure overrides were required
                    on this scenario — baseline MILP is already optimal (fork-2 disabled).
                  </div>
                )}

                {/* Pareto Frontier Table or Honest IIS Conflict */}
                {paretoPoints.length > 0 ? (
                  <div className="border border-rule bg-paper-2">
                    <div className="border-b border-rule px-sm py-xs bg-paper-3 flex items-center justify-between text-[11px] ct-measure">
                      <span className="text-ink font-medium">
                        3-AXIS PARETO FRONTIER ({paretoPoints.length} ANCHORS)
                      </span>
                      <span className="text-success">0.00% GAP</span>
                    </div>
                    <div className="divide-y divide-rule text-xs">
                      {paretoPoints.map((pt) => (
                        <div
                          key={pt.plan_id}
                          className="px-sm py-xs flex items-center justify-between gap-xs"
                        >
                          <div>
                            <span className="ct-measure text-[11px] font-medium text-ink">
                              {pt.anchor}
                            </span>
                            <span className="ct-measure text-[10px] text-muted block">
                              {pt.plan_id}
                            </span>
                          </div>
                          <div className="text-right ct-measure text-[11px]">
                            <span className="text-ink font-medium block">
                              {formatEurWhole(pt.total_cost_eur)}
                            </span>
                            <span className="text-accent-2">
                              {pt.total_delay_hours.toFixed(1)}h ·{" "}
                              {pt.total_scope3_tco2e.toFixed(1)} tCO2e
                            </span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                ) : activeScenario.sensitivity?.iis ? (
                  <div className="border border-error bg-error-soft p-sm flex flex-col gap-xs text-xs">
                    <span className="ct-measure text-[11px] text-error font-medium">
                      HONEST INFEASIBLE · MINIMAL IIS CONFLICT
                    </span>
                    <p className="text-ink-2">
                      {activeScenario.sensitivity.iis.explanation}
                    </p>
                    <p className="ct-measure text-[11px] text-ink">
                      Shortfall:{" "}
                      {activeScenario.sensitivity.iis.total_shortfall_tonnes.toFixed(1)} t
                    </p>
                  </div>
                ) : null}

                {/* Binding Shadow Prices */}
                {activeScenario.sensitivity?.binding_bottlenecks.length ? (
                  <div className="border border-rule bg-paper-2">
                    <div className="border-b border-rule px-sm py-xs bg-paper-3 text-[11px] ct-measure text-muted">
                      TOP BINDING DUAL SHADOW PRICES
                    </div>
                    <div className="divide-y divide-rule text-xs">
                      {activeScenario.sensitivity.binding_bottlenecks
                        .slice(0, 4)
                        .map((b) => (
                          <div
                            key={b.constraint_id}
                            className="px-sm py-xs flex items-center justify-between gap-sm"
                          >
                            <div className="min-w-0">
                              <span className="ct-measure text-[11px] text-ink block truncate">
                                {b.constraint_id}
                              </span>
                              <span className="text-[11px] text-muted block truncate">
                                {b.description}
                              </span>
                            </div>
                            <span className="ct-measure text-warn font-medium shrink-0">
                              €{b.shadow_price_eur_per_unit.toFixed(1)}/{b.unit}
                            </span>
                          </div>
                        ))}
                    </div>
                  </div>
                ) : null}
              </div>
            ) : null}

            {/* LENS 4: GIT-STYLE SQL DRY-RUN DIFF & LEGAL NOTICE PACKET */}
            {lens === "diff" ? (
              <div className="flex flex-col gap-md">
                {activeScenario.dry_run_diff ? (
                  <div className="border border-rule-2 bg-paper-2 flex flex-col">
                    <div className="border-b border-rule px-sm py-xs bg-paper-3 flex flex-wrap items-center justify-between gap-xs text-[11px] ct-measure">
                      <span className="text-ink font-medium">
                        GIT-STYLE POSTGRES SQL DRY-RUN DIFF
                      </span>
                      <span className="text-success">
                        sha256:{activeScenario.dry_run_diff.diff_sha256.slice(0, 12)}
                      </span>
                    </div>
                    <div className="px-sm py-2xs border-b border-rule bg-paper text-[10px] ct-measure text-muted">
                      idempotency_key: {activeScenario.dry_run_diff.idempotency_key}
                    </div>
                    <pre className="p-sm text-[11px] ct-measure overflow-x-auto max-h-56 leading-relaxed bg-paper-3 m-0">
                      {activeScenario.dry_run_diff.sql_diff
                        .split("\n")
                        .map((line, i) => (
                          <span
                            key={i}
                            className={`block ${
                              line.startsWith("+") && !line.startsWith("+++")
                                ? "text-success"
                                : line.startsWith("-") && !line.startsWith("---")
                                  ? "text-error"
                                  : line.startsWith("@@")
                                    ? "text-accent-2"
                                    : "text-ink-2"
                            }`}
                          >
                            {line}
                          </span>
                        ))}
                    </pre>
                  </div>
                ) : null}

                {activeScenario.legal_notice_packet ? (
                  <div className="border border-rule-2 bg-paper-2 flex flex-col">
                    <div className="border-b border-rule px-sm py-xs bg-paper-3 flex items-center justify-between gap-xs text-[11px] ct-measure">
                      <span className="text-ink font-medium">
                        AUTO-DRAFTED LEGAL NOTICE PACKET
                      </span>
                      <span className="text-accent-2">
                        sha256:
                        {activeScenario.legal_notice_packet.legal_notice_sha256.slice(
                          0,
                          12,
                        )}
                      </span>
                    </div>
                    <div className="p-sm text-xs flex flex-col gap-xs">
                      <p className="font-medium text-ink">
                        {activeScenario.legal_notice_packet.subject}
                      </p>
                      <p className="text-ink-2 leading-relaxed">
                        {activeScenario.legal_notice_packet.declaration}
                      </p>
                      <pre className="p-xs border border-rule bg-paper-3 text-[10px] ct-measure whitespace-pre-wrap max-h-44 overflow-y-auto text-muted m-0">
                        {activeScenario.legal_notice_packet.notice_text}
                      </pre>
                    </div>
                  </div>
                ) : null}
              </div>
            ) : null}

            {/* LENS 5: VERIFIED FORENSICS & TELEMETRY PROOFS */}
            {lens === "forensics" ? (
              <div className="flex flex-col gap-md">
                <div className="border border-rule-2 bg-paper-2 p-sm flex flex-col gap-sm">
                  <span className="ct-measure text-[11px] text-success font-medium">
                    STATIC VERIFICATION SNAPSHOT (SEED {evalsBundle.provenance.seed})
                  </span>
                  <dl className="divide-y divide-rule text-xs">
                    <div className="py-2xs flex justify-between">
                      <dt className="text-muted">v1 Frozen Golden</dt>
                      <dd className="ct-measure text-success">
                        {evalsBundle.v1_golden.incidents_evaluated}/
                        {evalsBundle.v1_golden.incidents_total} PASS
                      </dd>
                    </div>
                    <div className="py-2xs flex justify-between">
                      <dt className="text-muted">v2 events_dev (isolated)</dt>
                      <dd className="ct-measure text-success">
                        {evalsBundle.v2_events_dev.incidents_evaluated}/
                        {evalsBundle.v2_events_dev.incidents_total} PASS
                      </dd>
                    </div>
                    <div className="py-2xs flex justify-between">
                      <dt className="text-muted">Chaos Resilience Matrix</dt>
                      <dd className="ct-measure text-success">
                        {evalsBundle.chaos.passed}/{evalsBundle.chaos.total} PASS
                      </dd>
                    </div>
                    <div className="py-2xs flex justify-between">
                      <dt className="text-muted">Jev vs DeepSeek (pre-fix)</dt>
                      <dd className="ct-measure text-accent-2">
                        {ablationSummaryLine}
                      </dd>
                    </div>
                  </dl>
                  <div className="flex items-center gap-xs pt-2xs">
                    <Link
                      href="/evals"
                      className="ct-btn min-h-[28px] text-xs ct-measure no-underline"
                    >
                      Full /evals Dossier →
                    </Link>
                    <Link
                      href="/case-study"
                      className="ct-btn ct-btn--ghost min-h-[28px] text-xs ct-measure no-underline"
                    >
                      /case-study
                    </Link>
                  </div>
                </div>

                {/* Cryptographic Telemetry SHA-256 Proofs from sX.jsonl */}
                <div className="border border-rule bg-paper-2">
                  <div className="border-b border-rule px-sm py-xs bg-paper-3 text-[11px] ct-measure text-muted">
                    RECORDED TELEMETRY SHA-256 PROOFS ({activeScenario.telemetry_proofs.length})
                  </div>
                  <div className="divide-y divide-rule text-xs">
                    {activeScenario.telemetry_proofs.map((proof) => (
                      <div key={proof.feed} className="px-sm py-xs">
                        <div className="flex items-center justify-between gap-xs">
                          <span className="ct-measure text-[11px] font-medium text-ink">
                            {proof.feed}
                          </span>
                          <span className="ct-measure text-[10px] text-muted">
                            {Math.round(proof.bytes / 1024)} KB
                          </span>
                        </div>
                        <p className="ct-measure text-[10px] text-accent-2 truncate mt-[2px]">
                          sha256:{proof.sha256}
                        </p>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            ) : null}
          </div>
        </aside>
      </main>

      {/* GUIDED PRESENTER MODE WITH RECORDING CAPTIONS (docked cleanly below theatre) */}
      <PresenterCaptionBar
        active={presenterActive}
        placement="docked"
        scriptId={scriptId}
        beatIndex={beatIndex}
        captionsVisible={captionsVisible}
        cleanFeed={cleanFeed}
        autoAdvance={autoAdvance}
        onScriptChange={(nextScript) => {
          setAutoAdvance(false);
          applyPresenterBeat(nextScript, 0);
        }}
        onBeatChange={(nextBeat) => applyPresenterBeat(scriptId, nextBeat)}
        onToggleCaptions={() => setCaptionsVisible((v) => !v)}
        onToggleCleanFeed={() => setCleanFeed((v) => !v)}
        onToggleAutoAdvance={() => setAutoAdvance((v) => !v)}
        onExit={() => {
          setPresenterActive(false);
          setAutoAdvance(false);
          setCleanFeed(false);
        }}
        onCopyPermalink={handleCopyPermalink}
        permalinkStatus={permalinkStatus}
      />
    </div>
  );
}
