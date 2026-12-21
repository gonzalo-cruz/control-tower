"use client";

import { useMemo, useState } from "react";
import type {
  ChaosReportResponse,
  ChaosScenarioResultApi,
  DataRegionState,
} from "@/types/control-tower";
import { CtStateFrame } from "@/components/ui/Primitives";
import {
  formatJsonPretty,
  formatMs,
  formatUtcTimestamp,
} from "@/components/workbench/format";

export interface ChaosMatrixPanelProps {
  data: ChaosReportResponse | null;
  state: DataRegionState;
  errorMessage: string | null;
  onRetry: () => void;
}

export function ChaosMatrixPanel({
  data,
  state,
  errorMessage,
  onRetry,
}: ChaosMatrixPanelProps) {
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const activeScenario: ChaosScenarioResultApi | null = useMemo(() => {
    if (!data || data.scenarios.length === 0) return null;
    const explicit = data.scenarios.find((s) => s.scenario_id === selectedId);
    return explicit ?? data.scenarios[0] ?? null;
  }, [data, selectedId]);

  return (
    <section
      id="wb-chaos"
      aria-label="Six-scenario Chaos Harness resilience matrix"
      className="scroll-mt-[144px] bg-paper"
    >
      <div className="flex flex-wrap items-center justify-between gap-sm px-md py-sm border-b border-rule bg-paper-2">
        <div className="flex flex-wrap items-baseline gap-sm">
          <h2 className="text-sm font-medium text-ink">
            Chaos Harness matrix
          </h2>
          <span className="ct-measure text-xs text-muted">GET /chaos</span>
        </div>

        {data ? (
          <div className="flex flex-wrap items-center gap-md text-xs ct-measure">
            <span className="text-muted">
              seed {data.seed} · {formatMs(data.duration_ms)}
            </span>
            <span className="text-muted">
              {formatUtcTimestamp(data.generated_at)}
            </span>
            <span
              className={`px-xs py-3xs border ${
                data.all_passed
                  ? "border-success bg-success-soft text-success"
                  : "border-error bg-error-soft text-error"
              }`}
            >
              {data.passed}/{data.total}{" "}
              {data.all_passed ? "PASSED" : "FAILED"}
            </span>
          </div>
        ) : null}
      </div>

      <CtStateFrame
        state={state}
        emptyTitle="No Chaos Harness report persisted"
        emptyDescription="Run uv run chaos to execute all injected failure scenarios and persist data/outputs/chaos_report.json."
        errorMessage={errorMessage}
        onRetry={onRetry}
        loadingRows={3}
      >
        {data ? (
          <div className="flex flex-col">
            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 border-b border-rule">
              {data.scenarios.map((scenario) => {
                const isSelected =
                  activeScenario?.scenario_id === scenario.scenario_id;
                return (
                  <button
                    key={scenario.scenario_id}
                    type="button"
                    onClick={() => setSelectedId(scenario.scenario_id)}
                    aria-pressed={isSelected}
                    className={`text-left p-md border-b border-r border-rule flex flex-col gap-xs cursor-pointer transition-colors duration-micro ease-ct-out ${
                      isSelected
                        ? "bg-paper-2 ct-ticks"
                        : "bg-paper hover:bg-paper-2/60"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-sm">
                      <div className="flex items-center gap-xs">
                        <span className="ct-measure text-xs font-medium text-accent-2">
                          {scenario.scenario_id}
                        </span>
                        <span className="ct-measure text-xs text-muted-2">
                          {formatMs(scenario.duration_ms)}
                        </span>
                      </div>
                      <span
                        className={`ct-measure text-xs px-xs py-3xs border ${
                          scenario.passed
                            ? "border-success bg-success-soft text-success"
                            : "border-error bg-error-soft text-error"
                        }`}
                      >
                        {scenario.status}
                      </span>
                    </div>

                    <h3 className="text-sm font-medium text-ink leading-snug">
                      {scenario.title}
                    </h3>
                    <p className="text-xs text-muted leading-relaxed">
                      {scenario.fault_injected}
                    </p>
                    <p className="text-xs text-ink-2 mt-auto pt-xs border-t border-rule-2">
                      {scenario.summary}
                    </p>
                  </button>
                );
              })}
            </div>

            {activeScenario ? (
              <div className="p-md bg-paper-3 flex flex-col gap-sm">
                <div className="flex flex-wrap items-baseline justify-between gap-sm border-b border-rule pb-xs">
                  <div className="flex items-baseline gap-sm">
                    <span className="ct-measure text-sm font-medium text-accent-2">
                      {activeScenario.scenario_id}
                    </span>
                    <span className="text-sm font-medium text-ink">
                      {activeScenario.title}
                    </span>
                  </div>
                  <span className="ct-measure text-xs text-muted">
                    acceptance: {activeScenario.acceptance}
                  </span>
                </div>

                {activeScenario.error ? (
                  <pre className="p-xs border-l-2 border-error bg-error-soft overflow-x-auto ct-measure text-xs text-error">
                    {activeScenario.error}
                  </pre>
                ) : null}

                <pre className="p-sm border border-rule bg-paper overflow-x-auto max-h-[360px] overflow-y-auto ct-measure text-xs text-ink-2 leading-relaxed">
                  {formatJsonPretty(activeScenario.evidence)}
                </pre>
              </div>
            ) : null}
          </div>
        ) : null}
      </CtStateFrame>
    </section>
  );
}
