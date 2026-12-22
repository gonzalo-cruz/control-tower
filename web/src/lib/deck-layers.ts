import type { Layer } from "@deck.gl/core";
import {
  ArcLayer,
  ColumnLayer,
  PathLayer,
  ScatterplotLayer,
  TextLayer,
} from "@deck.gl/layers";
import { TripsLayer } from "@deck.gl/geo-layers";
import { DECK_COLOR_TOKENS } from "@/lib/map-theme";
import {
  TRIP_TRAIL_LENGTH,
  type CliffBeaconDatum,
  type ConvoyTripDatum,
  type DeckHoverInfo,
  type DeckLayerVisibility,
  type DgtPinDatum,
  type GhostTrailSegmentDatum,
  type HubLabelDatum,
  type InventoryColumnDatum,
  type OsrmTrackDatum,
  type PortQueueDatum,
  type PreparedDeckScene,
  type SeaArcDatum,
  type SeaConvoyTripDatum,
  type SeaLaneTrackDatum,
  type StormOverlayDatum,
} from "@/lib/deck-scene";

export interface DeckStaticLayerBundle {
  osrmTracks: Layer | null;
  seaLaneTracks: Layer | null;
  ghostTrails: Layer | null;
  stormOverlay: Layer | null;
  portQueues: Layer | null;
  calmSeaArcs: Layer | null;
  columns: Layer | null;
  hubLabels: Layer | null;
  dgtPins: Layer | null;
}

export interface BuildDeckLayersOptions {
  staticBundle?: DeckStaticLayerBundle | null;
  reducedMotion?: boolean;
}

/**
 * Returns true only when at least one time-varying WebGL layer is visible and has
 * active data, allowing IberianDeckOverlay to idle its rAF clock at 0% CPU otherwise.
 */
export function hasAnimatedDeckLayers(
  scene: PreparedDeckScene,
  visibility: DeckLayerVisibility,
): boolean {
  if (visibility.trips && scene.trips.length > 0) {
    return true;
  }
  if (visibility.seaLanes && scene.seaLaneTrips.length > 0) {
    return true;
  }
  if (visibility.arcs && scene.stormFracturedCount > 0 && scene.seaArcs.length > 0) {
    return true;
  }
  if (visibility.columns && scene.cliffBeacons.length > 0) {
    return true;
  }
  if (visibility.dgt && scene.dgtPulsePins.length > 0) {
    return true;
  }
  return false;
}

/**
 * Build and cache static Deck.gl layers keyed on (scene, visibility, reducedMotion).
 * Reusing these instances across 60 fps rAF ticks avoids re-diffing extruded 3D columns,
 * OSRM tracks, ghost trails, and DGT pins on every animation frame.
 */
export function buildStaticDeckLayers(
  scene: PreparedDeckScene,
  visibility: DeckLayerVisibility,
  onHover: (info: DeckHoverInfo | null) => void,
  reducedMotion = false,
): DeckStaticLayerBundle {
  const showGhostDiff = visibility.ghostDiff !== false;

  const osrmTracks =
    visibility.trips && scene.tracks.length > 0
      ? new PathLayer<OsrmTrackDatum>({
          id: "ct-deck-osrm-tracks",
          data: scene.tracks,
          getPath: (d) => d.path,
          getColor: (d) =>
            d.disrupted
              ? DECK_COLOR_TOKENS.osrmTrackDisrupted!
              : d.forkHighlight
                ? DECK_COLOR_TOKENS.osrmTrackForkActive!
                : d.active
                  ? DECK_COLOR_TOKENS.osrmTrackActive!
                  : DECK_COLOR_TOKENS.osrmTrackBase!,
          getWidth: (d) => (d.forkHighlight ? 3.2 : d.active ? 2.2 : 1.2),
          widthUnits: "pixels",
          widthMinPixels: 1,
          capRounded: true,
          jointRounded: true,
          pickable: false,
        })
      : null;

  const ghostTrails =
    showGhostDiff && scene.ghostTrails.length > 0
      ? new PathLayer<GhostTrailSegmentDatum>({
          id: "ct-deck-ghost-v1-trails",
          data: scene.ghostTrails,
          getPath: (d) => d.path,
          getColor: (d) =>
            d.removedInFork
              ? DECK_COLOR_TOKENS.ghostV1TrailRemoved!
              : DECK_COLOR_TOKENS.ghostV1Trail!,
          getWidth: (d) => (d.removedInFork ? 3.2 : 1.8),
          widthUnits: "pixels",
          widthMinPixels: 1.5,
          capRounded: false,
          jointRounded: false,
          pickable: true,
          onHover: ({ object }) => {
            if (!object) {
              onHover(null);
              return;
            }
            onHover({
              kind: "ghost_trail",
              title: `GHOST v1 · ${object.sourceNodeId} -> ${object.targetNodeId}`,
              subtitle: object.removedInFork
                ? `Superseded / bypassed in ${scene.spatialDiffSummary?.activeBranchId ?? "fork"}`
                : `Shared corridor (${object.corridor})`,
              metrics: [
                {
                  label: "v1 flow",
                  value: object.v1Tonnes > 0 ? `${object.v1Tonnes} t` : "Baseline",
                },
                {
                  label: "Fork flow",
                  value:
                    object.forkTonnes > 0 ? `${object.forkTonnes} t` : "0 t (BYPASSED)",
                  tone: object.removedInFork ? "warn" : "success",
                },
                {
                  label: "Corridor",
                  value: object.corridor,
                },
              ],
            });
          },
        })
      : null;

  const calmSeaArcs =
    visibility.arcs && scene.seaArcs.length > 0 && scene.stormFracturedCount === 0
      ? new ArcLayer<SeaArcDatum>({
          id: "ct-deck-sea-cabotage-arcs",
          data: scene.seaArcs,
          getSourcePosition: (d) => d.sourcePosition,
          getTargetPosition: (d) => d.targetPosition,
          getSourceColor: (d) => d.sourceColor,
          getTargetColor: (d) => d.targetColor,
          getWidth: (d) => d.width,
          getHeight: (d) => d.height,
          getTilt: (d) => d.tilt,
          widthUnits: "pixels",
          widthMinPixels: 1.5,
          pickable: true,
          onHover: ({ object }) => {
            if (!object) {
              onHover(null);
              return;
            }
            onHover({
              kind: "sea_arc",
              title: object.label,
              subtitle: `${object.basin} 3D Sea Cabotage`,
              metrics: [
                {
                  label: "Status",
                  value: object.fractured ? "FRACTURED" : "OPERATIONAL",
                  tone: object.fractured ? "error" : "accent",
                },
                {
                  label: "Wave",
                  value:
                    object.waveHeightM !== null
                      ? `${object.waveHeightM.toFixed(2)} m`
                      : "—",
                  tone: object.fractured
                    ? "error"
                    : object.elevatedSwell
                      ? "warn"
                      : "default",
                },
                {
                  label: "Gust",
                  value:
                    object.windGustsKmh !== null
                      ? `${object.windGustsKmh.toFixed(1)} km/h`
                      : "—",
                },
              ],
            });
          },
        })
      : null;

  const columns =
    visibility.columns && scene.columns.length > 0
      ? new ColumnLayer<InventoryColumnDatum>({
          id: "ct-deck-inventory-columns",
          data: scene.columns,
          diskResolution: 8,
          radius: 10500,
          extruded: true,
          elevationScale: 0.92,
          coverage: 0.94,
          wireframe: false,
          material: {
            ambient: 0.62,
            diffuse: 0.55,
            shininess: 24,
          },
          getPosition: (d) => d.position,
          getElevation: (d) => d.elevationMeters,
          getFillColor: (d) => d.color,
          getLineColor: DECK_COLOR_TOKENS.columnStroke!,
          stroked: true,
          lineWidthMinPixels: 1,
          pickable: true,
          transitions: reducedMotion
            ? undefined
            : {
                getElevation: 160,
                getFillColor: 160,
              },
          onHover: ({ object }) => {
            if (!object) {
              onHover(null);
              return;
            }
            onHover({
              kind: "inventory",
              title: `${object.nodeId} · ${object.city}`,
              subtitle: `${object.sourceLabel} @ T+${object.bucketHours}h`,
              metrics: [
                {
                  label: "Stock",
                  value: object.banned
                    ? "BANNED"
                    : object.depleted
                      ? "0.0 t · CLIFF"
                      : `${object.tonnes.toFixed(1)} t`,
                  tone:
                    object.disrupted || object.depleted
                      ? "error"
                      : object.banned || object.fillRatio < 0.44
                        ? "warn"
                        : "accent",
                },
                {
                  label: "Fill",
                  value: `${Math.round(object.fillRatio * 100)}%`,
                },
                {
                  label: "Cap",
                  value: `${object.capacityTonnes} t`,
                },
              ],
            });
          },
        })
      : null;

  const dgtPins =
    visibility.dgt && scene.dgtPins.length > 0
      ? new ScatterplotLayer<DgtPinDatum>({
          id: "ct-deck-dgt-pins",
          data: scene.dgtPins,
          getPosition: (d) => d.position,
          getRadius: (d) => d.radiusMeters,
          getFillColor: (d) => d.color,
          getLineColor: DECK_COLOR_TOKENS.dgtStroke!,
          stroked: true,
          filled: true,
          lineWidthMinPixels: 1.2,
          radiusMinPixels: 2.5,
          radiusMaxPixels: 6.5,
          pickable: true,
          onHover: ({ object }) => {
            if (!object) {
              onHover(null);
              return;
            }
            const { pin } = object;
            onHover({
              kind: "dgt_pin",
              title: `DGT ${pin.road_name} (${pin.alert_level})`,
              subtitle: `${pin.corridor_id}${pin.province ? ` · ${pin.province}` : ""}`,
              metrics: [
                {
                  label: "Closure",
                  value: pin.is_full_closure
                    ? "FULL"
                    : pin.is_closure
                      ? "PARTIAL"
                      : "ALERT",
                  tone: pin.is_full_closure
                    ? "error"
                    : pin.is_closure
                      ? "warn"
                      : "default",
                },
                {
                  label: "FM 11.3",
                  value: pin.force_majeure_eligible ? "ELIGIBLE" : "NO",
                  tone: pin.force_majeure_eligible ? "error" : "default",
                },
                {
                  label: "SHA",
                  value: pin.telemetry_sha256.slice(0, 8),
                },
              ],
            });
          },
        })
      : null;

  const seaLaneTracks =
    visibility.seaLanes && scene.seaLaneTracks.length > 0
      ? new PathLayer<SeaLaneTrackDatum>({
          id: "ct-deck-sea-lane-tracks",
          data: scene.seaLaneTracks,
          getPath: (d) => d.path,
          getColor: (d) =>
            d.stormFractured
              ? DECK_COLOR_TOKENS.seaLaneTrackStorm!
              : d.elevatedSwell
                ? DECK_COLOR_TOKENS.seaLaneTrackWarn!
                : DECK_COLOR_TOKENS.seaLaneTrackCalm!,
          getWidth: (d) => (d.stormFractured ? 2.6 : d.elevatedSwell ? 2.1 : 1.5),
          widthUnits: "pixels",
          widthMinPixels: 1,
          capRounded: true,
          jointRounded: true,
          pickable: false,
        })
      : null;

  const stormOverlay =
    visibility.stormOverlay && scene.stormCells.length > 0
      ? new ScatterplotLayer<StormOverlayDatum>({
          id: "ct-deck-storm-overlay",
          data: scene.stormCells,
          getPosition: (d) => d.position,
          getRadius: (d) => d.radiusMeters,
          getFillColor: (d) => d.fillColor,
          getLineColor: (d) => d.strokeColor,
          stroked: true,
          filled: true,
          lineWidthMinPixels: 1.4,
          radiusMinPixels: 14,
          radiusMaxPixels: 64,
          pickable: true,
          onHover: ({ object }) => {
            if (!object) {
              onHover(null);
              return;
            }
            onHover({
              kind: "storm_cell",
              title: `${object.isStorm ? "MARINE STORM" : "HIGH SWELL"} · ${object.city}`,
              subtitle: `${object.basin} Open-Meteo Marine overlay`,
              metrics: [
                {
                  label: "Wave",
                  value: `${object.waveHeightM.toFixed(1)} m`,
                  tone: object.isStorm ? "error" : "warn",
                },
                {
                  label: "Gusts",
                  value: `${object.windGustsKmh} km/h`,
                  tone: object.windGustsKmh >= 85 ? "error" : "warn",
                },
                {
                  label: "Port",
                  value: object.nodeId,
                },
              ],
            });
          },
        })
      : null;

  const portQueues =
    visibility.portQueues && scene.portQueues.length > 0
      ? new ScatterplotLayer<PortQueueDatum>({
          id: "ct-deck-port-queues",
          data: scene.portQueues,
          getPosition: (d) => d.position,
          getRadius: (d) => d.radiusMeters,
          getFillColor: (d) => d.color,
          getLineColor: DECK_COLOR_TOKENS.dgtStroke!,
          stroked: true,
          filled: true,
          lineWidthMinPixels: 1.5,
          radiusMinPixels: 4.5,
          radiusMaxPixels: 14,
          pickable: true,
          onHover: ({ object }) => {
            if (!object) {
              onHover(null);
              return;
            }
            onHover({
              kind: "port_queue",
              title: `PORT QUEUE · ${object.city} (${object.country})`,
              subtitle: object.cause,
              metrics: [
                {
                  label: "Vessels",
                  value: `${object.vesselsWaiting} queued`,
                  tone:
                    object.severity === "critical"
                      ? "error"
                      : object.severity === "congested"
                        ? "warn"
                        : "accent",
                },
                {
                  label: "Avg wait",
                  value: `${object.avgWaitHours.toFixed(1)} h`,
                },
                {
                  label: "Port",
                  value: object.nodeId,
                },
              ],
            });
          },
        })
      : null;

  const hubLabels =
    visibility.hubLabels && scene.hubLabels.length > 0
      ? new TextLayer<HubLabelDatum>({
          id: "ct-deck-hub-ttb-labels",
          data: scene.hubLabels,
          getPosition: (d) => d.position,
          getText: (d) => d.text,
          getColor: (d) => d.color,
          getSize: (d) => (d.priority >= 3 ? 11.5 : 10.5),
          sizeUnits: "pixels",
          fontFamily: "JetBrains Mono, ui-monospace, monospace",
          fontWeight: 600,
          background: true,
          getBackgroundColor: DECK_COLOR_TOKENS.labelBg!,
          backgroundPadding: [4, 2, 4, 2],
          getTextAnchor: "middle",
          getAlignmentBaseline: "bottom",
          billboard: true,
          pickable: false,
        })
      : null;

  return {
    osrmTracks,
    seaLaneTracks,
    ghostTrails,
    stormOverlay,
    portQueues,
    calmSeaArcs,
    columns,
    hubLabels,
    dgtPins,
  };
}

/**
 * Construct the Deck.gl layer stack for the current animation frame `currentTime`.
 * Dynamically imported client-only by IberianDeckOverlay so SSR stays zero-WebGL.
 *
 * Accepts an optional cached `staticBundle` so 60 fps rAF ticks reuse static
 * tracks, ghost trails, 3D stock columns, and DGT pin layers without re-allocating
 * GPU buffers every frame.
 */
export function buildDeckLayers(
  scene: PreparedDeckScene,
  visibility: DeckLayerVisibility,
  currentTime: number,
  onHover: (info: DeckHoverInfo | null) => void,
  options?: BuildDeckLayersOptions,
): Layer[] {
  const layers: Layer[] = [];
  const reducedMotion = Boolean(options?.reducedMotion);
  const bundle =
    options?.staticBundle ??
    buildStaticDeckLayers(scene, visibility, onHover, reducedMotion);
  const pulsePhase = reducedMotion ? 0.35 : (currentTime % 45) / 45;
  const stormWave = reducedMotion
    ? 0.5
    : 0.5 + 0.5 * Math.sin((currentTime / 14) * Math.PI * 2);

  if (bundle.stormOverlay) {
    layers.push(bundle.stormOverlay);
  }

  if (bundle.seaLaneTracks) {
    layers.push(bundle.seaLaneTracks);
  }

  if (visibility.seaLanes && scene.seaLaneTrips.length > 0) {
    layers.push(
      new TripsLayer<SeaConvoyTripDatum>({
        id: "ct-deck-sea-lane-trips",
        data: scene.seaLaneTrips,
        getPath: (d) => d.path,
        getTimestamps: (d) => d.timestamps,
        getColor: (d) =>
          d.stormFractured
            ? DECK_COLOR_TOKENS.seaTripStorm!
            : d.elevatedSwell
              ? DECK_COLOR_TOKENS.seaTripWarn!
              : DECK_COLOR_TOKENS.seaTripCalm!,
        currentTime,
        trailLength: 32,
        fadeTrail: true,
        widthUnits: "pixels",
        getWidth: (d) => (d.stormFractured ? 4.2 : 3.8),
        widthMinPixels: 2.5,
        capRounded: true,
        jointRounded: true,
        pickable: true,
        onHover: ({ object }) => {
          if (!object) {
            onHover(null);
            return;
          }
          onHover({
            kind: "sea_convoy",
            title: `SEA CONVOY · ${object.sourceNodeId} -> ${object.targetNodeId}`,
            subtitle: `${object.corridor} (${object.basin})`,
            metrics: [
              {
                label: "Status",
                value: object.stormFractured
                  ? "STORM HOLD"
                  : object.elevatedSwell
                    ? "SWELL WARN"
                    : "UNDERWAY",
                tone: object.stormFractured
                  ? "error"
                  : object.elevatedSwell
                    ? "warn"
                    : "accent",
              },
              {
                label: "Wave",
                value:
                  object.waveHeightM !== null
                    ? `${object.waveHeightM.toFixed(1)} m`
                    : "1.4 m",
              },
              {
                label: "Lane",
                value: object.edgeId.replace("EDGE-", "").replace("-SEA", ""),
              },
            ],
          });
        },
      }),
    );
  }

  if (bundle.osrmTracks) {
    layers.push(bundle.osrmTracks);
  }

  // Counterfactual Spatial Diff: dashed silver v1 ghost trails rendered UNDERNEATH live fork-N convoys
  if (bundle.ghostTrails) {
    layers.push(bundle.ghostTrails);
  }

  if (visibility.trips && scene.trips.length > 0) {
    layers.push(
      new TripsLayer<ConvoyTripDatum>({
        id: "ct-deck-osrm-trips",
        data: scene.trips,
        getPath: (d) => d.path,
        getTimestamps: (d) => d.timestamps,
        getColor: (d) => {
          if (d.isDisrupted) {
            return DECK_COLOR_TOKENS.tripDisrupted!;
          }
          if (d.isForked && d.isActiveFlow) {
            return DECK_COLOR_TOKENS.tripForkActive!;
          }
          if (d.mode === "RAIL") {
            return DECK_COLOR_TOKENS.tripRailActive!;
          }
          if (d.isActiveFlow && d.tonnes >= 120) {
            return DECK_COLOR_TOKENS.tripTruckSurge!;
          }
          return DECK_COLOR_TOKENS.tripTruckNominal!;
        },
        currentTime,
        trailLength: TRIP_TRAIL_LENGTH,
        fadeTrail: true,
        widthUnits: "pixels",
        getWidth: (d) => (d.isForked && d.isActiveFlow ? 5.4 : d.isActiveFlow ? 5.0 : 3.6),
        widthMinPixels: 3,
        capRounded: true,
        jointRounded: true,
        pickable: true,
        onHover: ({ object }) => {
          if (!object) {
            onHover(null);
            return;
          }
          onHover({
            kind: "convoy",
            title: `${object.sourceNodeId} -> ${object.targetNodeId}`,
            subtitle: `OSRM ${object.corridor} (${object.mode})`,
            metrics: [
              { label: "Distance", value: `${object.distanceKm.toFixed(0)} km` },
              { label: "Drive", value: `${object.durationHours.toFixed(1)} h` },
              {
                label: "Flow",
                value: object.tonnes > 0 ? `${object.tonnes} t` : "Nominal",
                tone: object.isForked
                  ? "success"
                  : object.isDisrupted
                    ? "error"
                    : "accent",
              },
            ],
          });
        },
      }),
    );
  }

  if (bundle.calmSeaArcs) {
    layers.push(bundle.calmSeaArcs);
  } else if (visibility.arcs && scene.seaArcs.length > 0) {
    const stormQuant = Math.round(stormWave * 10);
    layers.push(
      new ArcLayer<SeaArcDatum>({
        id: "ct-deck-sea-cabotage-arcs",
        data: scene.seaArcs,
        getSourcePosition: (d) => d.sourcePosition,
        getTargetPosition: (d) => d.targetPosition,
        getSourceColor: (d) => {
          if (d.fractured && !d.isBridgeEcho) {
            return [
              d.sourceColor[0],
              d.sourceColor[1],
              d.sourceColor[2],
              Math.round(185 + stormWave * 65),
            ];
          }
          return d.sourceColor;
        },
        getTargetColor: (d) => d.targetColor,
        getWidth: (d) =>
          d.fractured && !d.isBridgeEcho ? d.width + stormWave * 0.9 : d.width,
        getHeight: (d) => d.height,
        getTilt: (d) => d.tilt,
        widthUnits: "pixels",
        widthMinPixels: 1.5,
        pickable: true,
        updateTriggers: {
          getSourceColor: [stormQuant],
          getWidth: [stormQuant],
        },
        onHover: ({ object }) => {
          if (!object) {
            onHover(null);
            return;
          }
          onHover({
            kind: "sea_arc",
            title: object.label,
            subtitle: `${object.basin} 3D Sea Cabotage`,
            metrics: [
              {
                label: "Status",
                value: object.fractured ? "FRACTURED" : "OPERATIONAL",
                tone: object.fractured ? "error" : "accent",
              },
              {
                label: "Wave",
                value:
                  object.waveHeightM !== null
                    ? `${object.waveHeightM.toFixed(2)} m`
                    : "—",
                tone: object.fractured
                  ? "error"
                  : object.elevatedSwell
                    ? "warn"
                    : "default",
              },
              {
                label: "Gust",
                value:
                  object.windGustsKmh !== null
                    ? `${object.windGustsKmh.toFixed(1)} km/h`
                    : "—",
              },
            ],
          });
        },
      }),
    );
  }

  // Depletion cliff / banned hub beacons (e.g. HUB-VAL @ T+18h in Sin Acción or HUB-VAL banned in fork-1)
  if (visibility.columns && scene.cliffBeacons.length > 0) {
    const ringAlpha = Math.round((1 - pulsePhase) * 215);
    const pulseQuant = Math.round(pulsePhase * 30);
    layers.push(
      new ScatterplotLayer<CliffBeaconDatum>({
        id: "ct-deck-cliff-rings",
        data: scene.cliffBeacons,
        getPosition: (d) => d.position,
        getRadius: (d) => d.radiusMeters * (0.85 + pulsePhase * 1.45),
        getFillColor: (d) => [d.color[0], d.color[1], d.color[2], Math.round(ringAlpha * 0.16)],
        getLineColor: (d) => [d.color[0], d.color[1], d.color[2], ringAlpha],
        stroked: true,
        filled: true,
        lineWidthMinPixels: 1.8,
        radiusMinPixels: 10,
        radiusMaxPixels: 42,
        pickable: false,
        updateTriggers: {
          getRadius: [pulseQuant],
          getFillColor: [pulseQuant],
          getLineColor: [pulseQuant],
        },
      }),
    );
  }

  if (bundle.columns) {
    layers.push(bundle.columns);
  }

  if (bundle.portQueues) {
    layers.push(bundle.portQueues);
  }

  if (bundle.hubLabels) {
    layers.push(bundle.hubLabels);
  }

  if (visibility.dgt && scene.dgtPins.length > 0) {
    if (scene.dgtPulsePins.length > 0) {
      const pulseAlpha = Math.round((1 - pulsePhase) * 165);
      const pulseQuant = Math.round(pulsePhase * 30);
      const [pr, pg, pb] = DECK_COLOR_TOKENS.dgtPulseRing!;
      layers.push(
        new ScatterplotLayer<DgtPinDatum>({
          id: "ct-deck-dgt-pulse-rings",
          data: scene.dgtPulsePins,
          getPosition: (d) => d.position,
          getRadius: (d) => d.radiusMeters * (1.2 + pulsePhase * 2.2),
          getFillColor: [pr, pg, pb, Math.round(pulseAlpha * 0.18)],
          getLineColor: [pr, pg, pb, pulseAlpha],
          stroked: true,
          filled: true,
          lineWidthMinPixels: 1.2,
          radiusMinPixels: 4,
          radiusMaxPixels: 22,
          pickable: false,
          updateTriggers: {
            getRadius: [pulseQuant],
            getFillColor: [pulseQuant],
            getLineColor: [pulseQuant],
          },
        }),
      );
    }

    if (bundle.dgtPins) {
      layers.push(bundle.dgtPins);
    }
  }

  return layers;
}
