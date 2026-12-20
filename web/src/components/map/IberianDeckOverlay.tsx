"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type * as maplibregl from "maplibre-gl";
import type { MapboxOverlay } from "@deck.gl/mapbox";
import type {
  ContradictionRecord,
  DataRegionState,
  NetworkTelemetryResponse,
  ParetoPointSummary,
  ScenarioId,
  StreamConnectionState,
} from "@/types/control-tower";
import { CtButton } from "@/components/ui/Primitives";
import {
  TRIP_LOOP_LENGTH,
  prepareDeckScene,
  type DeckHoverInfo,
  type DeckLayerVisibility,
  type PreparedDeckScene,
} from "@/lib/deck-scene";
import type { buildDeckLayers as BuildDeckLayersFn } from "@/lib/deck-layers";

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
}

const DEFAULT_VISIBILITY: DeckLayerVisibility = {
  trips: true,
  arcs: true,
  columns: true,
  dgt: true,
};

const ANIMATION_UNITS_PER_SECOND = 18;

/**
 * WebGL Deck.gl overlay mounted onto IberianMapCanvas via MapboxOverlay.
 * Renders animated OSRM TripsLayer convoys, 3D Open-Meteo cabotage ArcLayer,
 * extruded 3D inventory ColumnLayer, and SSE-reactive DGT DATEX II pins at 60 fps
 * with zero React re-renders per animation frame.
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
}: IberianDeckOverlayProps) {
  const [visibility, setVisibility] = useState<DeckLayerVisibility>(DEFAULT_VISIBILITY);
  const [hoverInfo, setHoverInfo] = useState<DeckHoverInfo | null>(null);
  const [overlayReady, setOverlayReady] = useState(false);

  const overlayRef = useRef<MapboxOverlay | null>(null);
  const buildLayersRef = useRef<typeof BuildDeckLayersFn | null>(null);
  const sceneRef = useRef<PreparedDeckScene | null>(null);
  const visibilityRef = useRef<DeckLayerVisibility>(visibility);
  const timeRef = useRef<number>(36);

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
    ],
  );

  sceneRef.current = preparedScene;
  visibilityRef.current = visibility;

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
      const [{ MapboxOverlay: DeckMapboxOverlay }, { buildDeckLayers }] =
        await Promise.all([
          import("@deck.gl/mapbox"),
          import("@/lib/deck-layers"),
        ]);
      if (disposed || !map) {
        return;
      }
      buildLayersRef.current = buildDeckLayers;
      const overlay = new DeckMapboxOverlay({
        interleaved: false,
        layers: [],
      });
      mountedOverlay = overlay;
      overlayRef.current = overlay;
      map.addControl(overlay as unknown as maplibregl.IControl);
      setOverlayReady(true);

      if (sceneRef.current) {
        overlay.setProps({
          layers: buildDeckLayers(
            sceneRef.current,
            visibilityRef.current,
            timeRef.current,
            (info) => handleHoverRef.current(info),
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
    const hideSea = Boolean(visibility.arcs);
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
  }, [map, overlayReady, visibility.trips, visibility.arcs, telemetry]);

  // Push immediate layer refresh whenever prepared scene or layer visibility updates
  useEffect(() => {
    const overlay = overlayRef.current;
    const buildLayers = buildLayersRef.current;
    if (!overlay || !buildLayers || !overlayReady) {
      return;
    }
    overlay.setProps({
      layers: buildLayers(
        preparedScene,
        visibility,
        timeRef.current,
        (info) => handleHoverRef.current(info),
      ),
    });
  }, [preparedScene, visibility, overlayReady]);

  // 60 fps WebGL clock loop (zero React setState calls per frame; honors prefers-reduced-motion)
  useEffect(() => {
    if (!overlayReady) {
      return;
    }
    const reducedMotionQuery =
      typeof window !== "undefined" && typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-reduced-motion: reduce)")
        : null;

    if (reducedMotionQuery?.matches) {
      return;
    }

    let rafId = 0;
    let lastTs = performance.now();

    const tick = (now: number) => {
      const overlay = overlayRef.current;
      const buildLayers = buildLayersRef.current;
      const scene = sceneRef.current;
      const dtSec = Math.min(0.1, Math.max(0, (now - lastTs) / 1000));
      lastTs = now;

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
          ),
        });
      }

      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
    };
  }, [overlayReady]);

  const toggleLayer = (key: keyof DeckLayerVisibility) => {
    setVisibility((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  return (
    <>
      {/* Top-right perimeter WebGL layer toggles (aligned beside 46 deg / Reset without overlap) */}
      <div
        role="group"
        aria-label="Deck.gl WebGL layers"
        className="absolute top-sm right-[160px] z-[20] hidden md:flex items-stretch h-[34px] bg-paper/90 border border-rule-2"
      >
        {(
          [
            { key: "trips", label: "Trips", count: telemetry?.osrm_routes.length ?? 0 },
            { key: "arcs", label: "Arcs", count: preparedScene.stormFracturedCount },
            { key: "columns", label: "Stock", count: preparedScene.columns.length },
            { key: "dgt", label: "DGT", count: preparedScene.dgtPins.length },
          ] as const
        ).map((item, idx) => {
          const active = visibility[item.key];
          return (
            <button
              key={item.key}
              type="button"
              aria-pressed={active}
              onClick={() => toggleLayer(item.key)}
              className={`px-xs text-xs flex items-center gap-2xs transition-colors duration-micro ease-ct-out cursor-pointer ${
                idx > 0 ? "border-l border-rule" : ""
              } ${
                active
                  ? "bg-paper-2 text-ink"
                  : "bg-transparent text-muted-2 hover:text-muted"
              }`}
            >
              <span>{item.label}</span>
              <span
                className={`ct-measure text-[11px] ${
                  item.key === "arcs" && item.count > 0 && active
                    ? "text-error"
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
      </div>

      {/* Visible WebGL telemetry error / auth prompt with explicit Retry */}
      {telemetryState === "error" && !hoverInfo ? (
        <div
          role="alert"
          className="ct-ticks absolute bottom-[52px] left-md z-[26] bg-paper/94 border border-error px-sm py-xs max-w-[360px] flex items-center justify-between gap-sm"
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

      {/* Live Deck.gl WebGL feature inspection readout */}
      {hoverInfo ? (
        <div
          role="status"
          aria-live="polite"
          className="ct-ticks absolute bottom-[52px] left-md z-[26] bg-paper/94 border border-rule-2 px-sm py-xs min-w-[238px] pointer-events-none"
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
