import type {
  ContradictionRecord,
  DgtIncidentPinView,
  NetworkTelemetryResponse,
  NodeWeatherView,
  OsrmRouteView,
  ParetoPointSummary,
  ScenarioId,
  StreamConnectionState,
} from "@/types/control-tower";
import {
  DECK_COLOR_TOKENS,
  IBERIAN_NODES,
  SCENARIO_DGT_CORRIDORS,
  SCENARIO_DISRUPTED_SEA,
  SEA_CABOTAGE_ARCS,
  type RgbaTuple,
} from "@/lib/map-theme";

export const TRIP_LOOP_LENGTH = 180;
export const TRIP_TRAIL_LENGTH = 40;

export interface DeckLayerVisibility {
  trips: boolean;
  arcs: boolean;
  columns: boolean;
  dgt: boolean;
}

export interface DeckOverlaySceneInput {
  telemetry: NetworkTelemetryResponse | null;
  selectedScenarioId: ScenarioId;
  disruptedNodeId: string;
  streamState: StreamConnectionState;
  activeBranchId: string;
  activePlan: ParetoPointSummary | null;
  contradictions: readonly ContradictionRecord[];
  activeBucketIndex?: number;
}

export interface DeckHoverInfo {
  kind: "convoy" | "sea_arc" | "inventory" | "dgt_pin";
  title: string;
  subtitle: string;
  metrics: readonly {
    label: string;
    value: string;
    tone?: "default" | "accent" | "warn" | "error" | "success";
  }[];
}

export interface ConvoyTripDatum {
  id: string;
  routeId: string;
  corridor: string;
  sourceNodeId: string;
  targetNodeId: string;
  mode: "TRUCK" | "RAIL";
  tonnes: number;
  distanceKm: number;
  durationHours: number;
  isForked: boolean;
  isDisrupted: boolean;
  isActiveFlow: boolean;
  path: [number, number][];
  timestamps: number[];
}

export interface OsrmTrackDatum {
  routeId: string;
  corridor: string;
  sourceNodeId: string;
  targetNodeId: string;
  path: [number, number][];
  active: boolean;
  disrupted: boolean;
}

export interface SeaArcDatum {
  id: string;
  label: string;
  basin: "MEDITERRANEAN" | "ATLANTIC";
  sourceNodeId: string;
  targetNodeId: string;
  sourcePosition: [number, number];
  targetPosition: [number, number];
  sourceColor: RgbaTuple;
  targetColor: RgbaTuple;
  width: number;
  height: number;
  tilt: number;
  fractured: boolean;
  elevatedSwell: boolean;
  isBridgeEcho: boolean;
  waveHeightM: number | null;
  windGustsKmh: number | null;
}

export interface InventoryColumnDatum {
  nodeId: string;
  city: string;
  role: "terminal" | "hub";
  position: [number, number];
  tonnes: number;
  capacityTonnes: number;
  fillRatio: number;
  elevationMeters: number;
  color: RgbaTuple;
  disrupted: boolean;
  bucketHours: number;
  sourceLabel: "MILP" | "ERP baseline";
}

export interface DgtPinDatum {
  pin: DgtIncidentPinView;
  position: [number, number];
  color: RgbaTuple;
  radiusMeters: number;
  highlighted: boolean;
}

export interface PreparedDeckScene {
  tracks: OsrmTrackDatum[];
  trips: ConvoyTripDatum[];
  seaArcs: SeaArcDatum[];
  columns: InventoryColumnDatum[];
  dgtPins: DgtPinDatum[];
  dgtPulsePins: DgtPinDatum[];
  stormFracturedCount: number;
}

const NODE_LOOKUP = new Map(IBERIAN_NODES.map((node) => [node.id, node]));

/** Compute cumulative Euclidean polyline arc-length timestamps in [0, span]. */
function buildArcLengthTimestamps(
  coords: readonly [number, number][],
  startOffset: number,
  travelSpan: number,
): number[] {
  if (coords.length <= 1) {
    return [startOffset];
  }
  const cumDist: number[] = [0];
  let total = 0;
  for (let i = 1; i < coords.length; i += 1) {
    const prev = coords[i - 1]!;
    const curr = coords[i]!;
    const dx =
      (curr[0] - prev[0]) * Math.cos(((curr[1] + prev[1]) * Math.PI) / 360);
    const dy = curr[1] - prev[1];
    total += Math.hypot(dx, dy);
    cumDist.push(total);
  }
  const safeTotal = total > 1e-6 ? total : 1;
  return cumDist.map((d) => startOffset + (d / safeTotal) * travelSpan);
}

/** Deterministic string hash for stable convoy phase staggering (zero flicker). */
function stableHash(input: string): number {
  let hash = 2166136261;
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function buildFlowIndex(activePlan: ParetoPointSummary | null): {
  byPair: Map<string, { truckTonnes: number; railTonnes: number }>;
  hasFlows: boolean;
} {
  const byPair = new Map<string, { truckTonnes: number; railTonnes: number }>();
  const flows = activePlan?.flows ?? [];
  for (const flow of flows) {
    if (flow.mode !== "TRUCK" && flow.mode !== "RAIL") {
      continue;
    }
    if (
      !NODE_LOOKUP.has(flow.source_node_id) ||
      !NODE_LOOKUP.has(flow.target_node_id)
    ) {
      continue;
    }
    const key = `${flow.source_node_id}->${flow.target_node_id}`;
    const entry = byPair.get(key) ?? { truckTonnes: 0, railTonnes: 0 };
    if (flow.mode === "RAIL") {
      entry.railTonnes += flow.tonnes;
    } else {
      entry.truckTonnes += flow.tonnes;
    }
    byPair.set(key, entry);
  }
  return { byPair, hasFlows: byPair.size > 0 };
}

function buildOsrmTripsAndTracks(
  osrmRoutes: readonly OsrmRouteView[],
  disruptedNodeId: string,
  streamState: StreamConnectionState,
  activeBranchId: string,
  activePlan: ParetoPointSummary | null,
): { tracks: OsrmTrackDatum[]; trips: ConvoyTripDatum[] } {
  const { byPair, hasFlows } = buildFlowIndex(activePlan);
  const isForked = activeBranchId !== "v1";
  const isStreamActive = streamState !== "idle";

  const tracks: OsrmTrackDatum[] = [];
  const trips: ConvoyTripDatum[] = [];

  for (const route of osrmRoutes) {
    if (route.coordinates.length < 2) {
      continue;
    }
    const pairKey = `${route.source_node_id}->${route.target_node_id}`;
    const reverseKey = `${route.target_node_id}->${route.source_node_id}`;
    const pairFlow = byPair.get(pairKey) ?? byPair.get(reverseKey);
    const totalFlowTonnes = pairFlow
      ? pairFlow.truckTonnes + pairFlow.railTonnes
      : 0;
    const touchesDisrupted =
      route.source_node_id === disruptedNodeId ||
      route.target_node_id === disruptedNodeId;
    const isDisruptedOutage =
      touchesDisrupted && (!hasFlows || totalFlowTonnes < 1);
    const isActiveFlow = hasFlows
      ? totalFlowTonnes >= 1
      : !touchesDisrupted || !isStreamActive;

    tracks.push({
      routeId: route.route_id,
      corridor: route.corridor,
      sourceNodeId: route.source_node_id,
      targetNodeId: route.target_node_id,
      path: route.coordinates,
      active: isActiveFlow && (hasFlows || touchesDisrupted),
      disrupted: isDisruptedOutage && isStreamActive,
    });

    if (hasFlows && totalFlowTonnes < 1) {
      continue;
    }

    const dominantMode: "TRUCK" | "RAIL" = pairFlow
      ? pairFlow.railTonnes >= pairFlow.truckTonnes
        ? "RAIL"
        : "TRUCK"
      : route.corridor.includes("AP-2") || route.corridor.includes("AP-68")
        ? "RAIL"
        : "TRUCK";

    const convoyCount = hasFlows
      ? totalFlowTonnes >= 140
        ? 4
        : totalFlowTonnes >= 45
          ? 3
          : 2
      : touchesDisrupted
        ? 2
        : 3;

    const travelSpan = Math.min(
      112,
      Math.max(54, Math.round(route.duration_hours * 14)),
    );
    const baseSeed = stableHash(route.route_id) % TRIP_LOOP_LENGTH;

    for (let slot = 0; slot < convoyCount; slot += 1) {
      const phaseOffset =
        (baseSeed + Math.round((slot * TRIP_LOOP_LENGTH) / convoyCount)) %
        TRIP_LOOP_LENGTH;
      const baseTimestamps = buildArcLengthTimestamps(
        route.coordinates,
        0,
        travelSpan,
      );

      for (const wrapShift of [-TRIP_LOOP_LENGTH, 0, TRIP_LOOP_LENGTH]) {
        const shiftedStart = phaseOffset + wrapShift;
        const shiftedEnd = shiftedStart + travelSpan;
        if (
          shiftedEnd < -TRIP_TRAIL_LENGTH ||
          shiftedStart > TRIP_LOOP_LENGTH + TRIP_TRAIL_LENGTH
        ) {
          continue;
        }
        trips.push({
          id: `${route.route_id}-${slot}-${wrapShift}`,
          routeId: route.route_id,
          corridor: route.corridor,
          sourceNodeId: route.source_node_id,
          targetNodeId: route.target_node_id,
          mode: dominantMode,
          tonnes: Math.round(totalFlowTonnes),
          distanceKm: route.distance_km,
          durationHours: route.duration_hours,
          isForked,
          isDisrupted: isDisruptedOutage,
          isActiveFlow: hasFlows && totalFlowTonnes >= 1,
          path: route.coordinates,
          timestamps: baseTimestamps.map((t) => t + shiftedStart),
        });
      }
    }
  }

  return { tracks, trips };
}

function buildSeaCabotageArcs(
  marineWeather: readonly NodeWeatherView[],
  waveSwellWarnM: number | null,
  selectedScenarioId: ScenarioId,
  contradictions: readonly ContradictionRecord[],
  streamState: StreamConnectionState,
): { seaArcs: SeaArcDatum[]; stormFracturedCount: number } {
  const weatherByNode = new Map(
    marineWeather.map((obs) => [obs.node_id, obs]),
  );
  const scenarioSeaStorm = SCENARIO_DISRUPTED_SEA.has(selectedScenarioId);
  const hasForceMajeureContradiction = contradictions.some(
    (item) =>
      item.contradiction_id.includes("FM") ||
      item.trap_class.toUpperCase().includes("FORCE_MAJEURE") ||
      item.citation.clause_id === "11.3",
  );

  const seaArcs: SeaArcDatum[] = [];
  let stormFracturedCount = 0;

  for (const spec of SEA_CABOTAGE_ARCS) {
    const srcWeather = weatherByNode.get(spec.sourceNodeId);
    const dstWeather = weatherByNode.get(spec.targetNodeId);
    const waveHeightM = Math.max(
      srcWeather?.wave_height_m ?? -1,
      dstWeather?.wave_height_m ?? -1,
    );
    const resolvedWave = waveHeightM >= 0 ? waveHeightM : null;
    const windGustsKmh = Math.max(
      srcWeather?.wind_gusts_kmh ?? -1,
      dstWeather?.wind_gusts_kmh ?? -1,
    );
    const resolvedGust = windGustsKmh >= 0 ? windGustsKmh : null;

    // Trust server-evaluated storm_alert (derived from domain DEFAULT_WAVE_THRESHOLD_M / DEFAULT_WIND_GUST_THRESHOLD_KMH)
    const telemetryStorm = Boolean(
      srcWeather?.storm_alert || dstWeather?.storm_alert,
    );
    const medScenarioFracture =
      spec.basin === "MEDITERRANEAN" &&
      (scenarioSeaStorm ||
        (hasForceMajeureContradiction && streamState !== "idle"));
    const isFractured = telemetryStorm || medScenarioFracture;
    const isElevatedSwell =
      !isFractured &&
      resolvedWave !== null &&
      waveSwellWarnM !== null &&
      resolvedWave >= waveSwellWarnM;

    if (isFractured) {
      stormFracturedCount += 1;
      seaArcs.push(
        {
          id: `${spec.id}-stub-a`,
          label: `${spec.label} (FRACTURED — Storm)`,
          basin: spec.basin,
          sourceNodeId: spec.sourceNodeId,
          targetNodeId: spec.targetNodeId,
          sourcePosition: spec.sourcePosition,
          targetPosition: spec.fracturePointA,
          sourceColor: DECK_COLOR_TOKENS.seaArcFractureSource!,
          targetColor: DECK_COLOR_TOKENS.seaArcFractureTarget!,
          width: 3.4,
          height: spec.height * 0.85,
          tilt: spec.tilt,
          fractured: true,
          elevatedSwell: true,
          isBridgeEcho: false,
          waveHeightM: resolvedWave,
          windGustsKmh: resolvedGust,
        },
        {
          id: `${spec.id}-stub-b`,
          label: `${spec.label} (FRACTURED — Storm)`,
          basin: spec.basin,
          sourceNodeId: spec.sourceNodeId,
          targetNodeId: spec.targetNodeId,
          sourcePosition: spec.fracturePointB,
          targetPosition: spec.targetPosition,
          sourceColor: DECK_COLOR_TOKENS.seaArcFractureTarget!,
          targetColor: DECK_COLOR_TOKENS.seaArcFractureSource!,
          width: 3.4,
          height: spec.height * 0.85,
          tilt: spec.tilt,
          fractured: true,
          elevatedSwell: true,
          isBridgeEcho: false,
          waveHeightM: resolvedWave,
          windGustsKmh: resolvedGust,
        },
        {
          id: `${spec.id}-fracture-bridge`,
          label: `${spec.label} (Storm Closure Gap)`,
          basin: spec.basin,
          sourceNodeId: spec.sourceNodeId,
          targetNodeId: spec.targetNodeId,
          sourcePosition: spec.fracturePointA,
          targetPosition: spec.fracturePointB,
          sourceColor: DECK_COLOR_TOKENS.seaArcFractureBridge!,
          targetColor: DECK_COLOR_TOKENS.seaArcFractureBridge!,
          width: 1.5,
          height: spec.height * 1.15,
          tilt: spec.tilt,
          fractured: true,
          elevatedSwell: true,
          isBridgeEcho: true,
          waveHeightM: resolvedWave,
          windGustsKmh: resolvedGust,
        },
      );
    } else {
      seaArcs.push({
        id: spec.id,
        label: isElevatedSwell ? `${spec.label} (High Swell)` : spec.label,
        basin: spec.basin,
        sourceNodeId: spec.sourceNodeId,
        targetNodeId: spec.targetNodeId,
        sourcePosition: spec.sourcePosition,
        targetPosition: spec.targetPosition,
        sourceColor: isElevatedSwell
          ? DECK_COLOR_TOKENS.seaArcWarnSource!
          : DECK_COLOR_TOKENS.seaArcCalmSource!,
        targetColor: isElevatedSwell
          ? DECK_COLOR_TOKENS.seaArcWarnTarget!
          : DECK_COLOR_TOKENS.seaArcCalmTarget!,
        width: isElevatedSwell ? 2.6 : 2.2,
        height: spec.height,
        tilt: spec.tilt,
        fractured: false,
        elevatedSwell: isElevatedSwell,
        isBridgeEcho: false,
        waveHeightM: resolvedWave,
        windGustsKmh: resolvedGust,
      });
    }
  }

  return { seaArcs, stormFracturedCount };
}

function buildInventoryColumns(
  telemetry: NetworkTelemetryResponse | null,
  disruptedNodeId: string,
  streamState: StreamConnectionState,
  activeBranchId: string,
  activePlan: ParetoPointSummary | null,
  activeBucketIndex?: number,
): InventoryColumnDatum[] {
  const baselineByNode = new Map(
    (telemetry?.node_inventories ?? []).map((item) => [item.node_id, item]),
  );

  const trajectory = activePlan?.inventory_trajectory ?? [];
  const hasSolvedTrajectory = trajectory.length > 0;
  if (baselineByNode.size === 0 && !hasSolvedTrajectory) {
    return [];
  }

  const targetBucket =
    activeBucketIndex !== undefined
      ? Math.max(0, Math.min(11, activeBucketIndex))
      : hasSolvedTrajectory
        ? 3
        : 0;

  const solvedByNode = new Map<string, number>();
  if (hasSolvedTrajectory) {
    for (const point of trajectory) {
      if (point.bucket_index === targetBucket) {
        solvedByNode.set(
          point.node_id,
          (solvedByNode.get(point.node_id) ?? 0) + point.ending_tonnes,
        );
      }
    }
  }

  const maxObservedTonnes = Math.max(
    1,
    ...Array.from(baselineByNode.values(), (row) => row.capacity_tonnes),
    ...Array.from(solvedByNode.values()),
  );

  const isForked = activeBranchId !== "v1";
  const isStreamActive = streamState !== "idle";

  const columns: InventoryColumnDatum[] = [];
  for (const node of IBERIAN_NODES) {
    const baseline = baselineByNode.get(node.id);
    const solvedTonnes = solvedByNode.get(node.id);
    if (!baseline && solvedTonnes === undefined) {
      continue;
    }

    const capacityTonnes = baseline?.capacity_tonnes ?? maxObservedTonnes;
    const baseTonnes = baseline?.total_tonnes ?? solvedTonnes ?? 0;
    const isDisrupted = node.id === disruptedNodeId;

    let tonnes = baseTonnes;
    if (hasSolvedTrajectory && solvedTonnes !== undefined) {
      tonnes = solvedTonnes;
    } else if (isDisrupted && isStreamActive) {
      tonnes = Math.round(baseTonnes * 0.24);
    }

    const fillRatio = Math.max(0, Math.min(1, tonnes / capacityTonnes));
    const elevationMeters = Math.round(8000 + fillRatio * 110000);

    let color: RgbaTuple;
    if (isDisrupted) {
      color = DECK_COLOR_TOKENS.columnCritical!;
    } else if (fillRatio < 0.22) {
      color = DECK_COLOR_TOKENS.columnCritical!;
    } else if (fillRatio < 0.44) {
      color = DECK_COLOR_TOKENS.columnDepleted!;
    } else if (isForked && hasSolvedTrajectory) {
      color = DECK_COLOR_TOKENS.columnForkHealthy!;
    } else if (node.role === "hub") {
      color = DECK_COLOR_TOKENS.columnHub!;
    } else {
      color = DECK_COLOR_TOKENS.columnTerminal!;
    }

    columns.push({
      nodeId: node.id,
      city: node.city,
      role: node.role,
      position: [node.lon, node.lat],
      tonnes: Math.round(tonnes * 10) / 10,
      capacityTonnes,
      fillRatio,
      elevationMeters,
      color,
      disrupted: isDisrupted,
      bucketHours: targetBucket * 6,
      sourceLabel: hasSolvedTrajectory ? "MILP" : "ERP baseline",
    });
  }

  return columns;
}

function dgtColorForLevel(level: DgtIncidentPinView["alert_level"]): RgbaTuple {
  switch (level) {
    case "NEGRO":
      return DECK_COLOR_TOKENS.dgtNegro!;
    case "ROJO":
      return DECK_COLOR_TOKENS.dgtRojo!;
    case "NARANJA":
      return DECK_COLOR_TOKENS.dgtNaranja!;
    case "AMARILLO":
      return DECK_COLOR_TOKENS.dgtAmarillo!;
    default:
      return DECK_COLOR_TOKENS.dgtBlanco!;
  }
}

function buildDgtPins(
  telemetry: NetworkTelemetryResponse | null,
  selectedScenarioId: ScenarioId,
  streamState: StreamConnectionState,
  contradictions: readonly ContradictionRecord[],
): { dgtPins: DgtPinDatum[]; dgtPulsePins: DgtPinDatum[] } {
  const incidents = telemetry?.dgt_incidents ?? [];
  const activeCorridors = new Set(
    SCENARIO_DGT_CORRIDORS[selectedScenarioId] ?? [],
  );
  const sseAlertActive = streamState !== "idle" || contradictions.length > 0;

  // Spatially thin dense highway clusters (~22 km cell) keeping highest-priority alerts first
  // and keeping clear of the 8 node labels (~18 km halo) so markers stay surgical and legible.
  const keptCoords: [number, number][] = [];
  const dgtPins: DgtPinDatum[] = [];
  const dgtPulsePins: DgtPinDatum[] = [];

  for (const pin of incidents) {
    const tooCloseToNode = IBERIAN_NODES.some(
      (node) =>
        Math.hypot(pin.longitude - node.lon, pin.latitude - node.lat) < 0.16,
    );
    if (tooCloseToNode) {
      continue;
    }
    const tooCloseToKept = keptCoords.some(
      ([lon, lat]) =>
        Math.hypot(pin.longitude - lon, pin.latitude - lat) < 0.24,
    );
    if (tooCloseToKept) {
      continue;
    }
    keptCoords.push([pin.longitude, pin.latitude]);

    const corridorMatch = activeCorridors.has(pin.corridor_id);
    const highlighted = Boolean(
      pin.force_majeure_eligible && (corridorMatch || sseAlertActive),
    );
    const baseRadius =
      pin.alert_level === "NEGRO"
        ? 5000
        : pin.alert_level === "ROJO"
          ? 4400
          : pin.is_closure
            ? 3800
            : 3000;

    const datum: DgtPinDatum = {
      pin,
      position: [pin.longitude, pin.latitude],
      color: dgtColorForLevel(pin.alert_level),
      radiusMeters: highlighted ? Math.round(baseRadius * 1.18) : baseRadius,
      highlighted,
    };
    dgtPins.push(datum);
    if (highlighted && corridorMatch && dgtPulsePins.length < 8) {
      dgtPulsePins.push(datum);
    }
  }

  return { dgtPins, dgtPulsePins };
}

/**
 * Pure TypeScript scene preparation (zero WebGL imports) so React components
 * compute geometries cleanly while Deck.gl modules stay strictly client-only.
 */
export function prepareDeckScene(
  input: DeckOverlaySceneInput,
): PreparedDeckScene {
  const osrmRoutes = input.telemetry?.osrm_routes ?? [];
  const marineWeather = input.telemetry?.marine_weather ?? [];

  const { tracks, trips } = buildOsrmTripsAndTracks(
    osrmRoutes,
    input.disruptedNodeId,
    input.streamState,
    input.activeBranchId,
    input.activePlan,
  );
  const { seaArcs, stormFracturedCount } = buildSeaCabotageArcs(
    marineWeather,
    input.telemetry?.thresholds?.wave_swell_warn_m ?? null,
    input.selectedScenarioId,
    input.contradictions,
    input.streamState,
  );
  const columns = buildInventoryColumns(
    input.telemetry,
    input.disruptedNodeId,
    input.streamState,
    input.activeBranchId,
    input.activePlan,
    input.activeBucketIndex,
  );
  const { dgtPins, dgtPulsePins } = buildDgtPins(
    input.telemetry,
    input.selectedScenarioId,
    input.streamState,
    input.contradictions,
  );

  return {
    tracks,
    trips,
    seaArcs,
    columns,
    dgtPins,
    dgtPulsePins,
    stormFracturedCount,
  };
}
