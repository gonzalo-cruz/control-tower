"use client";

import { useEffect, useRef, useState } from "react";
import type * as maplibregl from "maplibre-gl";
import type { ScenarioId } from "@/types/control-tower";
import {
  IBERIA_INITIAL_CAMERA,
  IBERIAN_CORRIDORS,
  IBERIAN_NODES,
  MAP_PAINT_TOKENS,
  MAP_STYLE_URL,
  SCENARIO_DISRUPTED_SEA,
  type IberianNodeFeature,
} from "@/lib/map-theme";

export interface IberianMapCanvasProps {
  selectedScenarioId: ScenarioId;
  disruptedNodeId: string;
  onMapReady?: (map: maplibregl.Map) => void;
  /** Force the deterministic 2D schematic fallback (CI / headless WebGL tests). */
  forceFallback?: boolean;
  /** Optional proactive Recommendation Card hovered by operator for live map impact preview. */
  impactPreview?: {
    entityId: string;
    title: string;
    clauseId: string;
    netRoiEur: number;
  } | null;
  /** Optional live Crisis Mode event spotlight target that eases the 2.5D camera to that hub. */
  focusTarget?: {
    nodeId: string;
    seq: number;
  } | null;
  /** Monotonic counter incremented by Demo Reset to restore default 2.5D Iberia framing. */
  cameraResetSeq?: number;
}

function buildNodesGeoJson(disruptedNodeId: string) {
  return {
    type: "FeatureCollection" as const,
    features: IBERIAN_NODES.map((node) => ({
      type: "Feature" as const,
      geometry: {
        type: "Point" as const,
        coordinates: [node.lon, node.lat],
      },
      properties: {
        id: node.id,
        city: node.city,
        role: node.role,
        disrupted: node.id === disruptedNodeId ? 1 : 0,
      },
    })),
  };
}

function buildCorridorsGeoJson(
  selectedScenarioId: ScenarioId,
  disruptedNodeId: string,
  focusNodeId: string | null,
) {
  const seaStorm = SCENARIO_DISRUPTED_SEA.has(selectedScenarioId);
  const highlightTarget = focusNodeId ?? disruptedNodeId;
  return {
    type: "FeatureCollection" as const,
    features: IBERIAN_CORRIDORS.map((corridor) => {
      const touchesTarget =
        corridor.source === highlightTarget ||
        corridor.target === highlightTarget;
      const fractured =
        corridor.mode === "SEA" &&
        seaStorm &&
        (corridor.id.includes("TERM-CAR") || corridor.id.includes("TERM-TAR"));

      return {
        type: "Feature" as const,
        geometry: {
          type: "LineString" as const,
          coordinates: corridor.coordinates,
        },
        properties: {
          id: corridor.id,
          mode: corridor.mode,
          active: touchesTarget ? 1 : 0,
          fractured: fractured ? 1 : 0,
        },
      };
    }),
  };
}

/**
 * 2.5D Iberian geospatial theatre powered by MapLibre GL JS (Carto Dark Matter GL
 * nolabels, zero API keys, 46 deg pitch) with interactive node inspection and
 * live `onMapReady` handle for WebGL overlay layers.
 */
export function IberianMapCanvas({
  selectedScenarioId,
  disruptedNodeId,
  onMapReady,
  forceFallback = false,
  impactPreview = null,
  focusTarget = null,
  cameraResetSeq = 0,
}: IberianMapCanvasProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const [mapFailed, setMapFailed] = useState(forceFallback);
  const [mapLoaded, setMapLoaded] = useState(false);
  const [hoveredNode, setHoveredNode] = useState<IberianNodeFeature | null>(null);

  useEffect(() => {
    if (forceFallback) {
      setMapFailed(true);
      return;
    }
    let disposed = false;
    let mapInstance: maplibregl.Map | null = null;

    async function mountMap() {
      if (!containerRef.current) {
        return;
      }
      try {
        const maplibre = await import("maplibre-gl");
        if (disposed || !containerRef.current) {
          return;
        }
        maplibre.setWorkerUrl("/maplibre-gl-worker.mjs");

        const map = new maplibre.Map({
          container: containerRef.current,
          style: MAP_STYLE_URL,
          center: IBERIA_INITIAL_CAMERA.center,
          zoom: IBERIA_INITIAL_CAMERA.zoom,
          pitch: IBERIA_INITIAL_CAMERA.pitch,
          bearing: IBERIA_INITIAL_CAMERA.bearing,
          minZoom: 4.2,
          maxZoom: 11,
          attributionControl: false,
          dragRotate: true,
          canvasContextAttributes: {
            antialias: true,
            preserveDrawingBuffer: true,
          },
        });

        mapInstance = map;
        mapRef.current = map;

        map.on("load", () => {
          if (disposed) {
            return;
          }

          map.addSource("ct-corridors", {
            type: "geojson",
            data: buildCorridorsGeoJson(selectedScenarioId, disruptedNodeId, null),
          });

          map.addSource("ct-nodes", {
            type: "geojson",
            data: buildNodesGeoJson(disruptedNodeId),
          });

          map.addLayer({
            id: "ct-land-corridors",
            type: "line",
            source: "ct-corridors",
            filter: ["==", ["get", "mode"], "LAND"],
            paint: {
              "line-color": [
                "case",
                ["==", ["get", "active"], 1],
                MAP_PAINT_TOKENS.landActive,
                MAP_PAINT_TOKENS.landBase,
              ],
              "line-width": ["case", ["==", ["get", "active"], 1], 2.5, 1.3],
              "line-opacity": 0.95,
            },
          });

          map.addLayer({
            id: "ct-sea-corridors",
            type: "line",
            source: "ct-corridors",
            filter: ["==", ["get", "mode"], "SEA"],
            paint: {
              "line-color": [
                "case",
                ["==", ["get", "fractured"], 1],
                MAP_PAINT_TOKENS.seaFractured,
                MAP_PAINT_TOKENS.seaBase,
              ],
              "line-width": ["case", ["==", ["get", "fractured"], 1], 2.8, 1.5],
              "line-dasharray": [4, 3],
            },
          });

          map.addLayer({
            id: "ct-node-alert-ring",
            type: "circle",
            source: "ct-nodes",
            filter: ["==", ["get", "disrupted"], 1],
            paint: {
              "circle-radius": 22,
              "circle-color": MAP_PAINT_TOKENS.disruptedHalo,
              "circle-stroke-color": MAP_PAINT_TOKENS.disruptedFill,
              "circle-stroke-width": 1.5,
            },
          });

          map.addLayer({
            id: "ct-node-markers",
            type: "circle",
            source: "ct-nodes",
            paint: {
              "circle-radius": [
                "case",
                ["==", ["get", "disrupted"], 1],
                7,
                ["==", ["get", "role"], "hub"],
                6,
                5,
              ],
              "circle-color": [
                "case",
                ["==", ["get", "disrupted"], 1],
                MAP_PAINT_TOKENS.disruptedFill,
                ["==", ["get", "role"], "hub"],
                MAP_PAINT_TOKENS.hubFill,
                MAP_PAINT_TOKENS.terminalFill,
              ],
              "circle-stroke-color": MAP_PAINT_TOKENS.haloStroke,
              "circle-stroke-width": 2,
            },
          });

          map.addLayer({
            id: "ct-node-labels",
            type: "symbol",
            source: "ct-nodes",
            layout: {
              "text-field": ["concat", ["get", "id"], "\n", ["get", "city"]],
              "text-font": ["Open Sans Regular", "Arial Unicode MS Regular"],
              "text-size": 11,
              "text-offset": [0, 1.95],
              "text-anchor": "top",
              "text-allow-overlap": true,
            },
            paint: {
              "text-color": [
                "case",
                ["==", ["get", "disrupted"], 1],
                MAP_PAINT_TOKENS.labelDisrupted,
                MAP_PAINT_TOKENS.labelInk,
              ],
              "text-halo-color": MAP_PAINT_TOKENS.haloStroke,
              "text-halo-width": 2.2,
            },
          });

          map.on("mouseenter", "ct-node-markers", (event) => {
            map.getCanvas().style.cursor = "pointer";
            const feat = event.features?.[0];
            const id = feat?.properties?.id;
            const found = IBERIAN_NODES.find((n) => n.id === id) ?? null;
            setHoveredNode(found);
          });

          map.on("mouseleave", "ct-node-markers", () => {
            map.getCanvas().style.cursor = "";
            setHoveredNode(null);
          });

          setMapLoaded(true);
          onMapReady?.(map);
        });
      } catch {
        if (!disposed) {
          setMapFailed(true);
        }
      }
    }

    void mountMap();

    return () => {
      disposed = true;
      mapInstance?.remove();
      mapRef.current = null;
    };
    // Initial mount creates the WebGL context once; reactive updates mutate GeoJSON sources below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoaded) {
      return;
    }
    const corridorSource = map.getSource("ct-corridors") as
      | maplibregl.GeoJSONSource
      | undefined;
    const nodeSource = map.getSource("ct-nodes") as
      | maplibregl.GeoJSONSource
      | undefined;

    corridorSource?.setData(
      buildCorridorsGeoJson(
        selectedScenarioId,
        disruptedNodeId,
        hoveredNode?.id ?? focusTarget?.nodeId ?? null,
      ),
    );
    nodeSource?.setData(buildNodesGeoJson(disruptedNodeId));
  }, [selectedScenarioId, disruptedNodeId, hoveredNode, focusTarget?.nodeId, mapLoaded]);

  // Fly/spotlight to affected Iberian hub when Crisis Mode scrubber crosses an event
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoaded || !focusTarget) {
      return;
    }
    const node = IBERIAN_NODES.find((item) => item.id === focusTarget.nodeId);
    if (!node) {
      return;
    }
    const reducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    map.easeTo({
      center: [node.lon, node.lat],
      zoom: 6.35,
      pitch: 48,
      bearing: IBERIA_INITIAL_CAMERA.bearing,
      duration: reducedMotion ? 0 : 420,
    });
  }, [focusTarget, mapLoaded]);

  // Restore full ES+PT 18-hub framing on Demo Reset
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoaded || cameraResetSeq === 0) {
      return;
    }
    const reducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    map.easeTo({
      center: IBERIA_INITIAL_CAMERA.center,
      zoom: IBERIA_INITIAL_CAMERA.zoom,
      pitch: IBERIA_INITIAL_CAMERA.pitch,
      bearing: IBERIA_INITIAL_CAMERA.bearing,
      duration: reducedMotion ? 0 : 360,
    });
  }, [cameraResetSeq, mapLoaded]);

  const resetCamera = () => {
    const reducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    mapRef.current?.easeTo({
      center: IBERIA_INITIAL_CAMERA.center,
      zoom: IBERIA_INITIAL_CAMERA.zoom,
      pitch: IBERIA_INITIAL_CAMERA.pitch,
      bearing: IBERIA_INITIAL_CAMERA.bearing,
      duration: reducedMotion ? 0 : 380,
    });
  };

  if (mapFailed) {
    return (
      <div className="absolute inset-0 bg-paper-3 flex items-center justify-center p-lg">
        <svg
          viewBox="0 0 800 540"
          className="w-full h-full max-w-[780px] max-h-[520px]"
          role="img"
          aria-label="Iberian Peninsula schematic network fallback"
        >
          <path
            d="M 175 110 L 345 102 L 490 132 L 628 158 L 656 205 L 580 285 L 545 362 L 478 418 L 352 460 L 258 430 L 185 408 L 155 340 L 146 238 Z"
            fill="var(--color-paper-2)"
            stroke="var(--color-rule-2)"
            strokeWidth="1.2"
          />
          {IBERIAN_NODES.map((node) => {
            const x = ((node.lon + 10) / 13.5) * 640 + 80;
            const y = ((44.2 - node.lat) / 8.5) * 420 + 60;
            const isDisrupted = node.id === disruptedNodeId;
            const isPreviewTarget =
              impactPreview !== null && node.id === impactPreview.entityId;
            return (
              <g key={node.id}>
                {isPreviewTarget ? (
                  <circle
                    cx={x}
                    cy={y}
                    r={18}
                    fill="var(--color-success-soft)"
                    stroke="var(--color-success)"
                    strokeWidth="2"
                    strokeDasharray="4 2"
                  />
                ) : null}
                <circle
                  cx={x}
                  cy={y}
                  r={isDisrupted ? 8 : isPreviewTarget ? 7 : 4.5}
                  fill={
                    isPreviewTarget
                      ? "var(--color-success)"
                      : isDisrupted
                        ? "var(--color-error)"
                        : node.role === "hub"
                          ? "var(--color-accent-2)"
                          : "var(--color-ink)"
                  }
                />
                <text
                  x={x + 9}
                  y={y + 4}
                  fill={
                    isPreviewTarget
                      ? "var(--color-success)"
                      : "var(--color-ink-2)"
                  }
                  fontSize="11"
                  fontFamily="var(--font-outlier)"
                >
                  {node.id}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
    );
  }

  return (
    <div className="absolute inset-0 z-0 isolate bg-paper-3">
      <div
        ref={containerRef}
        className="w-full h-full"
        aria-label="2.5D Iberian Peninsula geospatial map"
      />

      {/* Top-right perimeter camera control */}
      <div className="absolute top-sm right-sm z-[20] flex items-center gap-xs">
        <button
          type="button"
          onClick={resetCamera}
          className="ct-btn bg-paper/85 text-xs ct-measure"
          aria-label="Reset 2.5D Iberia camera angle"
        >
          46 deg / Reset
        </button>
      </div>

      {/* Live node hover readout (appears only when inspecting a node) */}
      {hoveredNode ? (
        <div className="ct-ticks absolute bottom-[92px] left-md z-[25] bg-paper/92 border border-rule px-sm py-xs pointer-events-none">
          <div className="flex items-center gap-sm">
            <span className="ct-measure text-xs font-medium text-ink">
              {hoveredNode.id}
            </span>
            <span className="text-xs text-muted capitalize">
              {hoveredNode.role}
            </span>
          </div>
          <p className="text-xs text-ink-2 mt-3xs">{hoveredNode.city}</p>
          <p className="ct-measure text-[11px] text-muted mt-3xs">
            {hoveredNode.lat.toFixed(3)} N, {Math.abs(hoveredNode.lon).toFixed(3)}{" "}
            {hoveredNode.lon < 0 ? "W" : "E"}
          </p>
        </div>
      ) : null}

      <div className="pointer-events-none absolute bottom-[84px] right-sm z-[10]">
        <span className="ct-measure text-[10px] text-muted-2">
          Carto Dark GL / OpenStreetMap
        </span>
      </div>
    </div>
  );
}
