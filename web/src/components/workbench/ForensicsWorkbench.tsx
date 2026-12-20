"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type {
  AblationResponse,
  ChaosReportResponse,
  DataRegionState,
  FeedFreshnessReportResponse,
  LakehouseDeltaDiffResponse,
  MedallionFlowResponse,
  QuarantineRecordsResponse,
} from "@/types/control-tower";
import {
  ApiClientError,
  fetchAblation,
  fetchChaosReport,
  fetchDeltaDiff,
  fetchLakehouseFeeds,
  fetchMedallionFlow,
  fetchQuarantineRecords,
  getApiBaseUrl,
} from "@/lib/api";
import { CtButton } from "@/components/ui/Primitives";
import { MedallionFlowStrip } from "@/components/workbench/MedallionFlowStrip";
import { DeltaTimeTravelInspector } from "@/components/workbench/DeltaTimeTravelInspector";
import { QuarantineForensicsPanel } from "@/components/workbench/QuarantineForensicsPanel";
import { FeedsProvenanceMonitor } from "@/components/workbench/FeedsProvenanceMonitor";
import { AblationChartsPanel } from "@/components/workbench/AblationChartsPanel";
import { ChaosMatrixPanel } from "@/components/workbench/ChaosMatrixPanel";

export interface ForensicsWorkbenchProps {
  /** Callback so parent Command Rail can refresh shared /lakehouse/health state. */
  onReloadHealth?: () => Promise<void> | void;
}

const SECTION_LINKS = [
  { id: "wb-medallion", label: "Medallion" },
  { id: "wb-delta", label: "Delta Log" },
  { id: "wb-quarantine", label: "Quarantine" },
  { id: "wb-feeds", label: "Telemetry" },
  { id: "wb-ablation", label: "Ablation" },
  { id: "wb-chaos", label: "Chaos" },
] as const;

function errorText(err: unknown, endpoint: string): string {
  if (err instanceof Error) {
    return `${err.message} (${getApiBaseUrl()}${endpoint})`;
  }
  return `Unable to reach ${getApiBaseUrl()}${endpoint}.`;
}

export function ForensicsWorkbench({ onReloadHealth }: ForensicsWorkbenchProps) {
  const [medallion, setMedallion] = useState<MedallionFlowResponse | null>(null);
  const [medallionState, setMedallionState] = useState<DataRegionState>("loading");
  const [medallionError, setMedallionError] = useState<string | null>(null);

  const [deltaDiff, setDeltaDiff] = useState<LakehouseDeltaDiffResponse | null>(null);
  const [deltaState, setDeltaState] = useState<DataRegionState>("loading");
  const [deltaError, setDeltaError] = useState<string | null>(null);

  const [quarantineRecords, setQuarantineRecords] =
    useState<QuarantineRecordsResponse | null>(null);
  const [quarantineState, setQuarantineState] =
    useState<DataRegionState>("loading");
  const [quarantineError, setQuarantineError] = useState<string | null>(null);
  const [sourceFilter, setSourceFilter] = useState("");
  const [ruleFilter, setRuleFilter] = useState("");

  const [feeds, setFeeds] = useState<FeedFreshnessReportResponse | null>(null);
  const [feedsState, setFeedsState] = useState<DataRegionState>("loading");
  const [feedsError, setFeedsError] = useState<string | null>(null);

  const [ablationSplit, setAblationSplit] = useState<"dev" | "golden">("dev");
  const [ablation, setAblation] = useState<AblationResponse | null>(null);
  const [ablationState, setAblationState] = useState<DataRegionState>("loading");
  const [ablationError, setAblationError] = useState<string | null>(null);

  const [chaos, setChaos] = useState<ChaosReportResponse | null>(null);
  const [chaosState, setChaosState] = useState<DataRegionState>("loading");
  const [chaosError, setChaosError] = useState<string | null>(null);

  const [refreshing, setRefreshing] = useState(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadMedallion = useCallback(async (signal?: AbortSignal) => {
    setMedallionState("loading");
    setMedallionError(null);
    try {
      const payload = await fetchMedallionFlow(signal);
      if (!mountedRef.current) return;
      setMedallion(payload);
      setMedallionState(payload.available ? "ready" : "empty");
    } catch (err) {
      if (!mountedRef.current || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      setMedallion(null);
      setMedallionState("error");
      setMedallionError(errorText(err, "/lakehouse/medallion"));
    }
  }, []);

  const loadDeltaDiff = useCallback(async (signal?: AbortSignal) => {
    setDeltaState("loading");
    setDeltaError(null);
    try {
      const payload = await fetchDeltaDiff(signal);
      if (!mountedRef.current) return;
      setDeltaDiff(payload);
      setDeltaState(payload.versions.length > 0 ? "ready" : "empty");
    } catch (err) {
      if (!mountedRef.current || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      setDeltaDiff(null);
      if (err instanceof ApiClientError && err.status === 404) {
        setDeltaState("empty");
      } else {
        setDeltaState("error");
        setDeltaError(errorText(err, "/lakehouse/delta-diff"));
      }
    }
  }, []);

  const loadQuarantineRecords = useCallback(
    async (src: string, rule: string, signal?: AbortSignal) => {
      setQuarantineState("loading");
      setQuarantineError(null);
      try {
        const payload = await fetchQuarantineRecords({
          limit: 100,
          sourceTable: src || undefined,
          rejectionRule: rule || undefined,
          signal,
        });
        if (!mountedRef.current) return;
        setQuarantineRecords(payload);
        if (!payload.available || payload.records.length === 0) {
          setQuarantineState("empty");
        } else {
          setQuarantineState("ready");
        }
      } catch (err) {
        if (
          !mountedRef.current ||
          (err instanceof DOMException && err.name === "AbortError")
        ) {
          return;
        }
        setQuarantineRecords(null);
        setQuarantineState("error");
        setQuarantineError(errorText(err, "/lakehouse/quarantine/records"));
      }
    },
    [],
  );

  const loadFeeds = useCallback(async (signal?: AbortSignal) => {
    setFeedsState("loading");
    setFeedsError(null);
    try {
      const payload = await fetchLakehouseFeeds(signal);
      if (!mountedRef.current) return;
      setFeeds(payload);
      setFeedsState(payload.feeds.length > 0 ? "ready" : "empty");
    } catch (err) {
      if (!mountedRef.current || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      setFeeds(null);
      setFeedsState("error");
      setFeedsError(errorText(err, "/lakehouse/feeds"));
    }
  }, []);

  const loadAblation = useCallback(
    async (split: "dev" | "golden", signal?: AbortSignal) => {
      setAblationState("loading");
      setAblationError(null);
      try {
        const payload = await fetchAblation(split, signal);
        if (!mountedRef.current) return;
        setAblation(payload);
        setAblationState(
          payload.available && payload.rows.length > 0 ? "ready" : "empty",
        );
      } catch (err) {
        if (
          !mountedRef.current ||
          (err instanceof DOMException && err.name === "AbortError")
        ) {
          return;
        }
        setAblation(null);
        setAblationState("error");
        setAblationError(errorText(err, `/ablation?split=${split}`));
      }
    },
    [],
  );

  const loadChaos = useCallback(async (signal?: AbortSignal) => {
    setChaosState("loading");
    setChaosError(null);
    try {
      const payload = await fetchChaosReport(signal);
      if (!mountedRef.current) return;
      setChaos(payload);
      setChaosState(payload.scenarios.length > 0 ? "ready" : "empty");
    } catch (err) {
      if (!mountedRef.current || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      setChaos(null);
      if (err instanceof ApiClientError && err.status === 404) {
        setChaosState("empty");
      } else {
        setChaosState("error");
        setChaosError(errorText(err, "/chaos"));
      }
    }
  }, []);

  const reloadAll = useCallback(async () => {
    setRefreshing(true);
    try {
      await Promise.allSettled([
        loadMedallion(),
        loadDeltaDiff(),
        loadQuarantineRecords(sourceFilter, ruleFilter),
        loadFeeds(),
        loadAblation(ablationSplit),
        loadChaos(),
        onReloadHealth ? Promise.resolve(onReloadHealth()) : Promise.resolve(),
      ]);
    } finally {
      if (mountedRef.current) {
        setRefreshing(false);
      }
    }
  }, [
    ablationSplit,
    loadAblation,
    loadChaos,
    loadDeltaDiff,
    loadFeeds,
    loadMedallion,
    loadQuarantineRecords,
    onReloadHealth,
    ruleFilter,
    sourceFilter,
  ]);

  // Initial parallel fetch across all real workbench API endpoints
  useEffect(() => {
    const controller = new AbortController();
    void loadMedallion(controller.signal);
    void loadDeltaDiff(controller.signal);
    void loadFeeds(controller.signal);
    void loadChaos(controller.signal);
    return () => controller.abort();
  }, [loadChaos, loadDeltaDiff, loadFeeds, loadMedallion]);

  // Reload quarantine slice when operator adjusts table/rule filter
  useEffect(() => {
    const controller = new AbortController();
    void loadQuarantineRecords(sourceFilter, ruleFilter, controller.signal);
    return () => controller.abort();
  }, [loadQuarantineRecords, ruleFilter, sourceFilter]);

  // Reload ablation artifact when switching dev/golden split
  useEffect(() => {
    const controller = new AbortController();
    void loadAblation(ablationSplit, controller.signal);
    return () => controller.abort();
  }, [ablationSplit, loadAblation]);

  const jumpToSection = useCallback((id: string) => {
    const target = document.getElementById(id);
    target?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, []);

  const overallQuarantineState: DataRegionState =
    deltaState === "ready"
      ? deltaDiff?.quarantine.available
        ? "ready"
        : "empty"
      : deltaState;

  return (
    <main
      id="forensics-workbench-slot"
      aria-label="Lakehouse and AgentOps Forensics Workbench"
      className="flex-1 flex flex-col bg-paper min-w-0"
    >
      {/* Workbench Header + Anchor Strip */}
      <header className="border-b border-rule bg-paper-2 sticky top-[var(--height-rail)] z-sticky">
        <div className="flex flex-wrap items-center justify-between gap-md px-md py-sm">
          <div>
            <h1 className="text-section font-medium text-ink">
              Lakehouse &amp; AgentOps Forensics
            </h1>
            <p className="text-xs text-muted mt-3xs">
              Medallion lineage, Delta _delta_log Time-Travel, Silver quarantine
              counterfactuals, public telemetry digests, MLflow 3 ablation, and
              Chaos resilience.
            </p>
          </div>
          <div className="flex items-center gap-xs">
            <span className="ct-measure text-xs text-muted hidden sm:inline">
              {getApiBaseUrl()}
            </span>
            <CtButton onClick={() => void reloadAll()} loading={refreshing}>
              Refresh all
            </CtButton>
          </div>
        </div>

        <nav
          aria-label="Workbench sections"
          className="flex items-center overflow-x-auto border-t border-rule"
        >
          {SECTION_LINKS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => jumpToSection(item.id)}
              className="px-md py-xs text-xs font-medium text-muted hover:text-ink hover:bg-paper border-r border-rule whitespace-nowrap cursor-pointer transition-colors duration-micro ease-ct-out"
            >
              {item.label}
            </button>
          ))}
        </nav>
      </header>

      <MedallionFlowStrip
        data={medallion}
        state={medallionState}
        errorMessage={medallionError}
        onRetry={() => void loadMedallion()}
        onJumpToQuarantine={() => jumpToSection("wb-quarantine")}
      />

      <DeltaTimeTravelInspector
        data={deltaDiff}
        state={deltaState}
        errorMessage={deltaError}
        onRetry={() => void loadDeltaDiff()}
      />

      <QuarantineForensicsPanel
        impact={deltaDiff?.quarantine ?? null}
        impactState={overallQuarantineState}
        impactError={deltaError}
        onRetryImpact={() => void loadDeltaDiff()}
        records={quarantineRecords}
        recordsState={quarantineState}
        recordsError={quarantineError}
        sourceFilter={sourceFilter}
        ruleFilter={ruleFilter}
        onSourceFilterChange={setSourceFilter}
        onRuleFilterChange={setRuleFilter}
        onRetryRecords={() =>
          void loadQuarantineRecords(sourceFilter, ruleFilter)
        }
      />

      <FeedsProvenanceMonitor
        data={feeds}
        state={feedsState}
        errorMessage={feedsError}
        onRetry={() => void loadFeeds()}
      />

      <AblationChartsPanel
        data={ablation}
        state={ablationState}
        errorMessage={ablationError}
        split={ablationSplit}
        onSplitChange={setAblationSplit}
        onRetry={() => void loadAblation(ablationSplit)}
      />

      <ChaosMatrixPanel
        data={chaos}
        state={chaosState}
        errorMessage={chaosError}
        onRetry={() => void loadChaos()}
      />
    </main>
  );
}
