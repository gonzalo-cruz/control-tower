"use client";

import { useMemo, useState, type FormEvent } from "react";
import type {
  IisConflictSummary,
  ScenarioDescriptor,
  UnlockMoveSummary,
  WhatIfConstraintInput,
  WhatIfConstraintKind,
  WhatIfResponse,
} from "@/types/control-tower";
import {
  formatCompactEur,
  getQuickTimeTravelChips,
  type QuickTimeTravelChip,
} from "@/lib/pareto-chart";
import {
  WHAT_IF_TARGET_OPTIONS,
  constraintToOperatorId,
} from "@/lib/v2-surfaces";
import type { ForkReceiptMeta } from "@/components/inspector/ParetoPanel";
import { CtButton } from "@/components/ui/Primitives";

export interface WhatIfConstraintBarProps {
  scenarioId: ScenarioDescriptor["id"];
  unlockMoves: readonly UnlockMoveSummary[];
  nlInput: string;
  nlError: string | null;
  onNlInputChange: (value: string) => void;
  /** Structured active constraints managed in the What-If / IIS editor. */
  activeConstraints: readonly WhatIfConstraintInput[];
  onAddConstraint: (constraint: WhatIfConstraintInput) => void;
  onRemoveConstraint: (kind: WhatIfConstraintKind, targetId: string) => void;
  onClearConstraints: () => void;
  /** Run deterministic POST /incidents/{id}/what-if preview (0 EUR, no branch mutation). */
  onRunWhatIf: (nlText: string) => void;
  whatIfBusy: boolean;
  whatIfResult: WhatIfResponse | null;
  /** Active IIS conflict (from What-If or latest branch sensitivity). */
  iisConflict: IisConflictSummary | null;
  onRelaxIisConstraint: (constraintId: string) => void;
  /** Commit an immutable Time-Travel branch at evidence_join (0 SQL/RAG recalls). */
  onSubmitFork: (command: string) => void;
  canFork: boolean;
  isBusy: boolean;
  activeBranchId: string;
  lastForkMeta: ForkReceiptMeta | null;
  inputId?: string;
}

/**
 * Unified v2.0 What-If NL Multi-Restriction Bar + Active Constraints / IIS Editor
 * pinned beneath the right-hand Control Console Inspector (D22, D25).
 *
 * - Keeps single-row visual discipline when the editor is collapsed.
 * - Expands cleanly to add/remove `ban_node`, `ban_edge`, `ban_mode` rules and
 *   highlight + relax minimal IIS conflicts with 1 click.
 */
export function WhatIfConstraintBar({
  scenarioId,
  unlockMoves,
  nlInput,
  nlError,
  onNlInputChange,
  activeConstraints,
  onAddConstraint,
  onRemoveConstraint,
  onClearConstraints,
  onRunWhatIf,
  whatIfBusy,
  whatIfResult,
  iisConflict,
  onRelaxIisConstraint,
  onSubmitFork,
  canFork,
  isBusy,
  activeBranchId,
  lastForkMeta,
  inputId = "ct-what-if-input",
}: WhatIfConstraintBarProps) {
  const [editorOpen, setEditorOpen] = useState(false);
  const [draftKind, setDraftKind] = useState<WhatIfConstraintKind>("ban_node");
  const [draftTarget, setDraftTarget] = useState<string>(
    WHAT_IF_TARGET_OPTIONS.ban_node[0]!.id,
  );

  const chips = useMemo(
    () => getQuickTimeTravelChips(scenarioId, unlockMoves),
    [scenarioId, unlockMoves],
  );

  const iisIdSet = useMemo(
    () => new Set(iisConflict?.constraint_ids ?? []),
    [iisConflict?.constraint_ids],
  );

  const handleKindChange = (nextKind: WhatIfConstraintKind) => {
    setDraftKind(nextKind);
    setDraftTarget(WHAT_IF_TARGET_OPTIONS[nextKind][0]!.id);
  };

  const handleAddRule = () => {
    if (!draftTarget) {
      return;
    }
    onAddConstraint({
      kind: draftKind,
      target_id: draftTarget,
      nl_text: `${draftKind.replace("_", " ")} ${draftTarget}`,
    });
  };

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    onSubmitFork(nlInput);
  };

  const handleChipClick = (chip: QuickTimeTravelChip) => {
    onNlInputChange(chip.command);
    if (canFork && !isBusy) {
      onSubmitFork(chip.command);
    }
  };

  const whatIfCost =
    whatIfResult?.selected_plan &&
    typeof whatIfResult.selected_plan === "object" &&
    "metrics" in whatIfResult.selected_plan &&
    typeof (whatIfResult.selected_plan as { metrics?: { total_cost_eur?: unknown } })
      .metrics?.total_cost_eur === "number"
      ? (whatIfResult.selected_plan as { metrics: { total_cost_eur: number } })
          .metrics.total_cost_eur
      : null;

  return (
    <form
      onSubmit={handleSubmit}
      aria-label="What-If NL multi-constraint and Time-Travel fork bar"
      data-testid="what-if-constraint-bar"
      className="border-t border-rule bg-paper-2 px-md py-sm flex flex-col gap-xs shrink-0"
      noValidate
    >
      {/* Header rail: Title + Active Rules Editor Toggle + Branch Latency Receipt */}
      <div className="flex items-center justify-between gap-sm">
        <div className="flex items-center gap-xs min-w-0">
          <label
            htmlFor={inputId}
            className="text-xs font-medium text-ink whitespace-nowrap"
          >
            What-If NL / Fork
          </label>
          <button
            type="button"
            data-testid="what-if-editor-toggle"
            aria-expanded={editorOpen}
            onClick={() => setEditorOpen((open) => !open)}
            className={`ct-measure text-[10px] px-[6px] py-[2px] border cursor-pointer transition-colors duration-micro ease-ct-out whitespace-nowrap ${
              iisConflict
                ? "border-error bg-error-soft text-error"
                : activeConstraints.length > 0 || editorOpen
                  ? "border-accent-2 bg-accent-2-soft text-accent-2"
                  : "border-rule-2 bg-paper-3 text-muted hover:text-ink"
            }`}
          >
            Rules ({activeConstraints.length})
            {iisConflict ? " · IIS" : ""}
          </button>
        </div>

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

      {/* Active Restrictions & IIS Conflict Chips (visible whenever rules or IIS exist) */}
      {activeConstraints.length > 0 || iisConflict ? (
        <div
          data-testid="what-if-active-constraints"
          className="flex flex-wrap items-center gap-2xs"
        >
          {activeConstraints.map((item) => {
            const opId = constraintToOperatorId(item);
            const inIis = iisIdSet.has(opId);
            return (
              <span
                key={`${item.kind}:${item.target_id}`}
                className={`inline-flex items-center gap-2xs px-xs py-[2px] border ct-measure text-[10px] ${
                  inIis
                    ? "border-error bg-error-soft text-error"
                    : "border-rule-2 bg-paper-3 text-ink-2"
                }`}
              >
                <span>
                  {item.kind.replace("ban_", "!")} {item.target_id}
                </span>
                {inIis ? <span className="font-medium">IIS</span> : null}
                <button
                  type="button"
                  aria-label={`Remove constraint ${item.kind} ${item.target_id}`}
                  onClick={() => onRemoveConstraint(item.kind, item.target_id)}
                  className="text-muted hover:text-ink cursor-pointer ml-[2px]"
                >
                  ×
                </button>
              </span>
            );
          })}

          {iisConflict
            ? iisConflict.constraint_ids
                .filter(
                  (cid) =>
                    !activeConstraints.some(
                      (c) => constraintToOperatorId(c) === cid,
                    ),
                )
                .slice(0, 3)
                .map((cid) => (
                  <button
                    key={cid}
                    type="button"
                    onClick={() => onRelaxIisConstraint(cid)}
                    className="inline-flex items-center gap-2xs px-xs py-[2px] border border-error bg-error-soft text-error ct-measure text-[10px] hover:bg-paper-3 cursor-pointer"
                    title={`Relax IIS constraint ${cid}`}
                  >
                    <span>IIS {cid}</span>
                    <span className="underline">Relax</span>
                  </button>
                ))
            : null}

          {activeConstraints.length > 1 ? (
            <button
              type="button"
              onClick={onClearConstraints}
              className="ct-measure text-[10px] text-muted hover:text-ink underline cursor-pointer ml-2xs"
            >
              Clear all
            </button>
          ) : null}
        </div>
      ) : null}

      {/* Expandable Structured Constraint Editor (ban_node / ban_edge / ban_mode) */}
      {editorOpen ? (
        <div
          data-testid="what-if-constraint-editor"
          className="border border-rule-2 bg-paper-3 p-xs flex flex-col gap-xs"
        >
          <div className="flex items-center justify-between text-[10px] ct-measure text-muted">
            <span>STRUCTURED DSL EDITOR (OR-TOOLS + IIS)</span>
            <span className="text-success">€0.00 deterministic</span>
          </div>

          <div className="grid grid-cols-[100px_1fr_auto] gap-2xs items-stretch">
            <select
              aria-label="Constraint kind"
              value={draftKind}
              onChange={(e) =>
                handleKindChange(e.target.value as WhatIfConstraintKind)
              }
              className="ct-input !min-h-[28px] !px-xs !text-xs ct-measure"
            >
              <option value="ban_node">ban_node</option>
              <option value="ban_mode">ban_mode</option>
              <option value="ban_edge">ban_edge</option>
            </select>

            <select
              aria-label="Constraint target"
              value={draftTarget}
              onChange={(e) => setDraftTarget(e.target.value)}
              className="ct-input !min-h-[28px] !px-xs !text-xs ct-measure"
            >
              {WHAT_IF_TARGET_OPTIONS[draftKind].map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>

            <CtButton
              type="button"
              onClick={handleAddRule}
              className="!min-h-[28px] !text-xs !px-xs"
            >
              + Add
            </CtButton>
          </div>
        </div>
      ) : null}

      {/* Deterministic What-If Preview Result Banner */}
      {whatIfResult ? (
        <div
          data-testid="what-if-result-banner"
          className={`px-xs py-[4px] border-l-2 ct-measure text-[10px] flex items-center justify-between gap-xs ${
            whatIfResult.feasible
              ? "border-l-success bg-paper-3 text-ink-2"
              : "border-l-error bg-error-soft text-ink"
          }`}
        >
          <span className="truncate">
            What-If: <strong>{whatIfResult.status}</strong> ·{" "}
            {whatIfResult.operator_constraints.length} rule
            {whatIfResult.operator_constraints.length === 1 ? "" : "s"}
            {whatIfCost !== null ? ` · ${formatCompactEur(whatIfCost)}` : ""}
            {whatIfResult.iis
              ? ` · IIS ${whatIfResult.iis.total_shortfall_tonnes.toFixed(0)}t shortfall`
              : ""}
          </span>
          <span className="text-success shrink-0">€0.00</span>
        </div>
      ) : null}

      {/* Quick chips verified against backend constraint_parser (hidden while structured editor is open to preserve viewport height at 1280px) */}
      {!editorOpen ? (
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
      ) : null}

      {/* Natural Language Input + What-If Preview + Commit Fork */}
      <div className="flex items-stretch gap-2xs">
        <input
          id={inputId}
          type="text"
          value={nlInput}
          onChange={(e) => onNlInputChange(e.target.value)}
          aria-invalid={nlError ? "true" : undefined}
          aria-describedby={`${inputId}-helper`}
          placeholder="No uses Valencia y evita tren (ES / EN)"
          className="ct-input"
          disabled={isBusy}
        />
        <CtButton
          type="button"
          data-testid="what-if-solve-btn"
          loading={whatIfBusy}
          disabled={isBusy || (!nlInput.trim() && activeConstraints.length === 0)}
          onClick={() => onRunWhatIf(nlInput)}
          className="shrink-0"
        >
          What-If
        </CtButton>
        <CtButton
          type="submit"
          variant="primary"
          loading={isBusy}
          className="shrink-0"
        >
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
            ? "What-If tests multi-restrictions at €0.00; Fork branches evidence_join (0 SQL/RAG)."
            : "Test rules with What-If now, or inject a disruption to anchor live forks.")}
      </p>
    </form>
  );
}
