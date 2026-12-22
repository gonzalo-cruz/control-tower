"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type * as maplibregl from "maplibre-gl";
import type { MapboxOverlay } from "@deck.gl/mapbox";
import type {
  CascadeCompareMode,
  ContradictionRecord,
  DataRegionState,
  NetworkTelemetryResponse,
  ParetoPointSummary,
  ScenarioId,
  StochasticEvent,
  StreamConnectionState,
} from "@/types/control-tower";
import { CtButton } from "@/components/ui/Primitives";
import { formatSignedEur } from "@/lib/pareto-chart";
import type { MapImpactPreview } from "@/lib/v2-surfaces";
import {
  TRIP_LOOP_LENGTH,
  prepareDeckScene,
  type DeckHoverInfo,
  type DeckLayerVisibility,
  type PreparedDeckScene,
} from "@/lib/deck-scene";
import type {
  buildDeckLayers as BuildDeckLayersFn,
  buildStaticDeckLayers as BuildStaticDeckLayersFn,
  DeckStaticLayerBundle,
  hasAnimatedDeckLayers as HasAnimatedDeckLayersFn,
} from "@/lib/deck-layers";

export interface IberianDeckOverlayProps {
  map: maplibregl.Map | null;
  telemetry: NetworkTelemetryResponse | null;
  telemetryState?: DataRegionState;
  telemetryError?: string | null;
  onRetryTelemetry?: () => void;
  selectedScenarioId: ScenarioId;
  disruptedNodeId: string;
  streamState: StreamConnectionState;
  activeBranchId: string;
  activePlan: ParetoPointSummary | null;
  contradictions: readonly ContradictionRecord[];
  activeBucketIndex?: number;
  cascadeMode?: CascadeCompareMode;
  v1BaselinePlan?: ParetoPointSummary | null;
  bannedNodeIds?: readonly string[];
  /** Live map impact preview driven by hovering a Watchdog Recommendation Card. */
  impactPreview?: MapImpactPreview | null;
  /** Active Crisis Mode stochastic events near current scrubber bucket. */
  activeSimEvents?: readonly StochasticEvent[];
  /** Node currently spotlighted by a crossed Crisis Mode event. */
  spotlightNodeId?: string | null;
}

const DEFAULT_VISIBILITY: DeckLayerVisibility = {
  trips: true,
  seaLanes: true,
  portQueues: true,
  stormOverlay: true,
  hubLabels: true,
  arcs: false,
  columns: true,
  dgt: true,
  ghostDiff: true,
};

const ANIMATION_UNITS_PER_SECOND = 18;

/**
 * WebGL Deck.gl overlay mounted onto IberianMapCanvas via MapboxOverlay.
 * Renders animated OSRM TripsLayer convoys, Counterfactual Ghost v1 dashed silver
 * spatial diff trails underneath live fork-N corridors, 3D Open-Meteo cabotage
 * ArcLayer, draining 3D inventory ColumnLayer + cliff rings, and SSE-reactive DGT
 * DATEX II pins at 60 fps with zero React re-renders per animation frame.
 */
export function IberianDeckOverlay({
  map,
  telemetry,
  telemetryState = "ready",
  telemetryError = null,
  onRetryTelemetry,
  selectedScenarioId,
  disruptedNodeId,
  streamState,
  activeBranchId,
  activePlan,
  contradictions,
  activeBucketIndex,
  cascadeMode,
  v1BaselinePlan,
  bannedNodeIds,
  impactPreview = null,
  activeSimEvents = [],
  spotlightNodeId = null,
}: IberianDeckOverlayProps) {
  const [visibility, setVisibility] = useState<DeckLayerVisibility>(DEFAULT_VISIBILITY);
  const [hoverInfo, setHoverInfo] = useState<DeckHoverInfo | null>(null);
  const [overlayReady, setOverlayReady] = useState(false);
  const [reducedMotion, setReducedMotion] = useState(false);

  const overlayRef = useRef<MapboxOverlay | null>(null);
  const buildLayersRef = useRef<typeof BuildDeckLayersFn | null>(null);
  const buildStaticRef = useRef<typeof BuildStaticDeckLayersFn | null>(null);
  const hasAnimatedRef = useRef<typeof HasAnimatedDeckLayersFn | null>(null);
  const staticBundleRef = useRef<DeckStaticLayerBundle | null>(null);
  const sceneRef = useRef<PreparedDeckScene | null>(null);
  const visibilityRef = useRef<DeckLayerVisibility>(visibility);
  const reducedMotionRef = useRef<boolean>(reducedMotion);
  const timeRef = useRef<number>(36);
  const fpsBadgeRef = useRef<HTMLSpanElement | null>(null);

  // Live subscription to OS / browser prefers-reduced-motion toggle
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReducedMotion(query.matches);
    sync();
    query.addEventListener("change", sync);
    return () => query.removeEventListener("change", sync);
  }, []);

  const preparedScene = useMemo(
    () =>
      prepareDeckScene({
        telemetry,
        selectedScenarioId,
        disruptedNodeId,
        streamState,
        activeBranchId,
        activePlan,
        contradictions,
        activeBucketIndex,
        cascadeMode,
        v1BaselinePlan,
        bannedNodeIds,
        previewImpactNodeId: impactPreview?.entityId ?? null,
        activeSimEvents,
        spotlightNodeId,
      }),
    [
      telemetry,
      selectedScenarioId,
      disruptedNodeId,
      streamState,
      activeBranchId,
      activePlan,
      contradictions,
      activeBucketIndex,
      cascadeMode,
      v1BaselinePlan,
      bannedNodeIds,
      impactPreview?.entityId,
      activeSimEvents,
      spotlightNodeId,
    ],
  );

  sceneRef.current = preparedScene;
  visibilityRef.current = visibility;
  reducedMotionRef.current = reducedMotion;

  const handleHover = useCallback((info: DeckHoverInfo | null) => {
    setHoverInfo(info);
  }, []);

  const handleHoverRef = useRef(handleHover);
  handleHoverRef.current = handleHover;

  // Mount MapboxOverlay cleanly onto MapLibre instance once map is loaded
  useEffect(() => {
    if (!map) {
      return;
    }
    let disposed = false;
    let mountedOverlay: MapboxOverlay | null = null;

    async function attachOverlay() {
      const [
        { MapboxOverlay: DeckMapboxOverlay },
        { buildDeckLayers, buildStaticDeckLayers, hasAnimatedDeckLayers },
      ] = await Promise.all([
        import("@deck.gl/mapbox"),
        import("@/lib/deck-layers"),
      ]);
      if (disposed || !map) {
        return;
      }
      buildLayersRef.current = buildDeckLayers;
      buildStaticRef.current = buildStaticDeckLayers;
      hasAnimatedRef.current = hasAnimatedDeckLayers;
      const overlay = new DeckMapboxOverlay({
        interleaved: false,
        layers: [],
      });
      mountedOverlay = overlay;
      overlayRef.current = overlay;
      map.addControl(overlay as unknown as maplibregl.IControl);
      setOverlayReady(true);

      if (sceneRef.current) {
        staticBundleRef.current = buildStaticDeckLayers(
          sceneRef.current,
          visibilityRef.current,
          (info) => handleHoverRef.current(info),
          reducedMotionRef.current,
        );
        overlay.setProps({
          layers: buildDeckLayers(
            sceneRef.current,
            visibilityRef.current,
            timeRef.current,
            (info) => handleHoverRef.current(info),
            {
              staticBundle: staticBundleRef.current,
              reducedMotion: reducedMotionRef.current,
            },
          ),
        });
      }
    }

    void attachOverlay();

    return () => {
      disposed = true;
      setOverlayReady(false);
      if (mountedOverlay) {
        try {
          map.removeControl(mountedOverlay as unknown as maplibregl.IControl);
        } catch {
          // Map may already be torn down on route switch
        }
        try {
          mountedOverlay.finalize();
        } catch {
          // Ignore double-finalize on strict mode remount
        }
      }
      overlayRef.current = null;
    };
  }, [map]);

  // Deduplicate MapLibre schematic corridors while Deck.gl real OSRM / 3D sea layers are visible
  useEffect(() => {
    if (!map || !overlayReady) {
      return;
    }
    const hideLand = Boolean(visibility.trips && (telemetry?.osrm_routes.length ?? 0) > 0);
    const hideSea = Boolean(visibility.arcs || visibility.seaLanes);
    try {
      if (map.getLayer("ct-land-corridors")) {
        map.setLayoutProperty(
          "ct-land-corridors",
          "visibility",
          hideLand ? "none" : "visible",
        );
      }
      if (map.getLayer("ct-sea-corridors")) {
        map.setLayoutProperty(
          "ct-sea-corridors",
          "visibility",
          hideSea ? "none" : "visible",
        );
      }
    } catch {
      // Ignore if style is still reloading
    }
    return () => {
      try {
        if (map.getLayer("ct-land-corridors")) {
          map.setLayoutProperty("ct-land-corridors", "visibility", "visible");
        }
        if (map.getLayer("ct-sea-corridors")) {
          map.setLayoutProperty("ct-sea-corridors", "visibility", "visible");
        }
      } catch {
        // Ignore on unmount
      }
    };
  }, [map, overlayReady, visibility.trips, visibility.arcs, visibility.seaLanes, telemetry]);

  // Rebuild cached static layers & push immediate refresh when scene, visibility, or reduced-motion updates
  useEffect(() => {
    const overlay = overlayRef.current;
    const buildLayers = buildLayersRef.current;
    const buildStatic = buildStaticRef.current;
    if (!overlay || !buildLayers || !buildStatic || !overlayReady) {
      return;
    }
    const nextBundle = buildStatic(
      preparedScene,
      visibility,
      (info) => handleHoverRef.current(info),
      reducedMotion,
    );
    staticBundleRef.current = nextBundle;
    overlay.setProps({
      layers: buildLayers(
        preparedScene,
        visibility,
        timeRef.current,
        (info) => handleHoverRef.current(info),
        { staticBundle: nextBundle, reducedMotion },
      ),
    });
  }, [preparedScene, visibility, overlayReady, reducedMotion]);

  // 60 fps WebGL clock loop (zero React setState calls per frame; reuses cached static layers;
  // idles automatically when reduced-motion is enabled or no animated layers are visible)
  useEffect(() => {
    if (!overlayReady || reducedMotion) {
      return;
    }
    const checkAnimated = hasAnimatedRef.current;
    if (checkAnimated && !checkAnimated(preparedScene, visibility)) {
      return;
    }

    let rafId = 0;
    let lastTs = performance.now();
    let fpsWindowStart = lastTs;
    let fpsFrames = 0;

    const tick = (now: number) => {
      const overlay = overlayRef.current;
      const buildLayers = buildLayersRef.current;
      const scene = sceneRef.current;
      const dtSec = Math.min(0.1, Math.max(0, (now - lastTs) / 1000));
      lastTs = now;
      fpsFrames += 1;
      if (now - fpsWindowStart >= 1000) {
        const measuredFps = Math.round((fpsFrames * 1000) / (now - fpsWindowStart));
        if (fpsBadgeRef.current) {
          fpsBadgeRef.current.textContent = `${measuredFps} fps`;
          fpsBadgeRef.current.dataset.fps = String(measuredFps);
        }
        fpsFrames = 0;
        fpsWindowStart = now;
      }

      if (overlay && buildLayers && scene && !document.hidden) {
        timeRef.current =
          (timeRef.current + dtSec * ANIMATION_UNITS_PER_SECOND) %
          TRIP_LOOP_LENGTH;
        overlay.setProps({
          layers: buildLayers(
            scene,
            visibilityRef.current,
            timeRef.current,
            (info) => handleHoverRef.current(info),
            {
              staticBundle: staticBundleRef.current,
              reducedMotion: false,
            },
          ),
        });
      }

      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
    };
  }, [overlayReady, reducedMotion, preparedScene, visibility]);

  const toggleLayer = (key: keyof DeckLayerVisibility) => {
    setVisibility((prev) => ({ ...prev, [key]: !(prev[key] ?? true) }));
  };

  const spatialDiff = preparedScene.spatialDiffSummary;
  const ghostDiffActive = Boolean(spatialDiff && visibility.ghostDiff !== false);

  return (
    <>
      {/* Top-right perimeter WebGL layer toggles (aligned beside 46 deg / Reset without overlap) */}
      <div
        role="group"
        aria-label="Deck.gl WebGL layers"
        data-reduced-motion={reducedMotion ? "true" : "false"}
        className="absolute top-sm right-[160px] z-[30] hidden md:flex items-stretch h-[34px] bg-paper border border-rule-2"
      >
        {(
          [
            { key: "trips", label: "Road", count: telemetry?.osrm_routes.length ?? 0 },
            { key: "seaLanes", label: "Sea", count: preparedScene.seaLaneTracks.length },
            { key: "portQueues", label: "Ports", count: preparedScene.portQueues.length },
            { key: "stormOverlay", label: "Storm", count: preparedScene.stormCells.length },
            { key: "columns", label: "Stock", count: preparedScene.columns.length },
            { key: "hubLabels", label: "TTB", count: preparedScene.hubLabels.length },
            { key: "dgt", label: "DGT", count: preparedScene.dgtPins.length },
            {
              key: "ghostDiff",
              label: "Diff",
              count: spatialDiff?.ghostCorridorCount ?? 0,
            },
          ] as const
        ).map((item, idx) => {
          const active = Boolean(visibility[item.key]);
          return (
            <button
              key={item.key}
              type="button"
              aria-pressed={active}
              onClick={() => toggleLayer(item.key)}
              className={`px-[6px] text-[11px] flex items-center gap-[4px] transition-colors duration-micro ease-ct-out cursor-pointer ${
                idx > 0 ? "border-l border-rule" : ""
              } ${
                active
                  ? "bg-paper-2 text-ink"
                  : "bg-transparent text-muted-2 hover:text-muted"
              }`}
            >
              <span>{item.label}</span>
              <span
                className={`ct-measure text-[10px] ${
                  item.key === "stormOverlay" && item.count > 0 && active
                    ? "text-error"
                    : item.key === "portQueues" && item.count > 0 && active
                      ? "text-warn"
                      : item.key === "ghostDiff" && item.count > 0 && active
                        ? "text-success"
                        : active
                          ? "text-accent-2"
                          : "text-muted-2"
                }`}
              >
                {item.count}
              </span>
            </button>
          );
        })}
        <span
          ref={fpsBadgeRef}
          data-testid="theatre-fps-meter"
          data-fps="60"
          className="hidden xl:inline-flex items-center px-[6px] border-l border-rule bg-paper-3 ct-measure text-[10px] text-success whitespace-nowrap"
          title="Live WebGL Deck.gl animation clock frame rate"
        >
          60 fps
        </span>
      </div>

      {/* Counterfactual Spatial Diff legend strip (visible only when comparing Ghost v1 vs live fork-N) */}
      {ghostDiffActive && spatialDiff ? (
        <div
          id="spatial-diff-legend"
          role="status"
          aria-live="polite"
          className="ct-ticks absolute top-[54px] right-sm z-[30] bg-paper border border-rule-2 px-sm py-xs flex flex-col gap-3xs min-w-[272px]"
        >
          <div className="flex items-center justify-between gap-md whitespace-nowrap">
            <span className="ct-measure text-[10px] tracking-[0.06em] uppercase text-ink">
              Spatial diff · v1 -&gt; {spatialDiff.activeBranchId}
            </span>
            {spatialDiff.bannedNodeIds.length > 0 ? (
              <span className="ct-measure text-[10px] font-medium text-error shrink-0">
                BAN {spatialDiff.bannedNodeIds.join(",")}
              </span>
            ) : null}
          </div>
          <div className="flex items-center justify-between gap-md pt-3xs border-t border-rule whitespace-nowrap">
            <span className="flex items-center gap-2xs text-[11px] text-ink-2">
              <span
                aria-hidden="true"
                className="inline-block w-4 border-t-2 border-dashed border-ink-2"
              />
              <span className="ct-measure">
                v1 ghost ({spatialDiff.removedCorridorCount} drop)
              </span>
            </span>
            <span className="flex items-center gap-2xs text-[11px] text-success">
              <span
                aria-hidden="true"
                className="inline-block w-4 border-t-2 border-solid border-success"
              />
              <span className="ct-measure">
                live ({spatialDiff.liveForkCorridorCount})
              </span>
            </span>
          </div>
        </div>
      ) : null}

      {/* Visible WebGL telemetry error / auth prompt with explicit Retry */}
      {telemetryState === "error" && !hoverInfo ? (
        <div
          role="alert"
          className="ct-ticks absolute bottom-[92px] left-md z-[30] bg-paper border border-error px-sm py-xs max-w-[360px] flex items-center justify-between gap-sm"
        >
          <div className="min-w-0">
            <p className="text-xs font-medium text-ink">
              Geospatial telemetry unavailable
            </p>
            <p className="ct-measure text-[11px] text-muted mt-3xs truncate">
              {telemetryError ?? "Unable to fetch /network/telemetry."}
            </p>
          </div>
          {onRetryTelemetry ? (
            <CtButton onClick={onRetryTelemetry} variant="default">
              Retry
            </CtButton>
          ) : null}
        </div>
      ) : null}

      {/* Proactive Recommendation Card hover impact preview strip */}
      {impactPreview && !hoverInfo ? (
        <div
          data-testid="map-impact-preview-banner"
          role="status"
          aria-live="polite"
          className="ct-ticks absolute bottom-[92px] left-md z-[32] bg-paper border border-success px-sm py-xs min-w-[272px] max-w-[360px] pointer-events-none"
        >
          <div className="flex items-center justify-between gap-sm">
            <span className="ct-measure text-[10px] font-medium uppercase tracking-[0.06em] text-success">
              Impact Preview · {impactPreview.entityId}
            </span>
            <span className="ct-measure text-[10px] text-muted">
              Cl. {impactPreview.clauseId}
            </span>
          </div>
          <p className="text-xs font-medium text-ink mt-3xs truncate">
            {impactPreview.title}
          </p>
          <div className="flex items-center justify-between gap-sm mt-xs pt-2xs border-t border-rule ct-measure text-xs">
            <span className="text-success font-medium">
              {formatSignedEur(-Math.abs(impactPreview.netRoiEur))} net ROI
            </span>
            <span className="text-ink-2 text-[11px]">
              Approve &amp; Fork -&gt; 0 SQL/RAG
            </span>
          </div>
        </div>
      ) : null}

      {/* Live Deck.gl WebGL feature inspection readout */}
      {hoverInfo ? (
        <div
          role="status"
          aria-live="polite"
          className="ct-ticks absolute bottom-[92px] left-md z-[30] bg-paper border border-rule-2 px-sm py-xs min-w-[238px] pointer-events-none"
        >
          <p className="ct-measure text-xs font-medium text-ink">
            {hoverInfo.title}
          </p>
          <p className="text-xs text-muted mt-3xs">{hoverInfo.subtitle}</p>
          <div className="flex items-center gap-md mt-xs pt-2xs border-t border-rule">
            {hoverInfo.metrics.map((metric) => {
              const toneClass =
                metric.tone === "error"
                  ? "text-error"
                  : metric.tone === "warn"
                    ? "text-warn"
                    : metric.tone === "success"
                      ? "text-success"
                      : metric.tone === "accent"
                        ? "text-accent-2"
                        : "text-ink-2";
              return (
                <div key={metric.label} className="flex flex-col">
                  <span className="text-[10px] text-muted-2">{metric.label}</span>
                  <span className={`ct-measure text-xs font-medium ${toneClass}`}>
                    {metric.value}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}
    </>
  );
}
