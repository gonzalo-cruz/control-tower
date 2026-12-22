"use client";

import { useState } from "react";
import type {
  CopilotAnswerResponse,
  CopilotVerifiedCitation,
  InspectorTab,
} from "@/types/control-tower";
import { CtButton } from "@/components/ui/Primitives";

export interface OpsCopilotPanelProps {
  scenarioId: string;
  activeBranchId: string;
  threadId: string | null;
  busy: boolean;
  history: readonly {
    id: string;
    response: CopilotAnswerResponse;
    source: "live" | "fallback";
  }[];
  errorMessage: string | null;
  onAsk: (question: string) => void;
  onJumpToCitation?: (citation: CopilotVerifiedCitation, tab: InspectorTab) => void;
}

const QUICK_PROMPTS: readonly string[] = [
  "Compare active branch cost, delay and Scope 3 vs v1",
  "List active contract contradictions and verified PDF clauses",
  "Check the 5 Iberian feeds and quarantine guard status",
  "Show read-only audit summary for this thread",
] as const;

/**
 * Strictly Read-Only Ops Copilot panel wired to `POST /copilot/ask` (V21-03)
 * with zero write-SQL capability, verified tool-call trace, and clickable PDF
 * bbox citations.
 */
export function OpsCopilotPanel({
  scenarioId,
  activeBranchId,
  threadId,
  busy,
  history,
  errorMessage,
  onAsk,
  onJumpToCitation,
}: OpsCopilotPanelProps) {
  const [draft, setDraft] = useState("");
  const latestRateLimit =
    history.length > 0
      ? history[history.length - 1]!.response.rate_limit_remaining
      : null;

  const submit = (question: string) => {
    const trimmed = question.trim();
    if (!trimmed || busy) {
      return;
    }
    onAsk(trimmed);
    setDraft("");
  };

  return (
    <section
      id="ops-copilot-slot"
      data-testid="ops-copilot-panel"
      aria-label="Read-only Ops Copilot"
      className="h-full flex flex-col min-h-0"
    >
      {/* Header + strict Read-Only guardrail strip */}
      <div className="px-md py-sm border-b border-rule bg-paper-2 shrink-0 flex flex-col gap-2xs">
        <div className="flex items-center justify-between gap-xs">
          <div className="flex items-center gap-xs min-w-0">
            <h2 className="text-xs font-medium text-ink">Ops Copilot</h2>
            <span
              data-testid="copilot-readonly-badge"
              className="ct-measure text-[9.5px] uppercase px-[5px] py-[1px] border border-accent-2 bg-accent-2-soft text-accent-2"
            >
              READ-ONLY · NO WRITE SQL
            </span>
          </div>
          <span className="ct-measure text-[10px] text-muted shrink-0">
            {latestRateLimit !== null ? `${latestRateLimit} req/min` : "20 req/min"}
          </span>
        </div>
        <p className="ct-measure text-[10px] text-muted truncate">
          scope: {scenarioId} · branch:{activeBranchId} ·{" "}
          {threadId ? `thread:${threadId.slice(0, 14)}` : "baseline"}
        </p>
      </div>

      {/* Quick Prompts */}
      <div className="px-md py-xs border-b border-rule bg-paper-3 shrink-0 flex flex-wrap gap-[5px]">
        {QUICK_PROMPTS.map((prompt) => (
          <button
            key={prompt}
            type="button"
            disabled={busy}
            onClick={() => submit(prompt)}
            className="text-left px-xs py-[3px] border border-rule-2 bg-paper hover:bg-paper-2 text-[10.5px] text-ink-2 hover:text-ink transition-colors duration-micro ease-ct-out cursor-pointer disabled:opacity-50"
          >
            {prompt}
          </button>
        ))}
      </div>

      {errorMessage ? (
        <div
          role="alert"
          className="px-md py-xs border-b border-error bg-error-soft text-xs text-ink shrink-0"
        >
          {errorMessage}
        </div>
      ) : null}

      {/* Transcript */}
      <div className="flex-1 min-h-0 overflow-y-auto p-md flex flex-col gap-sm">
        {history.length === 0 ? (
          <div className="border border-rule bg-paper-2 p-sm flex flex-col gap-xs">
            <p className="text-xs font-medium text-ink">
              Grounded read-only operations intelligence
            </p>
            <p className="text-xs text-muted leading-relaxed">
              Ask about active solver plans, contract contradictions, 5 Iberian
              telemetry feeds, or node audit traces. Mutating SQL is blocked at
              the AST guardrail.
            </p>
          </div>
        ) : (
          history.map((entry) => {
            const { response, source } = entry;
            return (
              <article
                key={entry.id}
                data-testid="copilot-answer-card"
                className="border border-rule-2 bg-paper-2 flex flex-col"
              >
                {/* Question row */}
                <div className="px-sm py-xs border-b border-rule bg-paper-3 flex items-center justify-between gap-xs">
                  <p className="text-xs font-medium text-ink">
                    {response.question}
                  </p>
                  <span className="ct-measure text-[9.5px] text-muted shrink-0">
                    {source === "live" ? "/copilot/ask" : "local replay"}
                  </span>
                </div>

                {/* Answer body */}
                <div className="px-sm py-xs text-xs text-ink-2 leading-relaxed">
                  {response.answer}
                </div>

                {/* Executed read-only tools */}
                {response.tool_calls.length > 0 ? (
                  <div className="px-sm py-xs border-t border-rule bg-paper-3 flex flex-col gap-[4px]">
                    <span className="ct-measure text-[9.5px] uppercase text-muted-2">
                      Read-only tool trace ({response.tool_calls.length})
                    </span>
                    {response.tool_calls.map((tc, idx) => (
                      <div
                        key={`${tc.tool}-${idx}`}
                        className="flex items-center justify-between gap-xs text-[10.5px] ct-measure"
                      >
                        <span
                          className={tc.ok ? "text-accent-2" : "text-error"}
                        >
                          {tc.tool} · {tc.ok ? "OK" : "BLOCKED"}
                        </span>
                        <span className="text-muted truncate flex-1">
                          {tc.summary}
                        </span>
                        <span className="text-muted-2 shrink-0">
                          {tc.latency_ms.toFixed(1)} ms
                        </span>
                      </div>
                    ))}
                  </div>
                ) : null}

                {/* Verified PDF bbox citations */}
                {response.citations.length > 0 ? (
                  <div className="px-sm py-xs border-t border-rule flex flex-col gap-[4px]">
                    <span className="ct-measure text-[9.5px] uppercase text-muted-2">
                      Verified PDF bbox citations ({response.citations.length})
                    </span>
                    {response.citations.map((cit, idx) => (
                      <button
                        key={`${cit.pdf_id}-${cit.clause_id}-${idx}`}
                        type="button"
                        onClick={() => onJumpToCitation?.(cit, "forensics")}
                        className="text-left border border-rule bg-paper px-xs py-[4px] hover:border-accent-2 transition-colors duration-micro ease-ct-out cursor-pointer"
                      >
                        <div className="flex items-center justify-between gap-xs ct-measure text-[10px]">
                          <span className="text-accent-2">
                            {cit.pdf_id} p.{cit.page_number} · Cl.{cit.clause_id}
                          </span>
                          <span className="text-success">VERIFIED BBOX</span>
                        </div>
                        <p className="text-[11px] text-muted mt-[2px] line-clamp-2">
                          {cit.verbatim_quote}
                        </p>
                      </button>
                    ))}
                  </div>
                ) : null}
              </article>
            );
          })
        )}
      </div>

      {/* Input Form */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit(draft);
        }}
        className="p-sm border-t border-rule bg-paper-2 shrink-0 flex items-center gap-xs"
      >
        <input
          id="ct-copilot-input"
          data-testid="copilot-question-input"
          type="text"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Ask read-only Ops Copilot (SQL, contracts, feeds)…"
          className="ct-input flex-1 !min-h-[30px] !text-xs"
        />
        <CtButton
          type="submit"
          variant="primary"
          loading={busy}
          data-testid="copilot-ask-btn"
          className="!min-h-[30px] !px-sm !text-xs"
        >
          Ask
        </CtButton>
      </form>
    </section>
  );
}
