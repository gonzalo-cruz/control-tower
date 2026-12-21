"use client";

import type { WhyThisPlanReport } from "@/types/control-tower";
import { formatCompactEur, formatSignedEur } from "@/lib/pareto-chart";
import { CtButton } from "@/components/ui/Primitives";

export interface WhyThisPlanDrawerProps {
  open: boolean;
  loading: boolean;
  error: string | null;
  report: WhyThisPlanReport | null;
  source: "live" | "fallback";
  onClose: () => void;
  onRefresh: () => void;
  onRelaxConstraint?: (constraintId: string) => void;
}

const REASON_LABEL: Record<string, string> = {
  higher_cost: "HIGHER COST",
  higher_delay: "HIGHER DELAY",
  higher_carbon: "HIGHER CO2E",
  pareto_tradeoff: "PARETO TRADEOFF",
  dominates_selected: "DOMINATES",
  dominated_by_selected: "DOMINATED",
};

/**
 * Technical-Brutalist right-hand Explainability Drawer ("Why this plan?", D25).
 *
 * Surfaces:
 * 1. Selected plan verdict & deterministic €0.00 audit provenance
 * 2. Discarded Pareto alternatives with exact Cost / Delay / Scope 3 deltas
 * 3. Marginal counterfactual cost of each active/binding constraint + 1-click Relax
 */
export function WhyThisPlanDrawer({
  open,
  loading,
  error,
  report,
  source,
  onClose,
  onRefresh,
  onRelaxConstraint,
}: WhyThisPlanDrawerProps) {
  if (!open) {
    return null;
  }

  return (
    <div
      id="why-this-plan-drawer"
      role="dialog"
      aria-modal="false"
      aria-label="Why this plan explainability drawer"
      data-testid="why-this-plan-drawer"
      className="ct-ticks absolute inset-0 z-[50] bg-paper border-l border-rule-2 flex flex-col min-h-0"
    >
      {/* Header */}
      <header className="px-md py-sm border-b border-rule bg-paper-2 flex items-center justify-between gap-sm shrink-0">
        <div className="min-w-0">
          <div className="flex items-center gap-xs">
            <h2 className="text-sm font-medium text-ink">Why this plan?</h2>
            <span className="ct-measure text-[10px] px-[5px] py-[1px] border border-success bg-success-soft text-success">
              {source === "live" ? "OR-TOOLS €0.00" : "DETERMINISTIC €0.00"}
            </span>
          </div>
          <p className="ct-measure text-[11px] text-muted mt-3xs truncate">
            {report
              ? `${report.incident_id} · branch ${report.branch_id ?? "v1"} · ${report.pareto_frontier_size} frontier plans`
              : "Counterfactual alternatives & marginal constraint costs"}
          </p>
        </div>

        <div className="flex items-center gap-xs shrink-0">
          <CtButton
            onClick={onRefresh}
            loading={loading}
            className="!min-h-[28px] !text-xs !px-xs"
          >
            Refresh
          </CtButton>
          <CtButton
            variant="ghost"
            onClick={onClose}
            className="!min-h-[28px] !text-xs !px-xs"
          >
            Close
          </CtButton>
        </div>
      </header>

      {/* Body */}
      <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-rule">
        {loading && !report ? (
          <div className="p-md flex flex-col gap-sm">
            <div className="ct-skeleton h-12 w-full" />
            <div className="ct-skeleton h-24 w-full" />
            <div className="ct-skeleton h-24 w-full" />
          </div>
        ) : null}

        {error && !report ? (
          <div role="alert" className="p-md flex flex-col gap-xs">
            <p className="text-xs font-medium text-error">
              Unable to compute plan explanation
            </p>
            <p className="ct-measure text-xs text-muted">{error}</p>
            <div>
              <CtButton onClick={onRefresh}>Retry</CtButton>
            </div>
          </div>
        ) : null}

        {report ? (
          <>
            {/* 1. Selected Plan Summary */}
            <section className="p-md bg-paper-3 flex flex-col gap-xs">
              <div className="flex items-center justify-between gap-xs">
                <span className="ct-measure text-[10px] uppercase tracking-[0.08em] text-muted">
                  Active Selection
                </span>
                <span
                  className={`ct-measure text-[10px] px-[5px] py-[1px] border ${
                    report.status === "INFEASIBLE"
                      ? "border-error bg-error-soft text-error"
                      : "border-accent-2 bg-accent-2-soft text-accent-2"
                  }`}
                >
                  {report.selected_anchor ?? report.status}
                </span>
              </div>
              <p className="text-xs text-ink leading-relaxed max-w-[65ch]">
                {report.explanation}
              </p>
              {report.selected_metrics ? (
                <div className="grid grid-cols-3 divide-x divide-rule border border-rule bg-paper mt-2xs">
                  <div className="px-xs py-2xs">
                    <span className="block ct-measure text-[9px] text-muted-2 uppercase">
                      Cost
                    </span>
                    <span className="ct-measure text-xs font-medium text-ink">
                      {formatCompactEur(report.selected_metrics.total_cost_eur)}
                    </span>
                  </div>
                  <div className="px-xs py-2xs">
                    <span className="block ct-measure text-[9px] text-muted-2 uppercase">
                      Delay
                    </span>
                    <span className="ct-measure text-xs font-medium text-ink">
                      {report.selected_metrics.total_delay_hours.toFixed(1)} h
                    </span>
                  </div>
                  <div className="px-xs py-2xs">
                    <span className="block ct-measure text-[9px] text-muted-2 uppercase">
                      Scope 3
                    </span>
                    <span className="ct-measure text-xs font-medium text-success">
                      {report.selected_metrics.scope3_tco2e.toFixed(1)} t
                    </span>
                  </div>
                </div>
              ) : null}
            </section>

            {/* 2. Discarded Pareto Alternatives */}
            <section
              aria-label="Discarded Pareto alternatives"
              className="flex flex-col"
            >
              <div className="px-md py-xs bg-paper-2 border-b border-rule flex items-center justify-between">
                <span className="text-xs font-medium text-ink">
                  Discarded Alternatives ({report.alternatives.length})
                </span>
                <span className="ct-measure text-[10px] text-muted">
                  Δ vs selected
                </span>
              </div>

              {report.alternatives.length === 0 ? (
                <p className="px-md py-sm text-xs text-muted">
                  No competing frontier plans were discarded on this branch.
                </p>
              ) : (
                <div className="divide-y divide-rule">
                  {report.alternatives.map((alt) => (
                    <article
                      key={alt.plan_id}
                      className="px-md py-xs flex flex-col gap-3xs bg-paper"
                    >
                      <div className="flex items-center justify-between gap-xs">
                        <span className="ct-measure text-xs font-medium text-ink">
                          {alt.anchor}
                        </span>
                        <span className="ct-measure text-[10px] px-[5px] py-[1px] border border-rule-2 bg-paper-3 text-muted">
                          {REASON_LABEL[alt.reason] ?? alt.reason}
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-md ct-measure text-[11px]">
                        <span
                          className={
                            alt.delta_cost_eur > 0
                              ? "text-error"
                              : alt.delta_cost_eur < 0
                                ? "text-success"
                                : "text-muted"
                          }
                        >
                          Cost {formatSignedEur(alt.delta_cost_eur)}
                        </span>
                        <span
                          className={
                            alt.delta_delay_hours > 0
                              ? "text-warn"
                              : alt.delta_delay_hours < 0
                                ? "text-accent-2"
                                : "text-muted"
                          }
                        >
                          Delay {alt.delta_delay_hours >= 0 ? "+" : ""}
                          {alt.delta_delay_hours.toFixed(1)}h
                        </span>
                        <span
                          className={
                            alt.delta_scope3_tco2e > 0
                              ? "text-warn"
                              : alt.delta_scope3_tco2e < 0
                                ? "text-success"
                                : "text-muted"
                          }
                        >
                          CO2e {alt.delta_scope3_tco2e >= 0 ? "+" : ""}
                          {alt.delta_scope3_tco2e.toFixed(1)}t
                        </span>
                      </div>
                      <p className="text-[11px] text-muted leading-snug">
                        {alt.summary}
                      </p>
                    </article>
                  ))}
                </div>
              )}
            </section>

            {/* 3. Marginal Cost of Active / Binding Constraints */}
            <section
              aria-label="Marginal cost of active constraints"
              className="flex flex-col"
            >
              <div className="px-md py-xs bg-paper-2 border-b border-rule flex items-center justify-between">
                <span className="text-xs font-medium text-ink">
                  Marginal Cost of Constraints ({report.marginal_constraints.length})
                </span>
                <span className="ct-measure text-[10px] text-warn">
                  Counterfactual Δ
                </span>
              </div>

              {report.marginal_constraints.length === 0 ? (
                <p className="px-md py-sm text-xs text-muted">
                  No binding or operator-imposed restrictions drove marginal cost on
                  this branch.
                </p>
              ) : (
                <div className="divide-y divide-rule">
                  {report.marginal_constraints.map((item) => (
                    <article
                      key={item.constraint_id}
                      className={`px-md py-xs border-l-2 flex flex-col gap-3xs ${
                        item.restores_feasibility
                          ? "border-l-error bg-error-soft/40"
                          : item.binding
                            ? "border-l-warn bg-paper"
                            : "border-l-rule-2 bg-paper"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-xs">
                        <span className="ct-measure text-xs font-medium text-ink truncate">
                          {item.constraint_id}
                        </span>
                        <div className="flex items-center gap-2xs shrink-0">
                          {item.restores_feasibility ? (
                            <span className="ct-measure text-[10px] text-error font-medium">
                              RESTORES IIS
                            </span>
                          ) : item.marginal_cost_eur !== null ? (
                            <span className="ct-measure text-xs font-medium text-warn">
                              {formatSignedEur(item.marginal_cost_eur)}
                            </span>
                          ) : (
                            <span className="ct-measure text-[10px] text-muted">
                              {item.binding ? "BINDING" : "SLACK"}
                            </span>
                          )}
                          {onRelaxConstraint ? (
                            <button
                              type="button"
                              onClick={() => onRelaxConstraint(item.constraint_id)}
                              className="ct-measure text-[10px] px-[5px] py-[1px] border border-rule-2 bg-paper-3 text-accent-2 hover:text-ink cursor-pointer"
                            >
                              Relax
                            </button>
                          ) : null}
                        </div>
                      </div>
                      <p className="text-[11px] text-ink-2 leading-snug">
                        {item.explanation}
                      </p>
                    </article>
                  ))}
                </div>
              )}
            </section>
          </>
        ) : null}
      </div>
    </div>
  );
}
