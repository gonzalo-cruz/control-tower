"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  PRESENTER_SCRIPTS,
  formatMmSs,
  type PresenterBeat,
  type PresenterScriptId,
} from "@/lib/presenter";
import { CtButton } from "@/components/ui/Primitives";

export interface PresenterCaptionBarProps {
  active: boolean;
  scriptId: PresenterScriptId;
  beatIndex: number;
  captionsVisible: boolean;
  cleanFeed: boolean;
  autoAdvance: boolean;
  onScriptChange: (scriptId: PresenterScriptId) => void;
  onBeatChange: (beatIndex: number) => void;
  onToggleCaptions: () => void;
  onToggleCleanFeed: () => void;
  onToggleAutoAdvance: () => void;
  onExit: () => void;
  onCopyPermalink?: () => void;
  permalinkStatus?: "idle" | "copied" | "failed";
  /** "overlay" floats fixed over full-bleed map (/); "docked" sits in document flow below theatre (/replay). */
  placement?: "overlay" | "docked";
}

export function PresenterCaptionBar({
  active,
  scriptId,
  beatIndex,
  captionsVisible,
  cleanFeed,
  autoAdvance,
  onScriptChange,
  onBeatChange,
  onToggleCaptions,
  onToggleCleanFeed,
  onToggleAutoAdvance,
  onExit,
  onCopyPermalink,
  permalinkStatus = "idle",
  placement = "overlay",
}: PresenterCaptionBarProps) {
  const [notesOpen, setNotesOpen] = useState(false);
  const [beatElapsedSec, setBeatElapsedSec] = useState(0);
  const completedBeatKeyRef = useRef<string | null>(null);

  const script = PRESENTER_SCRIPTS[scriptId];
  const safeBeatIndex = Math.max(0, Math.min(script.beats.length - 1, beatIndex));
  const beat: PresenterBeat = script.beats[safeBeatIndex]!;

  const priorDurationSec = useMemo(() => {
    let sum = 0;
    for (let i = 0; i < safeBeatIndex; i += 1) {
      sum += script.beats[i]!.durationSec;
    }
    return sum;
  }, [safeBeatIndex, script.beats]);

  useEffect(() => {
    setBeatElapsedSec(0);
    completedBeatKeyRef.current = null;
  }, [safeBeatIndex, scriptId]);

  useEffect(() => {
    if (!active || !autoAdvance) {
      completedBeatKeyRef.current = null;
      return undefined;
    }
    const timer = window.setInterval(() => {
      setBeatElapsedSec((prev) => Math.min(beat.durationSec, prev + 1));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [active, autoAdvance, beat.durationSec]);

  /* React to beat completion outside setState updaters (StrictMode & concurrent-safe) */
  useEffect(() => {
    if (!active || !autoAdvance || beatElapsedSec < beat.durationSec) {
      return;
    }
    const completionKey = `${scriptId}:${safeBeatIndex}`;
    if (completedBeatKeyRef.current === completionKey) {
      return;
    }
    completedBeatKeyRef.current = completionKey;
    if (safeBeatIndex < script.beats.length - 1) {
      onBeatChange(safeBeatIndex + 1);
    } else {
      onToggleAutoAdvance();
    }
  }, [
    active,
    autoAdvance,
    beat.durationSec,
    beatElapsedSec,
    onBeatChange,
    onToggleAutoAdvance,
    safeBeatIndex,
    script.beats.length,
    scriptId,
  ]);

  useEffect(() => {
    if (!active) {
      return undefined;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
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
      if (event.key === "ArrowRight") {
        event.preventDefault();
        if (safeBeatIndex < script.beats.length - 1) {
          onBeatChange(safeBeatIndex + 1);
        }
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        if (safeBeatIndex > 0) {
          onBeatChange(safeBeatIndex - 1);
        }
      } else if (event.key === " ") {
        event.preventDefault();
        onToggleAutoAdvance();
      } else if (event.key === "c" || event.key === "C") {
        event.preventDefault();
        onToggleCaptions();
      } else if (event.key === "h" || event.key === "H") {
        event.preventDefault();
        onToggleCleanFeed();
      } else if (event.key === "n" || event.key === "N") {
        event.preventDefault();
        setNotesOpen((open) => !open);
      } else if (event.key === "Escape") {
        event.preventDefault();
        onExit();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [
    active,
    onBeatChange,
    onExit,
    onToggleAutoAdvance,
    onToggleCaptions,
    onToggleCleanFeed,
    safeBeatIndex,
    script.beats.length,
  ]);

  if (!active) {
    return null;
  }

  const totalElapsedSec = Math.min(
    script.totalDurationSec,
    priorDurationSec + beatElapsedSec,
  );
  const beatProgressPct = Math.min(
    100,
    Math.round((beatElapsedSec / Math.max(1, beat.durationSec)) * 100),
  );

  const containerClass =
    placement === "docked"
      ? "shrink-0 z-[400] w-full bg-paper-3 border-t border-rule-2 px-md py-xs flex flex-col items-center gap-xs"
      : "fixed inset-x-0 bottom-0 z-[500] pointer-events-none px-md pb-md flex flex-col items-center gap-xs";

  return (
    <aside
      aria-label="Guided Presenter Mode and recording captions"
      data-testid="presenter-caption-bar"
      className={containerClass}
    >
      {/* Broadcast-grade Lower-Third Recording Captions */}
      {captionsVisible ? (
        <div
          data-testid="presenter-lower-third"
          className={`pointer-events-auto w-full ${
            placement === "docked" ? "max-w-[1400px] bg-paper" : "max-w-[1040px] bg-paper-3/95 backdrop-blur-sm"
          } border border-rule-2 border-l-4 border-l-accent px-md py-xs ct-ticks`}
        >
          <div className="flex flex-wrap items-center justify-between gap-xs mb-3xs">
            <div className="flex items-center gap-sm">
              <span className="ct-measure text-[11px] font-medium text-accent-ink bg-accent px-xs py-[1px]">
                BEAT {String(safeBeatIndex + 1).padStart(2, "0")}/
                {String(script.beats.length).padStart(2, "0")}
              </span>
              <span className="ct-measure text-xs text-accent-2">
                {beat.timeWindow}
              </span>
              <span className="text-xs font-medium text-ink">{beat.title}</span>
            </div>
            <span className="ct-measure text-[11px] text-muted">
              {formatMmSs(totalElapsedSec)} / {formatMmSs(script.totalDurationSec)}
              {autoAdvance ? " · REC REEL" : " · MANUAL"}
            </span>
          </div>

          <p
            data-testid="presenter-caption-text"
            className="text-sm md:text-md font-medium text-ink leading-snug max-w-[92ch]"
          >
            {beat.caption}
          </p>

          {/* Beat progress hairline */}
          <div className="mt-xs h-[2px] w-full bg-rule overflow-hidden">
            <div
              className="h-full bg-accent transition-all duration-short ease-ct-out"
              style={{ width: `${autoAdvance ? beatProgressPct : 100}%` }}
            />
          </div>
        </div>
      ) : null}

      {/* Speaker Director Notes Drawer (hidden automatically in Clean-Feed recording mode) */}
      {notesOpen && !cleanFeed ? (
        <div
          data-testid="presenter-speaker-notes"
          className={`pointer-events-auto w-full ${
            placement === "docked" ? "max-w-[1400px]" : "max-w-[1040px]"
          } bg-paper-2 border border-rule-2 px-md py-xs grid grid-cols-1 md:grid-cols-2 gap-md text-xs`}
        >
          <div className="flex flex-col gap-2xs">
            <span className="ct-measure text-[11px] uppercase tracking-wider text-warn">
              Operator Cue · On Screen
            </span>
            <p className="text-ink-2 leading-relaxed">{beat.cueAction}</p>
          </div>
          <div className="flex flex-col gap-2xs md:border-l md:border-rule md:pl-md">
            <span className="ct-measure text-[11px] uppercase tracking-wider text-success">
              Signal to Reviewer · {script.audience}
            </span>
            <p className="text-ink-2 leading-relaxed">{beat.reviewerSignal}</p>
          </div>
        </div>
      ) : null}

      {/* Presenter Control Deck (compact 1-button restore in Clean-Feed recording mode) */}
      {cleanFeed ? (
        <div className="pointer-events-auto flex items-center gap-xs">
          <button
            type="button"
            data-testid="presenter-restore-controls"
            onClick={onToggleCleanFeed}
            className="ct-measure text-[11px] bg-paper border border-rule px-sm py-2xs text-muted hover:text-ink cursor-pointer"
          >
            Clean Feed Active · Press H to show controls
          </button>
        </div>
      ) : (
        <div
          data-testid="presenter-control-deck"
          className={`pointer-events-auto w-full ${
            placement === "docked" ? "max-w-[1400px]" : "max-w-[1040px]"
          } bg-paper border border-rule-2 px-sm py-[5px] flex flex-wrap items-center justify-between gap-sm`}
        >
          {/* Left: Script mode + Beat step controls */}
          <div className="flex flex-wrap items-center gap-xs">
            <div className="inline-flex border border-rule bg-paper-3 p-[2px]">
              {(["90s", "fde-6min"] as const).map((id) => {
                const def = PRESENTER_SCRIPTS[id];
                const selected = id === scriptId;
                return (
                  <button
                    key={id}
                    type="button"
                    onClick={() => onScriptChange(id)}
                    className={`px-xs py-[3px] text-[11px] ct-measure cursor-pointer ${
                      selected
                        ? "bg-accent text-accent-ink font-medium"
                        : "text-muted hover:text-ink"
                    }`}
                  >
                    {def.shortLabel}
                  </button>
                );
              })}
            </div>

            <div className="inline-flex items-center">
              <CtButton
                onClick={() => onBeatChange(Math.max(0, safeBeatIndex - 1))}
                disabled={safeBeatIndex === 0}
                aria-label="Previous presenter beat"
                className="min-h-[28px] px-xs text-xs"
              >
                ← Prev
              </CtButton>
              <CtButton
                variant={autoAdvance ? "primary" : "default"}
                onClick={onToggleAutoAdvance}
                aria-label={autoAdvance ? "Pause presenter reel" : "Auto-play presenter reel"}
                className="min-h-[28px] px-xs text-xs -ml-px ct-measure"
              >
                {autoAdvance ? "Pause" : "Auto"}
              </CtButton>
              <CtButton
                onClick={() =>
                  onBeatChange(Math.min(script.beats.length - 1, safeBeatIndex + 1))
                }
                disabled={safeBeatIndex === script.beats.length - 1}
                aria-label="Next presenter beat"
                className="min-h-[28px] px-xs text-xs -ml-px"
              >
                Next →
              </CtButton>
            </div>
          </div>

          {/* Center: Beat jump strip */}
          <div
            className="flex items-center gap-[3px]"
            role="tablist"
            aria-label="Presenter beat timeline"
          >
            {script.beats.map((item, idx) => {
              const current = idx === safeBeatIndex;
              const visited = idx < safeBeatIndex;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={current}
                  title={`${item.timeWindow} · ${item.title}`}
                  onClick={() => onBeatChange(idx)}
                  className={`h-5 px-xs ct-measure text-[10px] border cursor-pointer transition-colors duration-micro ${
                    current
                      ? "bg-accent text-accent-ink border-accent font-medium"
                      : visited
                        ? "bg-paper-2 text-ink-2 border-rule-2 hover:border-muted"
                        : "bg-paper-3 text-muted border-rule hover:text-ink"
                  }`}
                >
                  {String(idx + 1).padStart(2, "0")}
                </button>
              );
            })}
          </div>

          {/* Right: Captions, Notes, Clean-Feed, Permalink & Exit */}
          <div className="flex flex-wrap items-center gap-2xs">
            <CtButton
              variant={captionsVisible ? "default" : "ghost"}
              onClick={onToggleCaptions}
              className="min-h-[28px] px-xs text-xs ct-measure"
            >
              {captionsVisible ? "CC On" : "CC Off"}
            </CtButton>
            <CtButton
              variant={notesOpen ? "primary" : "ghost"}
              onClick={() => setNotesOpen((o) => !o)}
              className="min-h-[28px] px-xs text-xs ct-measure"
            >
              Cues
            </CtButton>
            <CtButton
              variant="ghost"
              onClick={onToggleCleanFeed}
              title="Hide controls for 1080p/60fps recording (Press H)"
              className="min-h-[28px] px-xs text-xs ct-measure"
            >
              Clean Feed
            </CtButton>
            {onCopyPermalink ? (
              <CtButton
                variant={permalinkStatus === "failed" ? "danger" : "default"}
                onClick={onCopyPermalink}
                className="min-h-[28px] px-xs text-xs ct-measure"
              >
                {permalinkStatus === "copied"
                  ? "Link Copied"
                  : permalinkStatus === "failed"
                    ? "Copy Failed"
                    : "Permalink"}
              </CtButton>
            ) : null}
            <CtButton
              variant="danger"
              onClick={onExit}
              className="min-h-[28px] px-xs text-xs ct-measure"
            >
              Exit
            </CtButton>
          </div>
        </div>
      )}
    </aside>
  );
}
