"use client";

import { useMemo, useState, type FormEvent, type KeyboardEvent } from "react";
import type {
  DataRegionState,
  ParetoBranchSnapshot,
  ParetoPointSummary,
  ScenarioDescriptor,
  SensitivityReportSummary,
  SolverStatus,
  StreamConnectionState,
  UnlockMoveSummary,
} from "@/types/control-tower";
import {
  PARETO_SVG_HEIGHT,
  PARETO_SVG_WIDTH,
  PLOT_2D_BOUNDS,
  buildParetoPlotModel,
  formatCompactEur,
  formatSignedEur,
  getQuickTimeTravelChips,
  rankUnlockMoves,
  type ParetoProjectionMode,
  type PlottedParetoNode,
  type QuickTimeTravelChip,
} from "@/lib/pareto-chart";
import type { RiskStreamProgress } from "@/lib/v2-surfaces";
import { CtButton, CtStateFrame } from "@/components/ui/Primitives";

const EUR_FULL = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 0,
});

export interface ForkReceiptMeta {
  branchId: string;
  parentBranchId: string;
  branchKind: "nl_constraint" | "unlock_move";
  forkReason: string;
  recomputedEvidenceCalls: number;
  latencyMs: number | null;
}

export interface TimeTravelCommandBarProps {
  scenarioId: ScenarioDescriptor["id"];
  unlockMoves: readonly UnlockMoveSummary[];
  nlInput: string;
  nlError: string | null;
  onNlInputChange: (value: string) => void;
  onSubmitCommand: (command: string) => void;
  canFork: boolean;
  isBusy: boolean;
  activeBranchId: string;
  lastForkMeta: ForkReceiptMeta | null;
  inputId?: string;
}

/**
 * Time-Travel NL command bar with verified ES/EN quick chips.
 * Anchors forks at PostgresSaver `evidence_join` with 0 SQL/RAG recalls.
 */
export function TimeTravelCommandBar({
  scenarioId,
  unlockMoves,
  nlInput,
  nlError,
  onNlInputChange,
  onSubmitCommand,
  canFork,
  isBusy,
  activeBranchId,
  lastForkMeta,
  inputId = "ct-time-travel-input",
}: TimeTravelCommandBarProps) {
  const chips = useMemo(
    () => getQuickTimeTravelChips(scenarioId, unlockMoves),
    [scenarioId, unlockMoves],
  );

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    onSubmitCommand(nlInput);
  };

  const handleChipClick = (chip: QuickTimeTravelChip) => {
    onNlInputChange(chip.command);
    if (canFork && !isBusy) {
      onSubmitCommand(chip.command);
    }
  };

  return (
    <form
      onSubmit={handleSubmit}
      aria-label="Time-Travel natural language fork"
      className="border-t border-rule bg-paper-2 px-md py-sm flex flex-col gap-xs shrink-0"
      noValidate
    >
      <div className="flex items-center justify-between gap-sm">
        <label htmlFor={inputId} className="text-xs font-medium text-ink-2">
          Time-Travel fork (ES / EN)
        </label>
        <span className="ct-measure text-[11px] text-accent-2 truncate">
          {lastForkMeta
            ? `${lastForkMeta.branchId} · ${lastForkMeta.recomputedEvidenceCalls} SQL/RAG${
                lastForkMeta.latencyMs !== null
                  ? ` · ${Math.round(lastForkMeta.latencyMs)} ms`
                  : ""
              }`
            : `Branch ${activeBranchId} · evidence_join`}
        </span>
      </div>

      {/* Quick chips verified against backend constraint_parser */}
      <div
        role="group"
        aria-label="Quick Time-Travel constraints"
        className="flex flex-wrap items-center gap-2xs"
      >
        {chips.map((chip) => {
          const isUnlockChip = chip.category === "unlock";
          return (
            <button
              key={chip.id}
              type="button"
              disabled={isBusy}
              title={chip.command}
              onClick={() => handleChipClick(chip)}
              className={`px-xs py-[3px] border text-[11px] ct-measure transition-colors duration-micro ease-ct-out cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed ${
                isUnlockChip
                  ? "border-success bg-success-soft text-success hover:bg-paper-2 hover:text-ink"
                  : "border-rule-2 bg-paper-3 text-ink-2 hover:bg-paper hover:text-ink hover:border-muted"
              }`}
            >
              <span aria-hidden="true" className="mr-3xs opacity-75">
                {isUnlockChip ? "↗" : "×"}
              </span>
              {chip.label}
            </button>
          );
        })}
      </div>

      <div className="flex items-stretch gap-xs">
        <input
          id={inputId}
          type="text"
          value={nlInput}
          onChange={(e) => onNlInputChange(e.target.value)}
          aria-invalid={nlError ? "true" : undefined}
          aria-describedby={`${inputId}-helper`}
          placeholder="No uses el almacén de Valencia"
          className="ct-input"
          disabled={isBusy}
        />
        <CtButton type="submit" variant="primary" loading={isBusy}>
          Fork
        </CtButton>
      </div>

      <p
        id={`${inputId}-helper`}
        className={`text-[11px] min-h-[1rem] ${
          nlError ? "text-error" : "text-muted-2"
        }`}
      >
        {nlError ??
          (canFork
            ? "Click a quick chip or type a ban/waiver — 0 SQL or RAG recalls."
            : "Inject a disruption first to anchor evidence_join for live forks.")}
      </p>
    </form>
  );
}

export interface ParetoPanelProps {
  dataState: DataRegionState;
  scenario: ScenarioDescriptor;
  streamState: StreamConnectionState;
  streamError: string | null;
  onRetry: () => void;
  activeBranchId: string;
  paretoStatus: SolverStatus | null;
  paretoPoints: readonly ParetoPointSummary[];
  selectedPlanId: string | null;
  hoveredPlanId: string | null;
  onSelectPlan: (planId: string) => void;
  onHoverPlan: (planId: string | null) => void;
  ghostBranch: ParetoBranchSnapshot | null;
  sensitivity: SensitivityReportSummary | null;
  unlockMoves: readonly UnlockMoveSummary[];
  appliedUnlock: UnlockMoveSummary | null;
  appliedUnlockIds: ReadonlySet<string>;
  pendingUnlockId: string | null;
  onApplyUnlockMove: (move: UnlockMoveSummary) => void;
  canFork: boolean;
  nlInput: string;
  nlError: string | null;
  onNlInputChange: (value: string) => void;
  onSubmitTimeTravel: (command: string) => void;
  lastForkMeta: ForkReceiptMeta | null;
  showTimeTravelBar?: boolean;
  /** Async Monte Carlo P50/P90 risk envelope streamed via POST /risk/envelope SSE. */
  riskProgress?: RiskStreamProgress | null;
  onRefreshRisk?: () => void;
  /** Trigger the Why-this-plan explainability drawer. */
  onOpenWhyThisPlan?: () => void;
}

/**
 * Interactive 3-Axis Pareto Frontier SVG (Cost EUR x Delay h x Scope 3 tCO2e),
 * solver-proven 1-click Unlock Moves banners (shifting the frontier live),
 * IIS/shadow-price diagnostics, and Time-Travel NL command bar with quick chips.
 *
 * Technical-Brutalist Obsidian / SpaceX-Rim craft (D18): zero cloned cards,
 * 1px structural hairline rules, L-tick instrument framing, and tabular numerals.
 */
export function ParetoPanel({
  dataState,
  scenario,
  streamState,
  streamError,
  onRetry,
  activeBranchId,
  paretoStatus,
  paretoPoints,
  selectedPlanId,
  hoveredPlanId,
  onSelectPlan,
  onHoverPlan,
  ghostBranch,
  sensitivity,
  unlockMoves,
  appliedUnlock,
  appliedUnlockIds,
  pendingUnlockId,
  onApplyUnlockMove,
  canFork,
  nlInput,
  nlError,
  onNlInputChange,
  onSubmitTimeTravel,
  lastForkMeta,
  showTimeTravelBar = true,
  riskProgress = null,
  onRefreshRisk,
  onOpenWhyThisPlan,
}: ParetoPanelProps) {
  const [projection, setProjection] = useState<ParetoProjectionMode>("2d_z");
  const [showRiskBands, setShowRiskBands] = useState(true);
  const [hoveredUnlockId, setHoveredUnlockId] = useState<string | null>(null);

  const rankedUnlocks = useMemo(() => rankUnlockMoves(unlockMoves), [unlockMoves]);

  const previewUnlock = useMemo(() => {
    if (!hoveredUnlockId) {
      return null;
    }
    const candidate = unlockMoves.find((u) => u.waiver_id === hoveredUnlockId);
    if (!candidate || appliedUnlockIds.has(candidate.waiver_id)) {
      return null;
    }
    return candidate;
  }, [appliedUnlockIds, hoveredUnlockId, unlockMoves]);

  const plot = useMemo(
    () =>
      buildParetoPlotModel({
        points: paretoPoints,
        activeBranchId,
        selectedPlanId,
        projection,
        ghostBranch,
        appliedUnlock,
        previewUnlock,
        riskEnvelope: showRiskBands ? (riskProgress?.envelope ?? null) : null,
      }),
    [
      paretoPoints,
      activeBranchId,
      selectedPlanId,
      projection,
      ghostBranch,
      appliedUnlock,
      previewUnlock,
      showRiskBands,
      riskProgress?.envelope,
    ],
  );

  const inspectedNode: PlottedParetoNode | null = useMemo(() => {
    if (plot.activeNodes.length === 0) {
      return null;
    }
    if (hoveredPlanId) {
      const hovered = plot.activeNodes.find((n) => n.planId === hoveredPlanId);
      if (hovered) {
        return hovered;
      }
    }
    if (selectedPlanId) {
      const selected = plot.activeNodes.find((n) => n.planId === selectedPlanId);
      if (selected) {
        return selected;
      }
    }
    return plot.activeNodes[0] ?? null;
  }, [hoveredPlanId, plot.activeNodes, selectedPlanId]);

  const isPreviewingHover =
    hoveredPlanId !== null && hoveredPlanId !== selectedPlanId;
  const isInfeasible =
    paretoStatus === "INFEASIBLE" ||
    (plot.activeNodes.length === 0 && sensitivity?.status === "INFEASIBLE");
  const isStreamBusy =
    streamState === "connecting" || streamState === "streaming";

  const handleNodeKeyDown = (
    event: KeyboardEvent<SVGGElement>,
    index: number,
    planId: string,
  ) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onSelectPlan(planId);
      return;
    }
    if (
      (event.key === "ArrowRight" || event.key === "ArrowDown") &&
      plot.activeNodes.length > 1
    ) {
      event.preventDefault();
      const next = plot.activeNodes[(index + 1) % plot.activeNodes.length];
      if (next) {
        onSelectPlan(next.planId);
      }
    } else if (
      (event.key === "ArrowLeft" || event.key === "ArrowUp") &&
      plot.activeNodes.length > 1
    ) {
      event.preventDefault();
      const prev =
        plot.activeNodes[
          (index - 1 + plot.activeNodes.length) % plot.activeNodes.length
        ];
      if (prev) {
        onSelectPlan(prev.planId);
      }
    }
  };

  const topBottlenecks = sensitivity?.binding_bottlenecks.slice(0, 2) ?? [];

  /* Render inspected (hovered or selected) node last so its halo and label never sit beneath a neighbor */
  const orderedSvgNodes = useMemo(() => {
    const entries = plot.activeNodes.map((node, index) => ({ node, index }));
    if (!inspectedNode) {
      return entries;
    }
    return entries.sort((a, b) => {
      const aTop = a.node.planId === inspectedNode.planId ? 1 : 0;
      const bTop = b.node.planId === inspectedNode.planId ? 1 : 0;
      return aTop - bTop;
    });
  }, [inspectedNode, plot.activeNodes]);

  return (
    <div
      id="pareto-unlocks-slot"
      className="h-full flex flex-col min-h-0 bg-paper"
    >
      <div className="flex-1 min-h-0 overflow-y-auto">
        <CtStateFrame
          state={dataState}
          emptyTitle={scenario.title}
          emptyDescription={`${scenario.primaryMechanism}. Press Inject to compute the 3-axis MILP Pareto frontier and solver-proven waivers.`}
          emptyActionLabel="Inject disruption"
          onEmptyAction={onRetry}
          errorMessage={streamError}
          onRetry={onRetry}
          loadingRows={4}
        >
          <div className="flex flex-col">
            {/* 1. Instrument Header Bar: Branch Status + 2D+Z / 3D ISO Projection Switch */}
            <div className="flex items-center justify-between gap-sm px-md py-xs border-b border-rule bg-paper-2">
              <div className="flex items-center gap-xs min-w-0">
                <span className="text-xs font-medium text-ink">
                  Pareto Frontier
                </span>
                <span
                  className={`ct-measure text-[11px] px-2xs py-[1px] border ${
                    isInfeasible
                      ? "border-error text-error bg-error-soft"
                      : activeBranchId !== "v1"
                        ? "border-accent-2 text-accent-2 bg-accent-2-soft"
                        : "border-rule-2 text-muted bg-paper-3"
                  }`}
                >
                  {activeBranchId} · {paretoStatus ?? (isInfeasible ? "INFEASIBLE" : "READY")}
                </span>
              </div>

              <div className="flex items-center gap-xs shrink-0">
                {onOpenWhyThisPlan ? (
                  <button
                    type="button"
                    data-testid="why-this-plan-btn"
                    onClick={onOpenWhyThisPlan}
                    className="px-xs py-[3px] border border-rule-2 bg-paper-3 text-ink-2 hover:text-ink hover:border-muted ct-measure text-[11px] transition-colors duration-micro ease-ct-out cursor-pointer"
                  >
                    Why?
                  </button>
                ) : null}

                <div
                  role="group"
                  aria-label="Pareto axis projection"
                  className="inline-flex items-stretch border border-rule-2 bg-paper-3 shrink-0"
                >
                  {(
                    [
                      { id: "2d_z", label: "2D+Z" },
                      { id: "iso_3d", label: "3D ISO" },
                    ] as const
                  ).map((mode) => (
                    <button
                      key={mode.id}
                      type="button"
                      aria-pressed={projection === mode.id}
                      onClick={() => setProjection(mode.id)}
                      className={`px-xs py-[3px] ct-measure text-[11px] transition-colors duration-micro ease-ct-out cursor-pointer ${
                        projection === mode.id
                          ? "bg-accent text-accent-ink font-medium"
                          : "text-muted hover:text-ink"
                      }`}
                    >
                      {mode.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* 1b. Async Monte Carlo P50/P90 Risk Band Telemetry Strip (SSE Velocity 2) */}
            {riskProgress && riskProgress.status !== "idle" ? (
              <div
                data-testid="pareto-risk-strip"
                className="px-md py-2xs border-b border-rule bg-paper-3 flex flex-col gap-3xs"
              >
                <div className="flex items-center justify-between gap-xs">
                  <div className="flex items-center gap-xs min-w-0">
                    <span className="ct-measure text-[10px] uppercase tracking-[0.06em] text-warn font-medium">
                      MC P50/P90
                    </span>
                    <span className="ct-measure text-[10px] text-muted truncate">
                      {riskProgress.status === "streaming"
                        ? `${riskProgress.receivedCount}/${riskProgress.expectedCount} SSE…`
                        : riskProgress.source === "sse"
                          ? `${riskProgress.receivedCount} scen · ${
                              riskProgress.computeMs !== null
                                ? `${Math.round(riskProgress.computeMs)} ms`
                                : "SSE"
                            }`
                          : `${riskProgress.receivedCount} scen · seeded`}
                    </span>
                  </div>
                  <div className="flex items-center gap-2xs shrink-0">
                    <button
                      type="button"
                      aria-pressed={showRiskBands}
                      onClick={() => setShowRiskBands((v) => !v)}
                      className={`ct-measure text-[10px] px-[5px] py-[1px] border cursor-pointer ${
                        showRiskBands
                          ? "border-warn bg-warn-soft text-warn"
                          : "border-rule-2 bg-paper text-muted hover:text-ink"
                      }`}
                    >
                      {showRiskBands ? "Bands ON" : "Bands OFF"}
                    </button>
                    {onRefreshRisk ? (
                      <button
                        type="button"
                        data-testid="pareto-risk-rerun-btn"
                        disabled={riskProgress.status === "streaming"}
                        onClick={onRefreshRisk}
                        className="ct-measure text-[10px] px-[5px] py-[1px] border border-rule-2 bg-paper text-ink-2 hover:text-ink disabled:opacity-50 cursor-pointer"
                      >
                        {riskProgress.status === "streaming" ? "…" : "Sample"}
                      </button>
                    ) : null}
                  </div>
                </div>

                {riskProgress.envelope ? (
                  <div className="grid grid-cols-3 divide-x divide-rule border border-rule bg-paper">
                    <div className="px-xs py-[3px]">
                      <span className="block ct-measure text-[9px] text-muted-2 uppercase">
                        P50 Cost
                      </span>
                      <span className="ct-measure text-[11px] font-medium text-accent-2">
                        {formatCompactEur(riskProgress.envelope.cost_eur.p50)}
                      </span>
                    </div>
                    <div className="px-xs py-[3px]">
                      <span className="block ct-measure text-[9px] text-muted-2 uppercase">
                        P90 Cost
                      </span>
                      <span className="ct-measure text-[11px] font-medium text-warn">
                        {formatCompactEur(riskProgress.envelope.cost_eur.p90)}
                      </span>
                    </div>
                    <div className="px-xs py-[3px]">
                      <span className="block ct-measure text-[9px] text-muted-2 uppercase">
                        VaR 95%
                      </span>
                      <span className="ct-measure text-[11px] font-medium text-error">
                        {formatCompactEur(riskProgress.envelope.var_95_eur)}
                      </span>
                    </div>
                  </div>
                ) : null}
              </div>
            ) : null}

            {/* 2. Scale-Jump Active Plan Telemetry Ledger (Zero Cards, 1px Vertical Rules) */}
            {inspectedNode ? (
              <div className="border-b border-rule bg-paper">
                <div className="flex items-center justify-between gap-sm px-md pt-sm pb-2xs">
                  <div className="flex items-center gap-xs min-w-0">
                    <span className="text-xs font-medium text-ink truncate">
                      {inspectedNode.anchorLabel}
                    </span>
                    <span
                      className={`ct-measure text-[10px] uppercase tracking-wider ${
                        isPreviewingHover ? "text-accent-2" : "text-muted-2"
                      }`}
                    >
                      {isPreviewingHover ? "Live map preview" : "Locked on map"}
                    </span>
                  </div>

                  {plot.shiftDelta ? (
                    <span
                      className={`ct-measure text-[11px] font-medium ${
                        plot.shiftDelta.deltaCostEur < 0
                          ? "text-success"
                          : plot.shiftDelta.deltaCostEur > 0
                            ? "text-warn"
                            : "text-muted"
                      }`}
                    >
                      {formatSignedEur(plot.shiftDelta.deltaCostEur)} vs{" "}
                      {plot.shiftDelta.fromBranchId}
                    </span>
                  ) : null}
                </div>

                {/* Three-axis numerical readout divided by crisp 1px hairlines */}
                <div className="grid grid-cols-3 divide-x divide-rule border-t border-rule">
                  <div className="px-sm py-xs min-w-0">
                    <span className="block text-[10px] text-muted-2">
                      {plot.appliedReliefEur > 0 ? "Net Cost (Relief)" : "Total Cost"}
                    </span>
                    <span className="ct-measure text-hud-sub font-medium text-ink block mt-[2px] truncate">
                      {EUR_FULL.format(inspectedNode.effectiveCostEur)}
                    </span>
                    {plot.appliedReliefEur > 0 ? (
                      <span className="ct-measure text-[10px] text-success block">
                        raw {formatCompactEur(inspectedNode.rawCostEur)}
                      </span>
                    ) : null}
                  </div>

                  <div className="px-sm py-xs min-w-0">
                    <span className="block text-[10px] text-muted-2">
                      {plot.delayMetric === "weighted_transit"
                        ? "Transit / SLA"
                        : "SLA Delay"}
                    </span>
                    <span className="ct-measure text-hud-sub font-medium text-ink block mt-[2px]">
                      {inspectedNode.delayMetricValue.toFixed(1)} h
                    </span>
                    <span className="ct-measure text-[10px] text-muted block">
                      {plot.delayMetric === "weighted_transit"
                        ? `${inspectedNode.slaDelayHours.toFixed(1)} h SLA breach`
                        : inspectedNode.weightedTransitHours !== null
                          ? `${inspectedNode.weightedTransitHours.toFixed(1)} h transit`
                          : "72 h horizon"}
                    </span>
                  </div>

                  <div className="px-sm py-xs min-w-0">
                    <span className="block text-[10px] text-muted-2">
                      Scope 3 CO2e
                    </span>
                    <span
                      className="ct-measure text-hud-sub font-medium block mt-[2px]"
                      style={{ color: inspectedNode.carbonColorVar }}
                    >
                      {inspectedNode.scope3Tco2e.toFixed(1)} t
                    </span>
                    <span className="ct-measure text-[10px] text-muted block truncate">
                      {typeof inspectedNode.point.rail_share_pct === "number"
                        ? `${Math.round(inspectedNode.point.rail_share_pct)}% rail · ${Math.round(
                            inspectedNode.point.truck_share_pct ?? 0,
                          )}% trk`
                        : "REData + MITECO"}
                    </span>
                  </div>
                </div>

                {/* Micro 3-mode composition bar when shares are available */}
                {typeof inspectedNode.point.truck_share_pct === "number" ? (
                  <div className="px-md py-2xs border-t border-rule bg-paper-3 flex items-center gap-xs">
                    <div
                      className="flex-1 h-[4px] flex bg-paper-2 overflow-hidden"
                      aria-label={`Modal split: ${Math.round(inspectedNode.point.truck_share_pct ?? 0)}% truck, ${Math.round(inspectedNode.point.rail_share_pct ?? 0)}% rail, ${Math.round(inspectedNode.point.sea_share_pct ?? 0)}% sea`}
                    >
                      <span
                        style={{
                          width: `${Math.max(0, inspectedNode.point.truck_share_pct ?? 0)}%`,
                          backgroundColor: "var(--color-warn)",
                        }}
                      />
                      <span
                        style={{
                          width: `${Math.max(0, inspectedNode.point.rail_share_pct ?? 0)}%`,
                          backgroundColor: "var(--color-accent-2)",
                        }}
                      />
                      <span
                        style={{
                          width: `${Math.max(0, inspectedNode.point.sea_share_pct ?? 0)}%`,
                          backgroundColor: "var(--color-success)",
                        }}
                      />
                    </div>
                    <span className="ct-measure text-[10px] text-muted shrink-0">
                      TRK {Math.round(inspectedNode.point.truck_share_pct ?? 0)}% ·
                      RAIL {Math.round(inspectedNode.point.rail_share_pct ?? 0)}% ·
                      SEA {Math.round(inspectedNode.point.sea_share_pct ?? 0)}%
                    </span>
                  </div>
                ) : null}

                {inspectedNode.vipCliffsTriggered.length > 0 ? (
                  <div
                    role="status"
                    className="px-md py-2xs border-t border-error bg-error-soft flex items-center justify-between gap-xs"
                  >
                    <span className="ct-measure text-[11px] font-medium text-error">
                      VIP CLIFF TRIGGERED
                    </span>
                    <span className="ct-measure text-[11px] text-ink truncate">
                      {inspectedNode.vipCliffsTriggered.join(", ")}
                    </span>
                  </div>
                ) : null}
              </div>
            ) : null}

            {/* 3. Main Interactive 3-Axis Pareto SVG Instrument OR INFEASIBLE IIS Readout */}
            <div className="p-md border-b border-rule">
              {isInfeasible ? (
                <section
                  aria-label="Solver INFEASIBLE IIS diagnostic"
                  className="ct-ticks border border-error bg-error-soft p-sm flex flex-col gap-xs"
                >
                  <div className="flex items-center justify-between gap-xs">
                    <span className="ct-measure text-xs font-medium text-error">
                      INFEASIBLE · MINIMAL IIS CONFLICT
                    </span>
                    {sensitivity?.iis ? (
                      <span className="ct-measure text-xs text-ink">
                        {sensitivity.iis.total_shortfall_tonnes.toFixed(1)} t shortfall
                      </span>
                    ) : null}
                  </div>

                  {sensitivity?.iis ? (
                    <>
                      <p className="text-xs text-ink-2">
                        {sensitivity.iis.explanation ||
                          "Operator and disruption constraints leave unmet demand across the 72 h horizon."}
                      </p>

                      <div className="flex flex-wrap gap-2xs">
                        {sensitivity.iis.constraint_ids.map((cid) => (
                          <span
                            key={cid}
                            className="ct-measure text-[11px] px-xs py-[2px] border border-error bg-paper-3 text-error"
                          >
                            {cid}
                          </span>
                        ))}
                      </div>

                      {Object.keys(sensitivity.iis.shortfall_by_sku_t).length > 0 ? (
                        <div className="border-t border-rule pt-xs flex flex-col gap-3xs">
                          {Object.entries(sensitivity.iis.shortfall_by_sku_t).map(
                            ([sku, tonnes]) => {
                              const pct =
                                sensitivity.iis &&
                                sensitivity.iis.total_shortfall_tonnes > 0
                                  ? Math.min(
                                      100,
                                      (tonnes /
                                        sensitivity.iis.total_shortfall_tonnes) *
                                        100,
                                    )
                                  : 0;
                              return (
                                <div
                                  key={sku}
                                  className="grid grid-cols-[96px_1fr_54px] items-center gap-xs"
                                >
                                  <span className="ct-measure text-[10px] text-ink-2 truncate">
                                    {sku}
                                  </span>
                                  <div className="h-[4px] bg-paper-3">
                                    <div
                                      className="h-full bg-error"
                                      style={{ width: `${pct}%` }}
                                    />
                                  </div>
                                  <span className="ct-measure text-[10px] text-error text-right">
                                    {tonnes.toFixed(1)} t
                                  </span>
                                </div>
                              );
                            },
                          )}
                        </div>
                      ) : null}
                    </>
                  ) : (
                    <p className="text-xs text-ink-2">
                      No feasible 72 h schedule satisfies all active constraints on{" "}
                      {activeBranchId}. Apply a contractual unlock below or fork a
                      different constraint.
                    </p>
                  )}

                  {ghostBranch && ghostBranch.points.length > 0 ? (
                    <p className="ct-measure text-[11px] text-muted border-t border-rule pt-2xs">
                      Previous feasible baseline: {ghostBranch.branchId} (
                      {EUR_FULL.format(
                        Math.max(
                          0,
                          (ghostBranch.points[0]?.total_cost_eur ?? 0) -
                            ghostBranch.appliedReliefEur,
                        ),
                      )}
                      )
                    </p>
                  ) : null}
                </section>
              ) : (
                <div className="ct-ticks border border-rule bg-paper-3">
                  <svg
                    viewBox={`0 0 ${PARETO_SVG_WIDTH} ${PARETO_SVG_HEIGHT}`}
                    className="w-full h-auto select-none"
                    role="img"
                    aria-label={`Interactive 3-axis Pareto frontier (${plot.projection === "iso_3d" ? "3D isometric" : "Cost vs Delay with Scope 3 carbon"}): ${plot.activeNodes.length} plans on branch ${activeBranchId}`}
                    onMouseLeave={() => onHoverPlan(null)}
                  >
                    {plot.projection === "2d_z" ? (
                      <g>
                        {/* Vertical cost grid & ticks */}
                        {plot.costDomain.ticks.map((tick, idx) => {
                          const ratio =
                            idx / Math.max(1, plot.costDomain.ticks.length - 1);
                          const x =
                            PLOT_2D_BOUNDS.left +
                            ratio * (PLOT_2D_BOUNDS.right - PLOT_2D_BOUNDS.left);
                          return (
                            <g key={`x-${idx}`}>
                              <line
                                x1={x}
                                y1={PLOT_2D_BOUNDS.top}
                                x2={x}
                                y2={PLOT_2D_BOUNDS.bottom}
                                stroke="var(--color-rule)"
                                strokeWidth="0.8"
                                strokeDasharray={idx === 0 ? undefined : "2 3"}
                              />
                              <text
                                x={x}
                                y={PLOT_2D_BOUNDS.bottom + 14}
                                textAnchor="middle"
                                fill="var(--color-ink-2)"
                                fontSize="9.5"
                                fontFamily="var(--font-outlier)"
                              >
                                {formatCompactEur(tick)}
                              </text>
                            </g>
                          );
                        })}

                        {/* Horizontal delay/transit grid & ticks */}
                        {plot.delayDomain.ticks.map((tick, idx) => {
                          const ratio =
                            idx / Math.max(1, plot.delayDomain.ticks.length - 1);
                          const y =
                            PLOT_2D_BOUNDS.bottom -
                            ratio * (PLOT_2D_BOUNDS.bottom - PLOT_2D_BOUNDS.top);
                          return (
                            <g key={`y-${idx}`}>
                              <line
                                x1={PLOT_2D_BOUNDS.left}
                                y1={y}
                                x2={PLOT_2D_BOUNDS.right}
                                y2={y}
                                stroke="var(--color-rule)"
                                strokeWidth="0.8"
                                strokeDasharray={idx === 0 ? undefined : "2 3"}
                              />
                              <text
                                x={PLOT_2D_BOUNDS.left - 7}
                                y={y + 3}
                                textAnchor="end"
                                fill="var(--color-ink-2)"
                                fontSize="9.5"
                                fontFamily="var(--font-outlier)"
                              >
                                {tick.toFixed(1)}h
                              </text>
                            </g>
                          );
                        })}

                        {/* Axes titles */}
                        <text
                          x={(PLOT_2D_BOUNDS.left + PLOT_2D_BOUNDS.right) / 2}
                          y={PARETO_SVG_HEIGHT - 8}
                          textAnchor="middle"
                          fill="var(--color-muted)"
                          fontSize="9"
                          fontFamily="var(--font-outlier)"
                        >
                          {plot.appliedReliefEur > 0
                            ? "NET COST AFTER RELIEF (EUR) ← LOWER"
                            : "TOTAL COST (EUR) ← LOWER"}
                        </text>
                        <text
                          x={12}
                          y={(PLOT_2D_BOUNDS.top + PLOT_2D_BOUNDS.bottom) / 2}
                          textAnchor="middle"
                          fill="var(--color-muted)"
                          fontSize="9"
                          fontFamily="var(--font-outlier)"
                          transform={`rotate(-90 12 ${(PLOT_2D_BOUNDS.top + PLOT_2D_BOUNDS.bottom) / 2})`}
                        >
                          {plot.delayAxisLabel.toUpperCase()}
                        </text>

                        {/* Utopia indicator */}
                        <text
                          x={PLOT_2D_BOUNDS.left + 5}
                          y={PLOT_2D_BOUNDS.bottom - 5}
                          fill="var(--color-muted-2)"
                          fontSize="8"
                          fontFamily="var(--font-outlier)"
                        >
                          ↙ UTOPIA
                        </text>
                      </g>
                    ) : (
                      /* 3D Isometric Wireframe Cube (Cost x Delay x Scope 3 Z-elevation) */
                      <g>
                        {plot.isoCube.floorGridLines.map((ln, idx) => (
                          <line
                            key={`fg-${idx}`}
                            x1={ln.x1}
                            y1={ln.y1}
                            x2={ln.x2}
                            y2={ln.y2}
                            stroke="var(--color-rule)"
                            strokeWidth="0.7"
                            strokeDasharray="2 3"
                          />
                        ))}

                        {/* Floor diamond */}
                        <polygon
                          points={`${plot.isoCube.origin[0]},${plot.isoCube.origin[1]} ${plot.isoCube.xEnd[0]},${plot.isoCube.xEnd[1]} ${plot.isoCube.xyEnd[0]},${plot.isoCube.xyEnd[1]} ${plot.isoCube.yEnd[0]},${plot.isoCube.yEnd[1]}`}
                          fill="none"
                          stroke="var(--color-rule-2)"
                          strokeWidth="1"
                        />
                        {/* Back vertical edges (Z-axis = Scope 3 tCO2e) */}
                        <line
                          x1={plot.isoCube.origin[0]}
                          y1={plot.isoCube.origin[1]}
                          x2={plot.isoCube.zEnd[0]}
                          y2={plot.isoCube.zEnd[1]}
                          stroke="var(--color-rule-2)"
                          strokeWidth="1"
                        />
                        <line
                          x1={plot.isoCube.xEnd[0]}
                          y1={plot.isoCube.xEnd[1]}
                          x2={plot.isoCube.xzEnd[0]}
                          y2={plot.isoCube.xzEnd[1]}
                          stroke="var(--color-rule)"
                          strokeWidth="0.8"
                          strokeDasharray="2 3"
                        />
                        <line
                          x1={plot.isoCube.yEnd[0]}
                          y1={plot.isoCube.yEnd[1]}
                          x2={plot.isoCube.yzEnd[0]}
                          y2={plot.isoCube.yzEnd[1]}
                          stroke="var(--color-rule)"
                          strokeWidth="0.8"
                          strokeDasharray="2 3"
                        />
                        {/* Top wireframe rim */}
                        <polyline
                          points={`${plot.isoCube.yzEnd[0]},${plot.isoCube.yzEnd[1]} ${plot.isoCube.zEnd[0]},${plot.isoCube.zEnd[1]} ${plot.isoCube.xzEnd[0]},${plot.isoCube.xzEnd[1]}`}
                          fill="none"
                          stroke="var(--color-rule)"
                          strokeWidth="0.8"
                        />

                        {/* 3D Axis labels */}
                        <text
                          x={plot.isoCube.zEnd[0]}
                          y={plot.isoCube.zEnd[1] - 10}
                          textAnchor="middle"
                          fill="var(--color-success)"
                          fontSize="8.5"
                          fontFamily="var(--font-outlier)"
                        >
                          Z · SCOPE 3 ({plot.carbonDomain.max.toFixed(0)} tCO2e)
                        </text>
                        <text
                          x={plot.isoCube.xEnd[0] + 6}
                          y={plot.isoCube.xEnd[1] + 14}
                          textAnchor="end"
                          fill="var(--color-muted)"
                          fontSize="8.5"
                          fontFamily="var(--font-outlier)"
                        >
                          COST {formatCompactEur(plot.costDomain.max)} →
                        </text>
                        <text
                          x={plot.isoCube.yEnd[0] - 6}
                          y={plot.isoCube.yEnd[1] + 14}
                          textAnchor="start"
                          fill="var(--color-muted)"
                          fontSize="8.5"
                          fontFamily="var(--font-outlier)"
                        >
                          ← {plot.delayMetric === "weighted_transit" ? "TRANSIT" : "DELAY"}{" "}
                          {plot.delayDomain.max.toFixed(1)}h
                        </text>
                        <text
                          x={plot.isoCube.origin[0]}
                          y={plot.isoCube.origin[1] + 12}
                          textAnchor="middle"
                          fill="var(--color-muted-2)"
                          fontSize="7.8"
                          fontFamily="var(--font-outlier)"
                        >
                          MIN ALL
                        </text>
                      </g>
                    )}

                    {/* Ghost frontier from parent branch (e.g. v1 before Unlock/Fork shift) */}
                    {plot.ghostNodes.length > 0 ? (
                      <g aria-label="Previous branch ghost frontier">
                        {plot.ghostNodes.length > 1 ? (
                          <polyline
                            points={plot.ghostPolyline}
                            fill="none"
                            stroke="var(--color-muted-2)"
                            strokeWidth="1.2"
                            strokeDasharray="4 3"
                            opacity="0.7"
                          />
                        ) : null}
                        {plot.ghostNodes.map((node) => (
                          <circle
                            key={`ghost-${node.planId}`}
                            cx={node.x}
                            cy={node.y}
                            r={node.radius}
                            fill="var(--color-paper-3)"
                            stroke="var(--color-muted-2)"
                            strokeWidth="1.1"
                            opacity="0.75"
                          />
                        ))}
                      </g>
                    ) : null}

                    {/* Shift delta vector connecting Ghost -> Forked frontier */}
                    {plot.shiftDelta &&
                    Math.hypot(
                      plot.shiftDelta.toX - plot.shiftDelta.fromX,
                      plot.shiftDelta.toY - plot.shiftDelta.fromY,
                    ) > 6 ? (
                      <g>
                        <line
                          x1={plot.shiftDelta.fromX}
                          y1={plot.shiftDelta.fromY}
                          x2={plot.shiftDelta.toX}
                          y2={plot.shiftDelta.toY}
                          stroke={
                            plot.shiftDelta.deltaCostEur <= 0
                              ? "var(--color-success)"
                              : "var(--color-warn)"
                          }
                          strokeWidth="1.4"
                          strokeDasharray="3 2"
                        />
                        <text
                          x={(plot.shiftDelta.fromX + plot.shiftDelta.toX) / 2}
                          y={
                            Math.min(plot.shiftDelta.fromY, plot.shiftDelta.toY) -
                            6
                          }
                          textAnchor="middle"
                          fill={
                            plot.shiftDelta.deltaCostEur <= 0
                              ? "var(--color-success)"
                              : "var(--color-warn)"
                          }
                          fontSize="8.5"
                          fontWeight="500"
                          fontFamily="var(--font-outlier)"
                        >
                          {formatSignedEur(plot.shiftDelta.deltaCostEur)}
                        </text>
                      </g>
                    ) : null}

                    {/* Hovering an Unlock Move previews projected curve shift in emerald */}
                    {plot.unlockPreview ? (
                      <g aria-label="Projected unlock frontier shift">
                        {plot.unlockPreview.points.length > 1 ? (
                          <polyline
                            points={plot.unlockPreview.polyline}
                            fill="none"
                            stroke="var(--color-success)"
                            strokeWidth="1.4"
                            strokeDasharray="4 2"
                            opacity="0.85"
                          />
                        ) : null}
                        {plot.unlockPreview.points.map((pt, idx) => (
                          <circle
                            key={`unlock-preview-${idx}`}
                            cx={pt.x}
                            cy={pt.y}
                            r="3.5"
                            fill="var(--color-success-soft)"
                            stroke="var(--color-success)"
                            strokeWidth="1.2"
                          />
                        ))}
                        <line
                          x1={plot.unlockPreview.fromX}
                          y1={plot.unlockPreview.fromY}
                          x2={plot.unlockPreview.toX}
                          y2={plot.unlockPreview.toY}
                          stroke="var(--color-success)"
                          strokeWidth="1.3"
                          strokeDasharray="2 2"
                        />
                        <text
                          x={
                            (plot.unlockPreview.fromX + plot.unlockPreview.toX) /
                            2
                          }
                          y={
                            Math.min(
                              plot.unlockPreview.fromY,
                              plot.unlockPreview.toY,
                            ) - 8
                          }
                          textAnchor="middle"
                          fill="var(--color-success)"
                          fontSize="8.5"
                          fontWeight="500"
                          fontFamily="var(--font-outlier)"
                        >
                          {plot.unlockPreview.label}
                        </text>
                      </g>
                    ) : null}

                    {/* Async Monte Carlo P50 / P90 Risk Envelope Overlay (2D+Z & 3D ISO) */}
                    {plot.riskBand ? (
                      <g
                        data-testid="pareto-risk-band-svg"
                        aria-label={`Monte Carlo P50 to P90 risk band: P50 ${formatCompactEur(plot.riskBand.costP50)}, P90 ${formatCompactEur(plot.riskBand.costP90)}, VaR 95% ${formatCompactEur(plot.riskBand.var95Eur)}`}
                        pointerEvents="none"
                      >
                        {plot.projection === "2d_z" ? (
                          <>
                            {/* Shaded P50-P90 uncertainty envelope */}
                            <rect
                              x={plot.riskBand.bandRect.x}
                              y={plot.riskBand.bandRect.y}
                              width={plot.riskBand.bandRect.width}
                              height={plot.riskBand.bandRect.height}
                              fill="var(--color-warn-soft)"
                              fillOpacity="0.48"
                              stroke="var(--color-warn)"
                              strokeWidth="1.1"
                              strokeDasharray="3 2"
                            />
                            {/* VaR 95% tail-risk threshold line */}
                            <line
                              x1={plot.riskBand.var95X}
                              y1={PLOT_2D_BOUNDS.top}
                              x2={plot.riskBand.var95X}
                              y2={PLOT_2D_BOUNDS.bottom}
                              stroke="var(--color-error)"
                              strokeWidth="1"
                              strokeDasharray="2 3"
                              opacity="0.75"
                            />
                            <text
                              x={Math.min(PLOT_2D_BOUNDS.right - 2, plot.riskBand.var95X - 4)}
                              y={PLOT_2D_BOUNDS.top - 5}
                              textAnchor="end"
                              fill="var(--color-error)"
                              fontSize="8"
                              fontFamily="var(--font-outlier)"
                            >
                              VaR95 {formatCompactEur(plot.riskBand.var95Eur)}
                            </text>
                            {/* P50 median diamond */}
                            <polygon
                              points={`${plot.riskBand.p50Point.x},${plot.riskBand.p50Point.y - 4} ${plot.riskBand.p50Point.x + 4},${plot.riskBand.p50Point.y} ${plot.riskBand.p50Point.x},${plot.riskBand.p50Point.y + 4} ${plot.riskBand.p50Point.x - 4},${plot.riskBand.p50Point.y}`}
                              fill="var(--color-accent-2)"
                              stroke="var(--color-paper)"
                              strokeWidth="0.9"
                            />
                            <text
                              x={plot.riskBand.bandRect.x + 5}
                              y={plot.riskBand.bandRect.y + 11}
                              fill="var(--color-warn)"
                              fontSize="8"
                              fontFamily="var(--font-outlier)"
                            >
                              P50–P90 ({plot.riskBand.nScenarios}mc)
                            </text>
                          </>
                        ) : (
                          <>
                            {/* 3D Isometric P50->P90 risk prism (floor shadow + P50/P90 faces + vertical struts) */}
                            <polygon
                              points={plot.riskBand.isoFloorPolygon}
                              fill="var(--color-warn-soft)"
                              fillOpacity="0.28"
                              stroke="var(--color-warn)"
                              strokeWidth="0.8"
                              strokeDasharray="2 2"
                            />
                            <polygon
                              points={plot.riskBand.isoP50FacePolygon}
                              fill="var(--color-accent-2-soft)"
                              fillOpacity="0.34"
                              stroke="var(--color-accent-2)"
                              strokeWidth="1"
                            />
                            <polygon
                              points={plot.riskBand.isoP90FacePolygon}
                              fill="var(--color-warn-soft)"
                              fillOpacity="0.38"
                              stroke="var(--color-warn)"
                              strokeWidth="1.2"
                              strokeDasharray="3 2"
                            />
                            {plot.riskBand.isoPillars.map((strut, idx) => (
                              <line
                                key={`risk-strut-${idx}`}
                                x1={strut.x1}
                                y1={strut.y1}
                                x2={strut.x2}
                                y2={strut.y2}
                                stroke="var(--color-warn)"
                                strokeWidth="0.9"
                                strokeDasharray="2 2"
                                opacity="0.85"
                              />
                            ))}
                            <text
                              x={12}
                              y={18}
                              fill="var(--color-warn)"
                              fontSize="8"
                              fontFamily="var(--font-outlier)"
                            >
                              P50–P90 PRISM · {formatCompactEur(plot.riskBand.costP90)}
                            </text>
                          </>
                        )}
                      </g>
                    ) : null}

                    {/* Active Frontier Curve */}
                    {plot.activeNodes.length > 1 ? (
                      <polyline
                        points={plot.activePolyline}
                        fill="none"
                        stroke={
                          activeBranchId !== "v1"
                            ? "var(--color-accent-2)"
                            : "var(--color-ink-2)"
                        }
                        strokeWidth="1.6"
                      />
                    ) : null}

                    {/* Crosshair guide lines for inspected node (2D+Z mode) */}
                    {inspectedNode && plot.projection === "2d_z" ? (
                      <g pointerEvents="none">
                        <line
                          x1={inspectedNode.x}
                          y1={inspectedNode.y}
                          x2={inspectedNode.x}
                          y2={PLOT_2D_BOUNDS.bottom}
                          stroke="var(--color-accent-2)"
                          strokeWidth="0.9"
                          strokeDasharray="2 2"
                          opacity="0.8"
                        />
                        <line
                          x1={PLOT_2D_BOUNDS.left}
                          y1={inspectedNode.y}
                          x2={inspectedNode.x}
                          y2={inspectedNode.y}
                          stroke="var(--color-accent-2)"
                          strokeWidth="0.9"
                          strokeDasharray="2 2"
                          opacity="0.8"
                        />
                      </g>
                    ) : null}

                    {/* Interactive Pareto Frontier Points (inspected node painted last on top) */}
                    {orderedSvgNodes.map(({ node, index: idx }) => {
                      const isSelected = node.planId === selectedPlanId;
                      const isHovered = node.planId === hoveredPlanId;
                      const isInspected = inspectedNode?.planId === node.planId;
                      const hasCliff = node.vipCliffsTriggered.length > 0;
                      const labelOnLeft = node.x > PARETO_SVG_WIDTH - 96;
                      const labelX = labelOnLeft
                        ? node.x - node.radius - 7
                        : node.x + node.radius + 7;

                      return (
                        <g
                          key={node.planId}
                          role="button"
                          tabIndex={0}
                          aria-pressed={isSelected}
                          aria-label={`${node.anchorLabel}: ${EUR_FULL.format(node.effectiveCostEur)}, ${node.delayMetricValue.toFixed(1)} hours, ${node.scope3Tco2e.toFixed(1)} tonnes CO2e`}
                          onMouseEnter={() => onHoverPlan(node.planId)}
                          onFocus={() => onHoverPlan(node.planId)}
                          onBlur={() => onHoverPlan(null)}
                          onClick={() => onSelectPlan(node.planId)}
                          onKeyDown={(e) => handleNodeKeyDown(e, idx, node.planId)}
                          style={{ cursor: "pointer", outline: "none" }}
                        >
                          {/* 3D ISO vertical elevation stem down to (Cost, Delay) floor */}
                          {plot.projection === "iso_3d" ? (
                            <g pointerEvents="none">
                              <line
                                x1={node.floorX}
                                y1={node.floorY}
                                x2={node.x}
                                y2={node.y}
                                stroke={
                                  isInspected
                                    ? "var(--color-accent-2)"
                                    : "var(--color-rule-2)"
                                }
                                strokeWidth={isInspected ? 1.2 : 0.9}
                                strokeDasharray="2 2"
                              />
                              <circle
                                cx={node.floorX}
                                cy={node.floorY}
                                r="2"
                                fill="var(--color-muted-2)"
                              />
                            </g>
                          ) : null}

                          {/* Invisible generous pointer target */}
                          <circle
                            cx={node.x}
                            cy={node.y}
                            r="15"
                            fill="transparent"
                          />

                          {/* VIP stoppage cliff warning diamond */}
                          {hasCliff ? (
                            <polygon
                              points={`${node.x},${node.y - node.radius - 5} ${node.x + node.radius + 5},${node.y} ${node.x},${node.y + node.radius + 5} ${node.x - node.radius - 5},${node.y}`}
                              fill="none"
                              stroke="var(--color-error)"
                              strokeWidth="1.2"
                            />
                          ) : null}

                          {/* Selected / hovered precision halo */}
                          {isSelected || isHovered ? (
                            <circle
                              cx={node.x}
                              cy={node.y}
                              r={node.radius + 4}
                              fill="none"
                              stroke={
                                isSelected
                                  ? "var(--color-accent)"
                                  : "var(--color-accent-2)"
                              }
                              strokeWidth={isSelected ? 1.5 : 1.1}
                            />
                          ) : null}

                          {/* Primary 3-axis encoded marker (size + chroma = Scope 3 tCO2e) */}
                          <circle
                            cx={node.x}
                            cy={node.y}
                            r={node.radius}
                            fill={
                              isSelected
                                ? node.carbonColorVar
                                : "var(--color-paper)"
                            }
                            stroke={node.carbonColorVar}
                            strokeWidth="2"
                          />

                          {/* Compact inline label for inspected point */}
                          {isInspected ? (
                            <text
                              x={labelX}
                              y={Math.max(16, node.y - 9)}
                              textAnchor={labelOnLeft ? "end" : "start"}
                              fill="var(--color-ink)"
                              fontSize="9"
                              fontWeight="500"
                              fontFamily="var(--font-outlier)"
                            >
                              {node.anchorLabel}
                            </text>
                          ) : null}
                        </g>
                      );
                    })}
                  </svg>

                  {/* Z-Axis Scope 3 Carbon Legend Bar */}
                  <div className="flex items-center justify-between gap-sm px-sm py-2xs border-t border-rule bg-paper text-[10px]">
                    <div className="flex items-center gap-xs">
                      <span className="text-muted-2">Z · Scope 3</span>
                      <span className="inline-flex items-center gap-3xs ct-measure text-success">
                        <span className="w-1.5 h-1.5 inline-block bg-success" />
                        {plot.carbonDomain.min.toFixed(0)}t
                      </span>
                      <span className="inline-flex items-center gap-3xs ct-measure text-accent-2">
                        <span className="w-2 h-2 inline-block bg-accent-2" />
                        mid
                      </span>
                      <span className="inline-flex items-center gap-3xs ct-measure text-warn">
                        <span className="w-2.5 h-2.5 inline-block bg-warn" />
                        {plot.carbonDomain.max.toFixed(0)}t
                      </span>
                    </div>
                    {plot.ghostNodes.length > 0 && ghostBranch ? (
                      <span className="ct-measure text-muted-2">
                        ┄ {ghostBranch.branchId} ghost
                      </span>
                    ) : (
                      <span className="ct-measure text-muted-2">
                        hover: preview · click: lock
                      </span>
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* 4. Hairline Pareto Plan Ledger (Synced 1:1 with SVG + 2.5D Map, Zero Cards) */}
            {plot.activeNodes.length > 0 ? (
              <div className="border-b border-rule">
                <div className="grid grid-cols-[minmax(0,1fr)_84px_56px_58px] gap-xs px-md py-[5px] bg-paper-2 border-b border-rule text-[10px] ct-measure text-muted-2 uppercase">
                  <span>Plan anchor</span>
                  <span className="text-right">Cost</span>
                  <span className="text-right">
                    {plot.delayMetric === "weighted_transit" ? "Transit" : "Delay"}
                  </span>
                  <span className="text-right">CO2e</span>
                </div>
                <div
                  className="divide-y divide-rule"
                  onMouseLeave={() => onHoverPlan(null)}
                >
                  {plot.activeNodes.map((node) => {
                    const isSelected = node.planId === selectedPlanId;
                    const isHovered = node.planId === hoveredPlanId;
                    return (
                      <button
                        key={node.planId}
                        type="button"
                        aria-pressed={isSelected}
                        onMouseEnter={() => onHoverPlan(node.planId)}
                        onFocus={() => onHoverPlan(node.planId)}
                        onBlur={() => onHoverPlan(null)}
                        onClick={() => onSelectPlan(node.planId)}
                        className={`w-full grid grid-cols-[minmax(0,1fr)_84px_56px_58px] items-center gap-xs px-md py-xs text-left transition-colors duration-micro ease-ct-out cursor-pointer ${
                          isSelected
                            ? "bg-paper-2 border-l-2 border-l-accent-2"
                            : isHovered
                              ? "bg-paper-2 border-l-2 border-l-muted"
                              : "bg-paper hover:bg-paper-2 border-l-2 border-l-transparent"
                        }`}
                      >
                        <span className="flex items-center gap-2xs min-w-0">
                          <span
                            className="w-1.5 h-1.5 shrink-0"
                            style={{ backgroundColor: node.carbonColorVar }}
                            aria-hidden="true"
                          />
                          <span className="text-xs font-medium text-ink truncate">
                            {node.anchorLabel}
                          </span>
                          {node.vipCliffsTriggered.length > 0 ? (
                            <span className="ct-measure text-[10px] text-error shrink-0">
                              CLIFF
                            </span>
                          ) : null}
                        </span>
                        <span className="ct-measure text-xs text-ink text-right">
                          {formatCompactEur(node.effectiveCostEur)}
                        </span>
                        <span className="ct-measure text-xs text-ink-2 text-right">
                          {node.delayMetricValue.toFixed(1)}h
                        </span>
                        <span
                          className="ct-measure text-xs text-right"
                          style={{ color: node.carbonColorVar }}
                        >
                          {node.scope3Tco2e.toFixed(1)}t
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : null}

            {/* 5. Top Binding Dual Shadow Prices (Explains Why Waiver Arbitrage Fired) */}
            {topBottlenecks.length > 0 && !isInfeasible ? (
              <div className="px-md py-xs border-b border-rule bg-paper-3 flex flex-col gap-3xs">
                <div className="flex items-center justify-between text-[10px] ct-measure text-muted-2 uppercase">
                  <span>Binding MILP Shadow Prices</span>
                  <span>
                    {sensitivity?.analysis_time_ms !== null &&
                    sensitivity?.analysis_time_ms !== undefined
                      ? `${sensitivity.analysis_time_ms.toFixed(0)} ms GLOP`
                      : "GLOP duals"}
                  </span>
                </div>
                {topBottlenecks.map((b) => (
                  <div
                    key={b.constraint_id}
                    className="flex items-center justify-between gap-sm text-[11px]"
                  >
                    <span className="text-muted truncate">
                      {b.node_id ?? b.edge_id ?? b.category}
                      {b.sku_id ? ` · ${b.sku_id}` : ""}
                      {b.bucket_label ? ` (${b.bucket_label})` : ""}
                    </span>
                    <span className="ct-measure text-warn shrink-0">
                      €{b.shadow_price_eur_per_unit.toFixed(2)}/{b.unit}
                    </span>
                  </div>
                ))}
              </div>
            ) : null}

            {/* 6. Ranked One-Click Solver-Proven Unlock Moves Banners */}
            <section
              aria-label="Solver-proven contractual unlock moves"
              className="flex flex-col"
            >
              <div className="flex items-center justify-between gap-sm px-md py-xs bg-paper-2 border-b border-rule">
                <span className="text-xs font-medium text-ink">
                  Contractual Unlock Moves
                </span>
                <span className="ct-measure text-[11px] text-success">
                  {rankedUnlocks.length > 0
                    ? `${rankedUnlocks.length} ROI-proven`
                    : "None active"}
                </span>
              </div>

              {rankedUnlocks.length === 0 ? (
                <p className="px-md py-sm text-xs text-muted">
                  No contractual waivers or Force Majeure escape hatches needed on{" "}
                  {activeBranchId}.
                </p>
              ) : (
                <div className="divide-y divide-rule">
                  {rankedUnlocks.map((entry) => {
                    const { move } = entry;
                    const isApplied = appliedUnlockIds.has(move.waiver_id);
                    const isPending = pendingUnlockId === move.waiver_id;
                    return (
                      <article
                        key={move.waiver_id}
                        onMouseEnter={() => setHoveredUnlockId(move.waiver_id)}
                        onMouseLeave={() =>
                          setHoveredUnlockId((curr) =>
                            curr === move.waiver_id ? null : curr,
                          )
                        }
                        className={`px-md py-sm border-l-[3px] transition-colors duration-micro ease-ct-out ${
                          entry.isRescue
                            ? "border-l-warn bg-warn-soft"
                            : isApplied
                              ? "border-l-accent-2 bg-accent-2-soft"
                              : "border-l-success bg-paper-2 hover:bg-success-soft"
                        }`}
                      >
                        {/* Meta rail */}
                        <div className="flex items-center justify-between gap-xs">
                          <div className="flex items-center gap-xs min-w-0">
                            <span className="ct-measure text-[10px] text-muted-2">
                              #{String(entry.rank).padStart(2, "0")}
                            </span>
                            <span
                              className={`ct-measure text-[10px] font-medium uppercase ${
                                entry.isRescue
                                  ? "text-warn"
                                  : isApplied
                                    ? "text-accent-2"
                                    : "text-success"
                              }`}
                            >
                              {entry.mechanismLabel}
                            </span>
                            <span className="ct-measure text-[10px] text-muted">
                              Cl. {move.clause_id}
                            </span>
                          </div>

                          <span
                            className={`ct-measure text-[10px] ${
                              isApplied ? "text-accent-2" : "text-success"
                            }`}
                          >
                            {isApplied ? "APPLIED" : entry.roiLabel}
                          </span>
                        </div>

                        {/* Title + Scale-Jump ROI + 1-Click Fork Trigger */}
                        <div className="mt-2xs flex items-end justify-between gap-sm">
                          <div className="min-w-0">
                            <p className="text-xs font-medium text-ink leading-snug">
                              {move.title}
                            </p>
                            <div className="flex flex-wrap items-baseline gap-x-sm gap-y-3xs mt-3xs">
                              <span
                                className={`ct-measure text-lg font-medium ${
                                  entry.isRescue ? "text-warn" : "text-success"
                                }`}
                              >
                                {move.net_roi_eur > 0
                                  ? formatSignedEur(-move.net_roi_eur)
                                  : entry.isRescue
                                    ? "Restores feasibility"
                                    : EUR_FULL.format(0)}
                              </span>
                              <span className="ct-measure text-[11px] text-muted">
                                Fee {EUR_FULL.format(move.fee_eur)}
                              </span>
                              {move.counterfactual_cost_eur !== null &&
                              move.counterfactual_cost_eur !== undefined &&
                              move.baseline_cost_eur !== null &&
                              move.baseline_cost_eur !== undefined ? (
                                <span className="ct-measure text-[11px] text-ink-2">
                                  {formatCompactEur(move.baseline_cost_eur)} →{" "}
                                  {formatCompactEur(move.counterfactual_cost_eur)}
                                </span>
                              ) : null}
                            </div>
                          </div>

                          <CtButton
                            variant={isApplied ? "default" : "primary"}
                            loading={isPending}
                            disabled={!canFork || (isStreamBusy && !isPending) || isApplied}
                            onClick={() => onApplyUnlockMove(move)}
                            aria-label={`Apply unlock move ${move.title}`}
                            className="shrink-0"
                          >
                            {isApplied
                              ? "Applied"
                              : isPending
                                ? "Forking"
                                : "Apply fork"}
                          </CtButton>
                        </div>

                        {/* Telemetry SHA-256 & PDF citation proof strip */}
                        <div className="mt-xs pt-2xs border-t border-rule flex flex-wrap items-center justify-between gap-xs text-[10px] ct-measure text-muted">
                          <span className="truncate">
                            {move.citation
                              ? `${move.citation.pdf_id} p.${move.citation.page_number}`
                              : `Clause ${move.clause_id}`}
                            {move.notice_deadline_hours !== null
                              ? ` · ${move.notice_deadline_hours}h window`
                              : ""}
                          </span>
                          {move.telemetry_sha256 ? (
                            <span className="text-accent-2 shrink-0">
                              SHA {move.telemetry_sha256.slice(0, 10)}…
                            </span>
                          ) : move.solve_time_ms !== null &&
                            move.solve_time_ms !== undefined ? (
                            <span className="shrink-0">
                              MILP {move.solve_time_ms.toFixed(0)} ms
                            </span>
                          ) : null}
                        </div>
                      </article>
                    );
                  })}
                </div>
              )}
            </section>
          </div>
        </CtStateFrame>
      </div>

      {/* 7. Integrated Time-Travel NL Command Bar with Quick Chips */}
      {showTimeTravelBar ? (
        <TimeTravelCommandBar
          scenarioId={scenario.id}
          unlockMoves={unlockMoves}
          nlInput={nlInput}
          nlError={nlError}
          onNlInputChange={onNlInputChange}
          onSubmitCommand={onSubmitTimeTravel}
          canFork={canFork}
          isBusy={isStreamBusy}
          activeBranchId={activeBranchId}
          lastForkMeta={lastForkMeta}
        />
      ) : null}
    </div>
  );
}
