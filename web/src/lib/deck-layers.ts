import type { Layer } from "@deck.gl/core";
import { ArcLayer, ColumnLayer, PathLayer, ScatterplotLayer } from "@deck.gl/layers";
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
  type InventoryColumnDatum,
  type OsrmTrackDatum,
  type PreparedDeckScene,
  type SeaArcDatum,
} from "@/lib/deck-scene";

/**
 * Construct the Deck.gl layer stack for the current animation frame `currentTime`.
 * Dynamically imported client-only by IberianDeckOverlay so SSR stays zero-WebGL.
 *
 * Layer ordering ensures Counterfactual Spatial Diff dashed silver `v1` ghost trails
 * render cleanly underneath vivid live `fork-N` corridors and draining 3D stock columns.
 */
export function buildDeckLayers(
  scene: PreparedDeckScene,
  visibility: DeckLayerVisibility,
  currentTime: number,
  onHover: (info: DeckHoverInfo | null) => void,
): Layer[] {
  const layers: Layer[] = [];
  const pulsePhase = (currentTime % 45) / 45;
  const stormWave = 0.5 + 0.5 * Math.sin((currentTime / 14) * Math.PI * 2);
  const showGhostDiff = visibility.ghostDiff !== false;

  if (visibility.trips && scene.tracks.length > 0) {
    layers.push(
      new PathLayer<OsrmTrackDatum>({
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
      }),
    );
  }

  // Counterfactual Spatial Diff: dashed silver v1 ghost trails rendered UNDERNEATH live fork-N convoys
  if (showGhostDiff && scene.ghostTrails.length > 0) {
    layers.push(
      new PathLayer<GhostTrailSegmentDatum>({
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
                value: object.forkTonnes > 0 ? `${object.forkTonnes} t` : "0 t (BYPASSED)",
                tone: object.removedInFork ? "warn" : "success",
              },
              {
                label: "Corridor",
                value: object.corridor,
              },
            ],
          });
        },
      }),
    );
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

  if (visibility.arcs && scene.seaArcs.length > 0) {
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
          getSourceColor: [Math.round(stormWave * 10)],
          getWidth: [Math.round(stormWave * 10)],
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
          getRadius: [Math.round(pulsePhase * 30)],
          getFillColor: [Math.round(pulsePhase * 30)],
          getLineColor: [Math.round(pulsePhase * 30)],
        },
      }),
    );
  }

  if (visibility.columns && scene.columns.length > 0) {
    layers.push(
      new ColumnLayer<InventoryColumnDatum>({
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
        transitions: {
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
      }),
    );
  }

  if (visibility.dgt && scene.dgtPins.length > 0) {
    if (scene.dgtPulsePins.length > 0) {
      const pulseAlpha = Math.round((1 - pulsePhase) * 165);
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
            getRadius: [Math.round(pulsePhase * 30)],
            getFillColor: [Math.round(pulsePhase * 30)],
            getLineColor: [Math.round(pulsePhase * 30)],
          },
        }),
      );
    }

    layers.push(
      new ScatterplotLayer<DgtPinDatum>({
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
      }),
    );
  }

  return layers;
}
