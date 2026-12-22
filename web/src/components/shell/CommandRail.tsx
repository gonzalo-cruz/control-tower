"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import type {
  AppRuntimeMode,
  ControlTowerView,
  FeedId,
  FeedTickerItem,
  StreamConnectionState,
} from "@/types/control-tower";
import { formatUtcClock } from "@/lib/feeds";
import {
  DEFAULT_COST_METER_STATE,
  type CostMeterState,
} from "@/lib/v2-surfaces";
import {
  CostMeterDrawer,
  CostMeterTrigger,
} from "@/components/shell/CostMeterHud";
import { CtButton } from "@/components/ui/Primitives";

export interface CommandRailProps {
  activeView: ControlTowerView;
  onViewChange: (view: ControlTowerView) => void;
  feeds: FeedTickerItem[];
  feedsLoading: boolean;
  onRefreshFeeds: () => void;
  runtimeMode: AppRuntimeMode;
  onRuntimeModeChange: (mode: AppRuntimeMode) => void;
  adminApiKey: string;
  onAdminApiKeyChange: (value: string) => void;
  streamState: StreamConnectionState;
  costMeter?: CostMeterState;
  onToggleKillSwitch?: () => void;
}

export function CommandRail({
  activeView,
  onViewChange,
  feeds,
  feedsLoading,
  onRefreshFeeds,
  runtimeMode,
  onRuntimeModeChange,
  adminApiKey,
  onAdminApiKeyChange,
  streamState,
  costMeter = DEFAULT_COST_METER_STATE,
  onToggleKillSwitch,
}: CommandRailProps) {
  const [selectedFeedId, setSelectedFeedId] = useState<FeedId | null>(null);
  const [modeDrawerOpen, setModeDrawerOpen] = useState(false);
  const [costDrawerOpen, setCostDrawerOpen] = useState(false);
  const [utcText, setUtcText] = useState<string>("--:--:-- UTC");

  useEffect(() => {
    const updateClock = () => setUtcText(formatUtcClock(new Date()));
    updateClock();
    const timer = window.setInterval(updateClock, 1000);
    return () => window.clearInterval(timer);
  }, []);

  const selectedFeed = feeds.find((item) => item.id === selectedFeedId) ?? null;

  return (
    <header className="sticky top-0 z-[300] w-full bg-paper border-b border-rule">
      <div className="h-rail flex items-center justify-between gap-md px-sm">
        {/* Left zone: Clean title + high-contrast framed navigation switcher */}
        <div className="flex items-center gap-md shrink-0">
          <span className="text-sm font-medium text-ink tracking-tight whitespace-nowrap">
            Iberia Control Tower
          </span>

          <nav
            aria-label="Primary control views"
            role="tablist"
            className="inline-flex items-center bg-paper-3 border border-rule-2 p-[2px]"
          >
            <button
              type="button"
              role="tab"
              aria-label="Operations Theatre"
              aria-selected={activeView === "theatre"}
              onClick={() => onViewChange("theatre")}
              className={`px-sm py-[5px] text-xs font-medium transition-colors duration-micro ease-ct-out cursor-pointer whitespace-nowrap ${
                activeView === "theatre"
                  ? "bg-accent text-accent-ink"
                  : "bg-transparent text-muted hover:text-ink"
              }`}
            >
              Operations
            </button>
            <button
              type="button"
              role="tab"
              aria-label="Forensics Workbench"
              aria-selected={activeView === "workbench"}
              onClick={() => onViewChange("workbench")}
              className={`px-sm py-[5px] text-xs font-medium transition-colors duration-micro ease-ct-out cursor-pointer whitespace-nowrap ${
                activeView === "workbench"
                  ? "bg-accent text-accent-ink"
                  : "bg-transparent text-muted hover:text-ink"
              }`}
            >
              Forensics
            </button>
          </nav>

          <nav
            aria-label="Public portfolio pages"
            className="hidden md:inline-flex items-center gap-2xs text-xs ct-measure"
          >
            <Link
              href="/case-study"
              className="px-xs py-[4px] border border-transparent text-muted hover:text-ink hover:border-rule no-underline whitespace-nowrap"
            >
              Case Study
            </Link>
            <Link
              href="/evals"
              className="px-xs py-[4px] border border-transparent text-muted hover:text-ink hover:border-rule no-underline whitespace-nowrap"
            >
              Evals
            </Link>
            <Link
              href="/replay"
              className="px-xs py-[4px] border border-transparent text-muted hover:text-ink hover:border-rule no-underline whitespace-nowrap"
            >
              Replay
            </Link>
          </nav>
        </div>

        {/* Center zone: Quiet, recessed passive telemetry indicators (clearly subordinate to nav tabs) */}
        <div
          className="hidden lg:flex items-center justify-center flex-1 min-w-0 gap-xs xl:gap-sm px-sm py-2xs bg-paper-3 border border-rule"
          aria-label="Five Iberian telemetry feeds"
        >
          {feeds.map((feed, idx) => {
            const isSelected = selectedFeedId === feed.id;
            const valueColorClass = feedsLoading
              ? "text-muted-2"
              : feed.thresholdBreached
                ? "text-error"
                : feed.status === "degraded" || feed.status === "stale"
                  ? "text-warn"
                  : "text-ink-2";

            return (
              <div key={feed.id} className="flex items-center gap-xs xl:gap-sm min-w-0">
                {idx > 0 ? (
                  <span
                    className="w-px h-3 bg-rule shrink-0"
                    aria-hidden="true"
                  />
                ) : null}
                <button
                  type="button"
                  aria-expanded={isSelected}
                  onClick={() => {
                    setModeDrawerOpen(false);
                    setCostDrawerOpen(false);
                    setSelectedFeedId((current) =>
                      current === feed.id ? null : feed.id,
                    );
                  }}
                  className={`flex items-center gap-2xs px-2xs py-[2px] text-left min-w-0 transition-colors duration-micro ease-ct-out cursor-pointer ${
                    isSelected
                      ? "bg-paper-2 text-ink"
                      : "bg-transparent hover:bg-paper-2"
                  }`}
                >
                  <span className="text-[11px] text-muted whitespace-nowrap">
                    {feed.shortName}
                  </span>
                  <span
                    className={`ct-measure text-[11px] font-medium whitespace-nowrap ${
                      valueColorClass === "text-ink-2" ? "text-ink" : valueColorClass
                    }`}
                  >
                    {feedsLoading ? "…" : feed.valueDisplay}
                  </span>
                  <span className="ct-measure text-[11px] text-muted whitespace-nowrap hidden xl:inline">
                    {feed.unitDisplay}
                  </span>
                </button>
              </div>
            );
          })}
        </div>

        {/* Right zone: Cost Meter HUD + Runtime mode + UTC clock */}
        <div className="flex items-center gap-xs xl:gap-sm shrink-0">
          <CostMeterTrigger
            costMeter={costMeter}
            expanded={costDrawerOpen}
            onToggle={() => {
              setModeDrawerOpen(false);
              setSelectedFeedId(null);
              setCostDrawerOpen((open) => !open);
            }}
          />

          <button
            type="button"
            aria-expanded={modeDrawerOpen}
            onClick={() => {
              setCostDrawerOpen(false);
              setSelectedFeedId(null);
              setModeDrawerOpen((open) => !open);
            }}
            className={`px-xs py-[5px] border text-xs ct-measure transition-colors duration-micro ease-ct-out cursor-pointer whitespace-nowrap ${
              modeDrawerOpen
                ? "bg-paper-2 border-rule-2 text-ink"
                : "bg-paper-3 border-rule text-muted hover:text-ink hover:border-rule-2"
            }`}
          >
            <span
              className={
                runtimeMode === "live"
                  ? "text-warn"
                  : streamState === "error"
                    ? "text-error"
                    : "text-ink-2"
              }
            >
              {runtimeMode === "live" ? "Live" : "Replay"}
            </span>
          </button>

          <span
            className="ct-measure text-xs text-muted whitespace-nowrap hidden sm:inline"
            aria-label="Coordinated Universal Time"
          >
            {utcText}
          </span>
        </div>
      </div>

      {/* Compact feed strip on smaller viewports (< lg) */}
      <div className="lg:hidden flex items-stretch overflow-x-auto border-t border-rule bg-paper-3">
        {feeds.map((feed) => (
          <button
            key={feed.id}
            type="button"
            onClick={() =>
              setSelectedFeedId((current) =>
                current === feed.id ? null : feed.id,
              )
            }
            className="flex items-center gap-2xs px-sm py-xs border-r border-rule shrink-0 text-left hover:bg-paper-2 cursor-pointer"
          >
            <span className="text-xs text-muted-2">{feed.shortName}</span>
            <span
              className={`ct-measure text-xs ${
                feed.thresholdBreached ? "text-error" : "text-ink-2"
              }`}
            >
              {feedsLoading ? "…" : feed.valueDisplay}
            </span>
            <span className="ct-measure text-xs text-muted-2">
              {feed.unitDisplay}
            </span>
          </button>
        ))}
      </div>

      {/* Expandable Ruled Telemetry Provenance Drawer */}
      {selectedFeed ? (
        <div
          role="region"
          aria-label={`${selectedFeed.shortName} telemetry provenance`}
          className="border-t border-rule bg-paper-2 px-md py-sm flex flex-wrap items-center justify-between gap-md"
        >
          <div className="flex flex-wrap items-center gap-lg">
            <div>
              <p className="text-xs text-muted">Feed source</p>
              <p className="text-sm font-medium text-ink">
                {selectedFeed.shortName}: {selectedFeed.sourceLabel}
              </p>
            </div>
            <div>
              <p className="text-xs text-muted">Measured reading</p>
              <p
                className={`ct-measure text-sm ${
                  selectedFeed.thresholdBreached ? "text-error" : "text-ink"
                }`}
              >
                {selectedFeed.valueDisplay} {selectedFeed.unitDisplay}
              </p>
            </div>
            <div>
              <p className="text-xs text-muted">Provenance</p>
              <p className="ct-measure text-sm text-accent-2">
                {selectedFeed.provenanceMode}
                {selectedFeed.sha256Short
                  ? ` / sha256:${selectedFeed.sha256Short}`
                  : ""}
              </p>
            </div>
            <div>
              <p className="text-xs text-muted">Fetched (UTC)</p>
              <p className="ct-measure text-sm text-ink-2">
                {selectedFeed.fetchedAtUtc ?? "No backend snapshot received"}
              </p>
            </div>
            {selectedFeed.thresholdDetail ? (
              <div>
                <p className="text-xs text-muted">Threshold note</p>
                <p className="text-sm text-ink-2">{selectedFeed.thresholdDetail}</p>
              </div>
            ) : null}
          </div>

          <div className="flex items-center gap-xs">
            <CtButton onClick={onRefreshFeeds} loading={feedsLoading}>
              Refresh
            </CtButton>
            <CtButton variant="ghost" onClick={() => setSelectedFeedId(null)}>
              Close
            </CtButton>
          </div>
        </div>
      ) : null}

      {/* Expandable Runtime Mode & X-Admin-Key Drawer */}
      {modeDrawerOpen ? (
        <div
          role="region"
          aria-label="Runtime execution mode controls"
          className="border-t border-rule bg-paper-2 px-md py-sm flex flex-wrap items-end justify-between gap-md"
        >
          <div className="flex flex-wrap items-end gap-md">
            <div className="flex flex-col gap-2xs">
              <span className="text-xs font-medium text-muted">
                Execution mode
              </span>
              <div className="flex items-center">
                <CtButton
                  variant={runtimeMode === "replay" ? "primary" : "default"}
                  onClick={() => onRuntimeModeChange("replay")}
                >
                  Replay (live OR-Tools)
                </CtButton>
                <CtButton
                  variant={runtimeMode === "live" ? "primary" : "default"}
                  onClick={() => onRuntimeModeChange("live")}
                  className="-ml-px"
                >
                  Live LLM
                </CtButton>
              </div>
            </div>

            {runtimeMode === "live" ? (
              <div className="flex flex-col gap-2xs min-w-[260px]">
                <label
                  htmlFor="ct-admin-api-key"
                  className="text-xs font-medium text-muted"
                >
                  X-Admin-Key header
                </label>
                <input
                  id="ct-admin-api-key"
                  type="password"
                  value={adminApiKey}
                  onChange={(event) => onAdminApiKeyChange(event.target.value)}
                  placeholder="Enter admin key"
                  autoComplete="off"
                  className="ct-input ct-measure"
                />
              </div>
            ) : (
              <p className="text-xs text-muted max-w-[46ch] pb-xs">
                Streams recorded LLM traces with zero API keys while solving
                multi-period MILP, waivers, and SQL diffs live on the server.
              </p>
            )}
          </div>

          <CtButton variant="ghost" onClick={() => setModeDrawerOpen(false)}>
            Close
          </CtButton>
        </div>
      ) : null}

      {/* Expandable Cost Meter & Budget Guard Drawer (v2.0 D24) */}
      {costDrawerOpen ? (
        <CostMeterDrawer
          costMeter={costMeter}
          onToggleKillSwitch={() => onToggleKillSwitch?.()}
          onClose={() => setCostDrawerOpen(false)}
        />
      ) : null}
    </header>
  );
}
