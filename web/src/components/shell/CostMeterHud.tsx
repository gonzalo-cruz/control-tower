"use client";

import {
  formatBudgetEur,
  resolveCostBudgetTone,
  resolveDisplayedRunCost,
  type CostMeterState,
} from "@/lib/v2-surfaces";
import { CtButton } from "@/components/ui/Primitives";

export interface CostMeterTriggerProps {
  costMeter: CostMeterState;
  expanded: boolean;
  onToggle: () => void;
}

/**
 * Compact 44px Command Rail Cost Meter HUD trigger (D24).
 * Always surfaces Demo Replay €0.00 vs Live budget spend and kill switch state.
 */
export function CostMeterTrigger({
  costMeter,
  expanded,
  onToggle,
}: CostMeterTriggerProps) {
  const tone = resolveCostBudgetTone(costMeter);
  const displayedRun = resolveDisplayedRunCost(costMeter);

  const toneClasses =
    tone === "killed"
      ? "border-error bg-error-soft text-error"
      : tone === "breach"
        ? "border-error bg-error-soft text-error"
        : tone === "warn"
          ? "border-warn bg-warn-soft text-warn"
          : expanded
            ? "border-rule-2 bg-paper-2 text-ink"
            : "border-rule bg-paper-3 text-ink-2 hover:border-rule-2 hover:text-ink";

  const statusLabel = costMeter.llmDisabled
    ? "LLM OFF"
    : costMeter.mode === "replay"
      ? "DEMO"
      : "LIVE";

  return (
    <button
      type="button"
      data-testid="cost-meter-trigger"
      aria-expanded={expanded}
      aria-label={`LLM Cost Meter: ${statusLabel} ${formatBudgetEur(displayedRun)}`}
      onClick={onToggle}
      className={`px-xs py-[5px] border text-xs ct-measure flex items-center gap-xs transition-colors duration-micro ease-ct-out cursor-pointer whitespace-nowrap ${toneClasses}`}
    >
      <span
        aria-hidden="true"
        className={`w-[5px] h-[5px] shrink-0 ${
          tone === "killed" || tone === "breach"
            ? "bg-error"
            : tone === "warn"
              ? "bg-warn"
              : "bg-success"
        }`}
      />
      <span className="text-[10px] tracking-[0.06em] uppercase opacity-85">
        {statusLabel}
      </span>
      <span
        data-testid="cost-meter-amount"
        className={`font-medium ${
          tone === "safe" && costMeter.mode === "replay" ? "text-success" : ""
        }`}
      >
        {formatBudgetEur(displayedRun)}
      </span>
      {costMeter.mode === "live" && !costMeter.llmDisabled ? (
        <span className="text-[10px] text-muted hidden xl:inline">
          /{formatBudgetEur(costMeter.maxCostPerRunEur)}
        </span>
      ) : null}
    </button>
  );
}

export interface CostMeterDrawerProps {
  costMeter: CostMeterState;
  onToggleKillSwitch: () => void;
  onClose: () => void;
}

/**
 * Expandable Technical-Brutalist Cost Meter & LLM Budget Guard drawer (D24).
 * Shows Demo Replay (€0.00) vs Live budget caps, cache hit savings, and the
 * `LLM_DISABLED=true` kill switch.
 */
export function CostMeterDrawer({
  costMeter,
  onToggleKillSwitch,
  onClose,
}: CostMeterDrawerProps) {
  const tone = resolveCostBudgetTone(costMeter);
  const displayedRun = resolveDisplayedRunCost(costMeter);
  const runPct =
    costMeter.maxCostPerRunEur > 0
      ? Math.min(100, (displayedRun / costMeter.maxCostPerRunEur) * 100)
      : 0;
  const dailyPct =
    costMeter.dailyBudgetEur > 0
      ? Math.min(100, (costMeter.dailySpendEur / costMeter.dailyBudgetEur) * 100)
      : 0;

  return (
    <div
      id="cost-meter-drawer"
      role="region"
      aria-label="LLM Cost Meter and Budget Guard"
      className="border-t border-rule bg-paper-2 px-md py-sm flex flex-wrap items-center justify-between gap-md"
    >
      <div className="flex flex-wrap items-center gap-lg min-w-0">
        {/* Scale-jump cost readout */}
        <div className="pr-md border-r border-rule">
          <p className="ct-measure text-[10px] uppercase tracking-[0.08em] text-muted">
            {costMeter.llmDisabled
              ? "Kill Switch Active · LLM_DISABLED=true"
              : costMeter.mode === "replay"
                ? "Demo Replay Spend"
                : "Live Incident Budget"}
          </p>
          <div className="flex items-baseline gap-xs mt-3xs">
            <span
              data-testid="cost-meter-drawer-hero"
              className={`ct-measure text-2xl font-medium leading-none ${
                tone === "killed" || tone === "breach"
                  ? "text-error"
                  : tone === "warn"
                    ? "text-warn"
                    : "text-success"
              }`}
            >
              {formatBudgetEur(displayedRun)}
            </span>
            <span className="ct-measure text-xs text-muted">
              / {formatBudgetEur(costMeter.maxCostPerRunEur)} run cap
            </span>
          </div>
        </div>

        {/* Hairline budget meters */}
        <div className="grid grid-cols-3 gap-md min-w-[320px]">
          <div className="flex flex-col gap-3xs">
            <div className="flex items-center justify-between text-[11px] ct-measure">
              <span className="text-muted">Run cap</span>
              <span className="text-ink-2">
                {formatBudgetEur(displayedRun)} /{" "}
                {formatBudgetEur(costMeter.maxCostPerRunEur)}
              </span>
            </div>
            <div className="h-[4px] bg-paper-3 border border-rule">
              <div
                className={`h-full transition-[width] duration-micro ease-ct-out ${
                  tone === "breach" || tone === "killed"
                    ? "bg-error"
                    : tone === "warn"
                      ? "bg-warn"
                      : "bg-success"
                }`}
                style={{ width: `${runPct}%` }}
              />
            </div>
            <span className="ct-measure text-[10px] text-muted-2">
              {costMeter.callsThisRun}/{costMeter.maxCallsPerRun} calls
            </span>
          </div>

          <div className="flex flex-col gap-3xs">
            <div className="flex items-center justify-between text-[11px] ct-measure">
              <span className="text-muted">Daily cap</span>
              <span className="text-ink-2">
                {formatBudgetEur(costMeter.dailySpendEur)} /{" "}
                {formatBudgetEur(costMeter.dailyBudgetEur)}
              </span>
            </div>
            <div className="h-[4px] bg-paper-3 border border-rule">
              <div
                className={`h-full transition-[width] duration-micro ease-ct-out ${
                  dailyPct >= 100
                    ? "bg-error"
                    : dailyPct >= 70
                      ? "bg-warn"
                      : "bg-accent-2"
                }`}
                style={{ width: `${dailyPct}%` }}
              />
            </div>
            <span className="ct-measure text-[10px] text-muted-2">
              UTC daily ledger
            </span>
          </div>

          <div className="flex flex-col gap-3xs">
            <span className="text-[11px] ct-measure text-muted">
              Zero-cost guard
            </span>
            <span className="ct-measure text-xs text-accent-2">
              {costMeter.cacheHits} cache · {costMeter.deterministicFallbacks}{" "}
              fallback
            </span>
            <span className="ct-measure text-[10px] text-muted-2">
              OR-Tools / Watchdog = €0.00
            </span>
          </div>
        </div>
      </div>

      {/* Kill switch & close controls */}
      <div className="flex items-center gap-xs shrink-0">
        <CtButton
          data-testid="cost-meter-kill-switch"
          variant={costMeter.llmDisabled ? "primary" : "danger"}
          aria-pressed={costMeter.llmDisabled}
          onClick={onToggleKillSwitch}
        >
          {costMeter.llmDisabled
            ? "Kill switch ON · Resume LLM"
            : "Kill switch (LLM_DISABLED)"}
        </CtButton>
        <CtButton variant="ghost" onClick={onClose}>
          Close
        </CtButton>
      </div>
    </div>
  );
}
