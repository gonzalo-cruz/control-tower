"use client";

import { useState } from "react";
import type { ScenarioId } from "@/types/control-tower";

export interface CrisisControlBarProps {
  crisisActive: boolean;
  crisisLoading: boolean;
  seed: number;
  simEventsCount: number;
  simSource: "sse" | "fallback" | null;
  scenarioId: ScenarioId;
  compareOpen: boolean;
  onSeedChange: (nextSeed: number) => void;
  onRollSeed: () => void;
  onTriggerCrisisMode: () => void;
  onCopySeed: () => Promise<boolean> | boolean;
  onCopyPermalink: () => Promise<boolean> | boolean;
  onToggleCompare: () => void;
  onDemoReset: () => void;
}

/**
 * Hairline Technical-Brutalist Crisis Mode & Reproducibility control bar docked
 * above the 2.5D Iberian Theatre canvas (zero overlap with HUD / Deck toggles).
 */
export function CrisisControlBar({
  crisisActive,
  crisisLoading,
  seed,
  simEventsCount,
  simSource,
  scenarioId,
  compareOpen,
  onSeedChange,
  onRollSeed,
  onTriggerCrisisMode,
  onCopySeed,
  onCopyPermalink,
  onToggleCompare,
  onDemoReset,
}: CrisisControlBarProps) {
  const [seedInput, setSeedInput] = useState(String(seed));
  const [seedCopied, setSeedCopied] = useState(false);
  const [permalinkCopied, setPermalinkCopied] = useState(false);

  // Keep input synced when parent rolls or resets seed
  const displayedSeed =
    Number.parseInt(seedInput, 10) === seed ? seedInput : String(seed);

  const commitSeedInput = (raw: string) => {
    setSeedInput(raw);
    const parsed = Number.parseInt(raw.trim(), 10);
    if (Number.isFinite(parsed) && parsed >= 0 && parsed <= 9_999_999_999) {
      onSeedChange(parsed);
    }
  };

  const handleCopySeedClick = async () => {
    const ok = await onCopySeed();
    if (ok) {
      setSeedCopied(true);
      window.setTimeout(() => setSeedCopied(false), 1600);
    }
  };

  const handleCopyPermalinkClick = async () => {
    const ok = await onCopyPermalink();
    if (ok) {
      setPermalinkCopied(true);
      window.setTimeout(() => setPermalinkCopied(false), 1800);
    }
  };

  return (
    <div
      id="crisis-control-bar"
      role="region"
      aria-label="Crisis Mode 1-click, deterministic seed and 2x2 comparison controls"
      className="shrink-0 h-[38px] px-sm bg-paper border-b border-rule flex items-center justify-between gap-xs overflow-x-auto"
    >
      {/* Left: 1-Click Modo Crisis + Visible Seed + Copy + Roll */}
      <div className="flex items-center gap-xs shrink-0">
        <button
          type="button"
          data-testid="crisis-mode-btn"
          disabled={crisisLoading}
          onClick={onTriggerCrisisMode}
          aria-pressed={crisisActive}
          className={`h-[26px] px-sm border ct-measure text-[11px] font-medium flex items-center gap-[6px] transition-colors duration-micro ease-ct-out cursor-pointer disabled:opacity-50 whitespace-nowrap ${
            crisisActive
              ? "border-error bg-error text-paper"
              : "border-error bg-error-soft text-error hover:bg-error hover:text-paper"
          }`}
        >
          <span
            aria-hidden="true"
            className={`w-[6px] h-[6px] ${
              crisisActive ? "bg-paper" : "bg-error"
            }`}
          />
          <span>
            {crisisLoading
              ? "Arming Crisis…"
              : crisisActive
                ? `Crisis Live (${simEventsCount} ev)`
                : "Crisis Mode · 1-Click"}
          </span>
        </button>

        {/* Deterministic Seed Group */}
        <div className="flex items-stretch h-[26px] border border-rule-2 bg-paper-3">
          <label
            htmlFor="ct-crisis-seed-input"
            className="px-[6px] flex items-center ct-measure text-[10px] uppercase tracking-[0.05em] text-muted border-r border-rule"
          >
            Seed
          </label>
          <input
            id="ct-crisis-seed-input"
            data-testid="crisis-seed-input"
            type="text"
            inputMode="numeric"
            value={displayedSeed}
            onChange={(e) => commitSeedInput(e.target.value)}
            aria-label="Deterministic simulation seed"
            className="w-[74px] px-[6px] bg-transparent text-ink ct-measure text-[11px] focus:outline-none focus:bg-paper-2"
          />
          <button
            type="button"
            data-testid="crisis-roll-seed-btn"
            onClick={() => {
              onRollSeed();
            }}
            title="Roll a new deterministic seed"
            className="px-[6px] border-l border-rule ct-measure text-[10px] text-muted hover:text-ink hover:bg-paper-2 cursor-pointer"
          >
            Roll
          </button>
          <button
            type="button"
            data-testid="crisis-copy-seed-btn"
            onClick={() => void handleCopySeedClick()}
            className="px-[7px] border-l border-rule ct-measure text-[10px] text-ink-2 hover:text-ink hover:bg-paper-2 cursor-pointer whitespace-nowrap"
          >
            {seedCopied ? "Copied" : "Copy"}
          </button>
        </div>

        {crisisActive && simSource ? (
          <span
            data-testid="crisis-sim-source-badge"
            className="hidden xl:inline-flex items-center h-[26px] px-[6px] border border-rule bg-paper-3 ct-measure text-[10px] text-muted whitespace-nowrap"
          >
            {simSource === "sse" ? "/sim/events SSE" : "seeded local"} ·{" "}
            {scenarioId} · 72h
          </span>
        ) : null}
      </div>

      {/* Right: Permalink + 2x2 Ghost-vs-Fork Compare + Demo Reset */}
      <div className="flex items-center gap-xs shrink-0">
        <button
          type="button"
          data-testid="crisis-copy-permalink-btn"
          onClick={() => void handleCopyPermalinkClick()}
          className="h-[26px] px-xs border border-rule-2 bg-paper-2 hover:bg-paper-3 text-ink-2 hover:text-ink ct-measure text-[10px] transition-colors duration-micro ease-ct-out cursor-pointer whitespace-nowrap"
        >
          {permalinkCopied ? "Permalink copied" : "Permalink"}
        </button>

        <button
          type="button"
          data-testid="compare-2x2-toggle-btn"
          aria-pressed={compareOpen}
          onClick={onToggleCompare}
          className={`h-[26px] px-xs border ct-measure text-[10px] font-medium transition-colors duration-micro ease-ct-out cursor-pointer whitespace-nowrap ${
            compareOpen
              ? "border-accent-2 bg-accent-2-soft text-accent-2"
              : "border-rule-2 bg-paper-2 text-ink hover:border-muted"
          }`}
        >
          2×2 Ghost vs Fork
        </button>

        <button
          type="button"
          data-testid="demo-reset-btn"
          onClick={onDemoReset}
          className="h-[26px] px-xs border border-rule-2 bg-paper-3 hover:bg-paper-2 text-muted hover:text-ink ct-measure text-[10px] transition-colors duration-micro ease-ct-out cursor-pointer whitespace-nowrap"
          title="Reset Crisis Mode, branches, scrubber, and camera to pristine baseline"
        >
          Demo Reset
        </button>
      </div>
    </div>
  );
}
