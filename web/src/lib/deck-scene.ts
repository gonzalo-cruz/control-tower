import type {
  CascadeCompareMode,
  ContradictionRecord,
  DgtIncidentPinView,
  NetworkTelemetryResponse,
  NodeWeatherView,
  OsrmRouteView,
  ParetoPointSummary,
  ScenarioId,
  SeaLaneView,
  StochasticEvent,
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
import { FALLBACK_SEA_LANES } from "@/lib/sea-lanes-fallback";
import {
  CASCADE_STEP_HOURS,
  SCENARIO_CASCADE_PROFILES,
  clampBucketIndex,
  computeNoActionNodeTonnes,
} from "@/lib/cascade-model";

export const TRIP_LOOP_LENGTH = 180;
export const TRIP_TRAIL_LENGTH = 40;

export interface DeckLayerVisibility {
  trips: boolean;
  arcs: boolean;
  columns: boolean;
  dgt: boolean;
  ghostDiff?: boolean;
  seaLanes?: boolean;
  portQueues?: boolean;
  stormOverlay?: boolean;
  hubLabels?: boolean;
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
  /** Counterfactual comparison mode driven by CascadeScrubber. */
  cascadeMode?: CascadeCompareMode;
  /** Immutable v1 baseline plan used to project dashed silver Ghost v1 trails under fork-N. */
  v1BaselinePlan?: ParetoPointSummary | null;
  /** Nodes explicitly banned by operator constraints on the active fork (e.g. ["HUB-VAL"]). */
  bannedNodeIds?: readonly string[];
  /** Node highlighted by hovering a proactive Recommendation Card for live impact preview. */
  previewImpactNodeId?: string | null;
  /** Active stochastic events at or near the current scrubber bucket (from POST /sim/events). */
  activeSimEvents?: readonly StochasticEvent[];
  /** Node currently spotlighted by a crossed Crisis Mode event. */
  spotlightNodeId?: string | null;
}

export interface DeckHoverInfo {
  kind:
    | "convoy"
    | "sea_arc"
    | "sea_convoy"
    | "port_queue"
    | "storm_cell"
    | "inventory"
    | "dgt_pin"
    | "ghost_trail";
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
  forkHighlight: boolean;
}

export interface GhostTrailSegmentDatum {
  id: string;
  routeId: string;
  corridor: string;
  sourceNodeId: string;
  targetNodeId: string;
  v1Tonnes: number;
  forkTonnes: number;
  /** True when the corridor was active in v1 and dropped/bypassed in fork-N. */
  removedInFork: boolean;
  path: [number, number][];
}

export interface SpatialDiffSummary {
  activeBranchId: string;
  ghostCorridorCount: number;
  removedCorridorCount: number;
  liveForkCorridorCount: number;
  bannedNodeIds: string[];
}

export interface CliffBeaconDatum {
  nodeId: string;
  city: string;
  position: [number, number];
  kind: "depleted" | "banned" | "impact_preview" | "sim_event";
  label: string;
  radiusMeters: number;
  color: RgbaTuple;
}

export interface SeaLaneTrackDatum {
  edgeId: string;
  sourceNodeId: string;
  targetNodeId: string;
  corridor: string;
  basin: string;
  path: [number, number][];
  stormFractured: boolean;
  elevatedSwell: boolean;
  waveHeightM: number | null;
  windGustsKmh: number | null;
}

export interface SeaConvoyTripDatum {
  id: string;
  edgeId: string;
  corridor: string;
  basin: string;
  sourceNodeId: string;
  targetNodeId: string;
  stormFractured: boolean;
  elevatedSwell: boolean;
  waveHeightM: number | null;
  path: [number, number][];
  timestamps: number[];
}

export interface PortQueueDatum {
  nodeId: string;
  city: string;
  country: "ES" | "PT";
  position: [number, number];
  vesselsWaiting: number;
  avgWaitHours: number;
  severity: "nominal" | "congested" | "critical";
  radiusMeters: number;
  color: RgbaTuple;
  cause: string;
}

export interface StormOverlayDatum {
  id: string;
  nodeId: string;
  city: string;
  basin: string;
  position: [number, number];
  waveHeightM: number;
  windGustsKmh: number;
  isStorm: boolean;
  radiusMeters: number;
  fillColor: RgbaTuple;
  strokeColor: RgbaTuple;
}

export interface HubLabelDatum {
  nodeId: string;
  city: string;
  position: [number, number];
  text: string;
  color: RgbaTuple;
  priority: number;
  timeToBreachHours: number | null;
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
  depleted: boolean;
  banned: boolean;
  bucketHours: number;
  sourceLabel: "MILP" | "ERP baseline" | "Sin Acción" | "BYPASSED";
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
  ghostTrails: GhostTrailSegmentDatum[];
  spatialDiffSummary: SpatialDiffSummary | null;
  trips: ConvoyTripDatum[];
  seaArcs: SeaArcDatum[];
  seaLaneTracks: SeaLaneTrackDatum[];
  seaLaneTrips: SeaConvoyTripDatum[];
  portQueues: PortQueueDatum[];
  stormCells: StormOverlayDatum[];
  hubLabels: HubLabelDatum[];
  columns: InventoryColumnDatum[];
  cliffBeacons: CliffBeaconDatum[];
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

/**
 * Pure geodesic polyline dash generator producing crisp alternating dash/gap
 * sub-polylines for silver Ghost v1 trails without external Deck.gl extensions.
 */
export function buildDashedPolylineSegments(
  coords: readonly [number, number][],
  dashDeg = 0.16,
  gapDeg = 0.12,
): [number, number][][] {
  if (coords.length < 2) {
    return [];
  }

  // Build cumulative arc-length table in approximate degrees
  const cum: number[] = [0];
  for (let i = 1; i < coords.length; i += 1) {
    const prev = coords[i - 1]!;
    const curr = coords[i]!;
    const dx =
      (curr[0] - prev[0]) * Math.cos(((curr[1] + prev[1]) * Math.PI) / 360);
    const dy = curr[1] - prev[1];
    cum.push(cum[i - 1]! + Math.hypot(dx, dy));
  }
  const totalLen = cum[cum.length - 1] ?? 0;
  if (totalLen <= 1e-5) {
    return [];
  }

  const samplePoint = (dist: number): [number, number] => {
    const clamped = Math.max(0, Math.min(totalLen, dist));
    let idx = 1;
    while (idx < cum.length - 1 && cum[idx]! < clamped) {
      idx += 1;
    }
    const d0 = cum[idx - 1]!;
    const d1 = cum[idx]!;
    const span = d1 - d0;
    const t = span > 1e-7 ? (clamped - d0) / span : 0;
    const p0 = coords[idx - 1]!;
    const p1 = coords[idx]!;
    return [p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t];
  };

  const segments: [number, number][][] = [];
  const stride = Math.max(0.04, dashDeg + gapDeg);
  for (let start = 0; start < totalLen; start += stride) {
    const end = Math.min(totalLen, start + dashDeg);
    if (end - start < 0.015) {
      continue;
    }
    const seg: [number, number][] = [samplePoint(start)];
    for (let i = 1; i < coords.length - 1; i += 1) {
      const d = cum[i]!;
      if (d > start && d < end) {
        seg.push(coords[i]!);
      }
    }
    seg.push(samplePoint(end));
    segments.push(seg);
  }
  return segments;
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

function lookupPairTonnes(
  byPair: Map<string, { truckTonnes: number; railTonnes: number }>,
  sourceId: string,
  targetId: string,
): { total: number; truck: number; rail: number } {
  const direct = byPair.get(`${sourceId}->${targetId}`);
  const reverse = byPair.get(`${targetId}->${sourceId}`);
  const hit = direct ?? reverse;
  if (!hit) {
    return { total: 0, truck: 0, rail: 0 };
  }
  return {
    total: hit.truckTonnes + hit.railTonnes,
    truck: hit.truckTonnes,
    rail: hit.railTonnes,
  };
}

function buildOsrmTripsAndTracks(params: {
  osrmRoutes: readonly OsrmRouteView[];
  disruptedNodeId: string;
  streamState: StreamConnectionState;
  activeBranchId: string;
  activePlan: ParetoPointSummary | null;
  cascadeMode?: CascadeCompareMode;
  v1BaselinePlan?: ParetoPointSummary | null;
  bannedNodeIds: readonly string[];
}): {
  tracks: OsrmTrackDatum[];
  trips: ConvoyTripDatum[];
  ghostTrails: GhostTrailSegmentDatum[];
  spatialDiffSummary: SpatialDiffSummary | null;
} {
  const {
    osrmRoutes,
    disruptedNodeId,
    streamState,
    activeBranchId,
    activePlan,
    cascadeMode,
    v1BaselinePlan,
    bannedNodeIds,
  } = params;

  const isNoAction = cascadeMode === "no_action";
  const effectivePlan = isNoAction ? null : activePlan;
  const bannedSet = new Set(isNoAction ? [] : bannedNodeIds);
  const { byPair: rawActiveByPair, hasFlows: activeHasFlows } =
    buildFlowIndex(effectivePlan);
  const { byPair: v1ByPair, hasFlows: v1HasFlows } = buildFlowIndex(
    v1BaselinePlan ?? null,
  );

  const isForked =
    !isNoAction &&
    (activeBranchId !== "v1" ||
      cascadeMode === "fork-1" ||
      cascadeMode === "fork-2");
  const isStreamActive = streamState !== "idle" || isNoAction;

  // When a fork bans a node (e.g. S1 fork-1 banning HUB-VAL -> INFEASIBLE plans:[]),
  // derive the live bypass corridors from non-banned v1 flows so Ghost v1 (Valencia) vs
  // Live fork-1 (inland Puertollano/Madrid/Zaragoza bypass) is visually unmistakable.
  const useBannedBypassFallback =
    isForked && !activeHasFlows && bannedSet.size > 0 && v1HasFlows;

  const tracks: OsrmTrackDatum[] = [];
  const trips: ConvoyTripDatum[] = [];
  const ghostTrails: GhostTrailSegmentDatum[] = [];

  let ghostCorridorCount = 0;
  let removedCorridorCount = 0;
  let liveForkCorridorCount = 0;

  for (const route of osrmRoutes) {
    if (route.coordinates.length < 2) {
      continue;
    }

    const touchesBanned =
      bannedSet.has(route.source_node_id) || bannedSet.has(route.target_node_id);
    const touchesDisrupted =
      route.source_node_id === disruptedNodeId ||
      route.target_node_id === disruptedNodeId;

    const v1Flow = lookupPairTonnes(
      v1ByPair,
      route.source_node_id,
      route.target_node_id,
    );
    const activeFlow = useBannedBypassFallback
      ? touchesBanned
        ? { total: 0, truck: 0, rail: 0 }
        : v1Flow
      : lookupPairTonnes(
          rawActiveByPair,
          route.source_node_id,
          route.target_node_id,
        );

    const hasEffectiveFlows = activeHasFlows || useBannedBypassFallback;
    const totalFlowTonnes = touchesBanned ? 0 : activeFlow.total;

    // Emit dashed silver Ghost v1 trails underneath live fork-N corridors
    const showGhostForRoute =
      isForked &&
      ((v1HasFlows && v1Flow.total >= 1) ||
        (touchesBanned && !touchesDisrupted && !v1HasFlows));

    if (showGhostForRoute) {
      const removedInFork =
        touchesBanned ||
        (v1Flow.total >= 1 && totalFlowTonnes < v1Flow.total * 0.45);
      ghostCorridorCount += 1;
      if (removedInFork) {
        removedCorridorCount += 1;
      }
      const dashSegs = buildDashedPolylineSegments(
        route.coordinates,
        removedInFork ? 0.17 : 0.13,
        removedInFork ? 0.11 : 0.15,
      );
      for (let idx = 0; idx < dashSegs.length; idx += 1) {
        ghostTrails.push({
          id: `ghost-${route.route_id}-${idx}`,
          routeId: route.route_id,
          corridor: route.corridor,
          sourceNodeId: route.source_node_id,
          targetNodeId: route.target_node_id,
          v1Tonnes: Math.round(v1Flow.total),
          forkTonnes: Math.round(totalFlowTonnes),
          removedInFork,
          path: dashSegs[idx]!,
        });
      }
    }

    const isDisruptedOutage =
      touchesDisrupted && (!hasEffectiveFlows || totalFlowTonnes < 1);
    const isActiveFlow = hasEffectiveFlows
      ? totalFlowTonnes >= 1
      : !touchesDisrupted || !isStreamActive;

    const forkHighlight = isForked && totalFlowTonnes >= 1 && !touchesBanned;
    if (forkHighlight) {
      liveForkCorridorCount += 1;
    }

    tracks.push({
      routeId: route.route_id,
      corridor: route.corridor,
      sourceNodeId: route.source_node_id,
      targetNodeId: route.target_node_id,
      path: route.coordinates,
      active: isActiveFlow && (hasEffectiveFlows || touchesDisrupted),
      disrupted: isDisruptedOutage && isStreamActive,
      forkHighlight,
    });

    // Suppress convoys on banned routes or zero-flow routes once MILP/bypass flows exist
    if (touchesBanned) {
      continue;
    }
    if (hasEffectiveFlows && totalFlowTonnes < 1) {
      continue;
    }
    // In unmitigated Sin Acción, halted terminal corridors do not dispatch convoys
    if (isNoAction && touchesDisrupted) {
      continue;
    }

    const dominantMode: "TRUCK" | "RAIL" = hasEffectiveFlows
      ? activeFlow.rail >= activeFlow.truck
        ? "RAIL"
        : "TRUCK"
      : route.corridor.includes("AP-2") || route.corridor.includes("AP-68")
        ? "RAIL"
        : "TRUCK";

    const convoyCount = hasEffectiveFlows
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
          isActiveFlow: hasEffectiveFlows && totalFlowTonnes >= 1,
          path: route.coordinates,
          timestamps: baseTimestamps.map((t) => t + shiftedStart),
        });
      }
    }
  }

  const spatialDiffSummary: SpatialDiffSummary | null =
    isForked && ghostCorridorCount > 0
      ? {
          activeBranchId,
          ghostCorridorCount,
          removedCorridorCount,
          liveForkCorridorCount,
          bannedNodeIds: Array.from(bannedSet),
        }
      : null;

  return { tracks, trips, ghostTrails, spatialDiffSummary };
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

function buildInventoryColumnsAndBeacons(params: {
  telemetry: NetworkTelemetryResponse | null;
  selectedScenarioId: ScenarioId;
  disruptedNodeId: string;
  streamState: StreamConnectionState;
  activeBranchId: string;
  activePlan: ParetoPointSummary | null;
  activeBucketIndex?: number;
  cascadeMode?: CascadeCompareMode;
  bannedNodeIds: readonly string[];
}): { columns: InventoryColumnDatum[]; cliffBeacons: CliffBeaconDatum[] } {
  const {
    telemetry,
    selectedScenarioId,
    disruptedNodeId,
    streamState,
    activeBranchId,
    activePlan,
    activeBucketIndex,
    cascadeMode,
    bannedNodeIds,
  } = params;

  const isNoAction = cascadeMode === "no_action";
  const bannedSet = new Set(isNoAction ? [] : bannedNodeIds);
  const baselineByNode = new Map(
    (telemetry?.node_inventories ?? []).map((item) => [item.node_id, item]),
  );

  const trajectory = isNoAction ? [] : (activePlan?.inventory_trajectory ?? []);
  const hasSolvedTrajectory = trajectory.length > 0;
  if (baselineByNode.size === 0 && !hasSolvedTrajectory) {
    return { columns: [], cliffBeacons: [] };
  }

  const targetBucket =
    activeBucketIndex !== undefined
      ? clampBucketIndex(activeBucketIndex)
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

  const isForked = !isNoAction && activeBranchId !== "v1";
  const isStreamActive = streamState !== "idle";

  const columns: InventoryColumnDatum[] = [];
  const cliffBeacons: CliffBeaconDatum[] = [];

  for (const node of IBERIAN_NODES) {
    const baseline = baselineByNode.get(node.id);
    const solvedTonnes = solvedByNode.get(node.id);
    if (!baseline && solvedTonnes === undefined) {
      continue;
    }

    const capacityTonnes = baseline?.capacity_tonnes ?? maxObservedTonnes;
    const baseTonnes = baseline?.total_tonnes ?? solvedTonnes ?? 0;
    const isDisrupted = node.id === disruptedNodeId;
    const isBanned = bannedSet.has(node.id);

    let tonnes = baseTonnes;
    let sourceLabel: InventoryColumnDatum["sourceLabel"] = "ERP baseline";

    if (isBanned) {
      tonnes = 0;
      sourceLabel = "BYPASSED";
    } else if (isNoAction) {
      tonnes = computeNoActionNodeTonnes({
        nodeId: node.id,
        baseTonnes,
        capacityTonnes,
        scenarioId: selectedScenarioId,
        disruptedNodeId,
        bucketIndex: targetBucket,
      });
      sourceLabel = "Sin Acción";
    } else if (hasSolvedTrajectory && solvedTonnes !== undefined) {
      tonnes = solvedTonnes;
      sourceLabel = "MILP";
    } else if (isDisrupted && isStreamActive) {
      tonnes = Math.round(baseTonnes * 0.24);
      sourceLabel = "ERP baseline";
    }

    const fillRatio = Math.max(0, Math.min(1, tonnes / capacityTonnes));
    const isDepleted = !isBanned && tonnes <= 0.5;
    const elevationMeters = isBanned
      ? 4200
      : isDepleted
        ? 3600
        : Math.round(8000 + fillRatio * 110000);

    let color: RgbaTuple;
    if (isBanned) {
      color = DECK_COLOR_TOKENS.columnBanned!;
    } else if (isDisrupted || isDepleted || fillRatio < 0.22) {
      color = DECK_COLOR_TOKENS.columnCritical!;
    } else if (fillRatio < 0.44) {
      color = DECK_COLOR_TOKENS.columnDepleted!;
    } else if (isForked && (hasSolvedTrajectory || bannedSet.size > 0)) {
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
      depleted: isDepleted,
      banned: isBanned,
      bucketHours: targetBucket * 6,
      sourceLabel,
    });

    if (isBanned) {
      cliffBeacons.push({
        nodeId: node.id,
        city: node.city,
        position: [node.lon, node.lat],
        kind: "banned",
        label: `${node.id} BYPASSED (${activeBranchId})`,
        radiusMeters: 26000,
        color: DECK_COLOR_TOKENS.bannedBeaconRing!,
      });
    } else if (isDepleted && node.role === "hub") {
      cliffBeacons.push({
        nodeId: node.id,
        city: node.city,
        position: [node.lon, node.lat],
        kind: "depleted",
        label: `${node.id} CLIFF 0t @ T+${targetBucket * 6}h`,
        radiusMeters: 28000,
        color: DECK_COLOR_TOKENS.cliffBeaconRing!,
      });
    }
  }

  return { columns, cliffBeacons };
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

function buildSeaLaneConvoys(params: {
  seaLanes: readonly SeaLaneView[];
  marineWeather: readonly NodeWeatherView[];
  waveSwellWarnM: number | null;
  selectedScenarioId: ScenarioId;
  activeSimEvents: readonly StochasticEvent[];
}): {
  seaLaneTracks: SeaLaneTrackDatum[];
  seaLaneTrips: SeaConvoyTripDatum[];
} {
  const {
    seaLanes,
    marineWeather,
    waveSwellWarnM,
    selectedScenarioId,
    activeSimEvents,
  } = params;

  const weatherByNode = new Map(marineWeather.map((obs) => [obs.node_id, obs]));
  const scenarioSeaStorm = SCENARIO_DISRUPTED_SEA.has(selectedScenarioId);
  const simStormNodes = new Set<string>();
  for (const ev of activeSimEvents) {
    if (ev.event_type === "MARINE_STORM" || ev.event_type === "PORT_STRIKE") {
      for (const nid of ev.affected_node_ids) {
        simStormNodes.add(nid);
      }
    }
  }

  const seaLaneTracks: SeaLaneTrackDatum[] = [];
  const seaLaneTrips: SeaConvoyTripDatum[] = [];

  for (const lane of seaLanes) {
    if (lane.coordinates.length < 2) {
      continue;
    }
    const srcW = weatherByNode.get(lane.source_node_id);
    const dstW = weatherByNode.get(lane.target_node_id);
    const maxWave = Math.max(srcW?.wave_height_m ?? -1, dstW?.wave_height_m ?? -1);
    const resolvedWave = maxWave >= 0 ? maxWave : null;
    const maxGust = Math.max(srcW?.wind_gusts_kmh ?? -1, dstW?.wind_gusts_kmh ?? -1);
    const resolvedGust = maxGust >= 0 ? maxGust : null;

    const stormFractured =
      Boolean(srcW?.storm_alert || dstW?.storm_alert) ||
      simStormNodes.has(lane.source_node_id) ||
      simStormNodes.has(lane.target_node_id) ||
      (scenarioSeaStorm &&
        lane.basin === "MEDITERRANEAN" &&
        (lane.source_node_id === "TERM-CAR" ||
          lane.target_node_id === "TERM-CAR" ||
          lane.source_node_id === "TERM-TAR"));

    const elevatedSwell =
      !stormFractured &&
      resolvedWave !== null &&
      waveSwellWarnM !== null &&
      resolvedWave >= waveSwellWarnM;

    seaLaneTracks.push({
      edgeId: lane.edge_id,
      sourceNodeId: lane.source_node_id,
      targetNodeId: lane.target_node_id,
      corridor: lane.corridor,
      basin: lane.basin,
      path: lane.coordinates,
      stormFractured,
      elevatedSwell,
      waveHeightM: resolvedWave,
      windGustsKmh: resolvedGust,
    });

    // Keep maritime convoy count lean (1-2 vessels per lane) for guaranteed 60 fps on 19 sea lanes
    const convoyCount = stormFractured ? 1 : 2;
    const travelSpan = stormFractured ? 128 : 92;
    const baseSeed = stableHash(lane.edge_id) % TRIP_LOOP_LENGTH;
    const baseTimestamps = buildArcLengthTimestamps(lane.coordinates, 0, travelSpan);

    for (let slot = 0; slot < convoyCount; slot += 1) {
      const phaseOffset =
        (baseSeed + Math.round((slot * TRIP_LOOP_LENGTH) / convoyCount)) %
        TRIP_LOOP_LENGTH;
      for (const wrapShift of [-TRIP_LOOP_LENGTH, 0, TRIP_LOOP_LENGTH]) {
        const shiftedStart = phaseOffset + wrapShift;
        const shiftedEnd = shiftedStart + travelSpan;
        if (
          shiftedEnd < -TRIP_TRAIL_LENGTH ||
          shiftedStart > TRIP_LOOP_LENGTH + TRIP_TRAIL_LENGTH
        ) {
          continue;
        }
        seaLaneTrips.push({
          id: `sea-${lane.edge_id}-${slot}-${wrapShift}`,
          edgeId: lane.edge_id,
          corridor: lane.corridor,
          basin: lane.basin,
          sourceNodeId: lane.source_node_id,
          targetNodeId: lane.target_node_id,
          stormFractured,
          elevatedSwell,
          waveHeightM: resolvedWave,
          path: lane.coordinates,
          timestamps: baseTimestamps.map((t) => t + shiftedStart),
        });
      }
    }
  }

  return { seaLaneTracks, seaLaneTrips };
}

function buildPortQueuesAndStormOverlay(params: {
  marineWeather: readonly NodeWeatherView[];
  waveSwellWarnM: number;
  disruptedNodeId: string;
  selectedScenarioId: ScenarioId;
  activeBucketIndex: number;
  activeSimEvents: readonly StochasticEvent[];
}): {
  portQueues: PortQueueDatum[];
  stormCells: StormOverlayDatum[];
} {
  const {
    marineWeather,
    waveSwellWarnM,
    disruptedNodeId,
    selectedScenarioId,
    activeBucketIndex,
    activeSimEvents,
  } = params;
  const weatherByNode = new Map(marineWeather.map((w) => [w.node_id, w]));
  const simByNode = new Map<string, StochasticEvent>();
  for (const ev of activeSimEvents) {
    for (const nid of ev.affected_node_ids) {
      simByNode.set(nid, ev);
    }
  }

  const portQueues: PortQueueDatum[] = [];
  const stormCells: StormOverlayDatum[] = [];
  const scenarioSeaStorm = SCENARIO_DISRUPTED_SEA.has(selectedScenarioId);

  for (const node of IBERIAN_NODES) {
    if (!node.coastal) {
      continue;
    }
    const obs = weatherByNode.get(node.id);
    const simEv = simByNode.get(node.id);
    const isDisrupted = node.id === disruptedNodeId;
    const isMedStormNode =
      scenarioSeaStorm &&
      (node.id === "TERM-CAR" || node.id === "HUB-VAL" || node.id === "TERM-TAR");
    const wave = obs?.wave_height_m ?? (isMedStormNode ? 3.8 : 1.4);
    const gust = obs?.wind_gusts_kmh ?? (isMedStormNode ? 82 : 28);
    const hasStorm =
      Boolean(obs?.storm_alert) ||
      simEv?.event_type === "MARINE_STORM" ||
      (isMedStormNode && activeBucketIndex >= 1);

    const hasStrikeOrCustoms =
      simEv?.event_type === "PORT_STRIKE" ||
      simEv?.event_type === "CUSTOMS_INSPECTION";

    const bucketPressure = Math.min(3, Math.floor(activeBucketIndex / 4));
    let vesselsWaiting = 1 + (stableHash(node.id) % 2);
    let cause = "Nominal berth rotation";
    if (hasStrikeOrCustoms) {
      vesselsWaiting = 6 + bucketPressure;
      cause = `${simEv!.event_type} backlog`;
    } else if (isDisrupted || hasStorm) {
      vesselsWaiting = 4 + bucketPressure;
      cause = hasStorm ? `Storm hold (${wave.toFixed(1)} m wave)` : "Terminal outage queue";
    } else if (wave >= waveSwellWarnM) {
      vesselsWaiting = 3;
      cause = `Elevated swell (${wave.toFixed(1)} m)`;
    }

    const severity: PortQueueDatum["severity"] =
      vesselsWaiting >= 5 ? "critical" : vesselsWaiting >= 3 ? "congested" : "nominal";

    // Offset slightly seaward so queue badge sits beside the 3D inventory column
    const offshoreLonOffset = node.lon < -4 ? -0.18 : 0.18;
    const offshoreLatOffset = node.lat > 42.5 ? 0.14 : -0.1;

    portQueues.push({
      nodeId: node.id,
      city: node.city,
      country: node.country,
      position: [node.lon + offshoreLonOffset, node.lat + offshoreLatOffset],
      vesselsWaiting,
      avgWaitHours: Math.round(vesselsWaiting * 3.4 * 10) / 10,
      severity,
      radiusMeters: 6800 + vesselsWaiting * 1900,
      color:
        severity === "critical"
          ? DECK_COLOR_TOKENS.portQueueCritical!
          : severity === "congested"
            ? DECK_COLOR_TOKENS.portQueueCongested!
            : DECK_COLOR_TOKENS.portQueueNominal!,
      cause,
    });

    if (hasStorm || wave >= waveSwellWarnM) {
      const basin =
        node.lon < -6
          ? "ATLANTIC"
          : node.lat > 42.5
            ? "CANTABRIC"
            : "MEDITERRANEAN";
      stormCells.push({
        id: `storm-${node.id}`,
        nodeId: node.id,
        city: node.city,
        basin,
        position: [node.lon + offshoreLonOffset * 1.4, node.lat + offshoreLatOffset * 1.2],
        waveHeightM: Math.round(wave * 10) / 10,
        windGustsKmh: Math.round(gust),
        isStorm: hasStorm,
        radiusMeters: hasStorm ? 64000 : 42000,
        fillColor: hasStorm
          ? DECK_COLOR_TOKENS.stormCellFill!
          : DECK_COLOR_TOKENS.stormSwellFill!,
        strokeColor: hasStorm
          ? DECK_COLOR_TOKENS.stormCellStroke!
          : DECK_COLOR_TOKENS.stormSwellStroke!,
      });
    }
  }

  return { portQueues, stormCells };
}

function buildHubInventoryTtbLabels(params: {
  columns: readonly InventoryColumnDatum[];
  selectedScenarioId: ScenarioId;
  activeBucketIndex: number;
  cascadeMode: CascadeCompareMode;
  disruptedNodeId: string;
  spotlightNodeId: string | null;
}): HubLabelDatum[] {
  const {
    columns,
    selectedScenarioId,
    activeBucketIndex,
    cascadeMode,
    disruptedNodeId,
    spotlightNodeId,
  } = params;
  const profile = SCENARIO_CASCADE_PROFILES[selectedScenarioId];
  const currentHours = activeBucketIndex * CASCADE_STEP_HOURS;
  const labels: HubLabelDatum[] = [];

  for (const col of columns) {
    const isWatchHub = col.nodeId === profile.watchHubId;
    const isSpotlight = col.nodeId === spotlightNodeId;
    const isImportant =
      col.disrupted ||
      col.depleted ||
      col.banned ||
      isWatchHub ||
      isSpotlight ||
      col.fillRatio < 0.45;

    // Keep labels surgical: show full stock + TTB on at-risk/watch/disrupted/PT anchor hubs
    const isRegionalAnchor =
      col.nodeId === "HUB-MAD" ||
      col.nodeId === "HUB-LIS" ||
      col.nodeId === "TERM-SIN" ||
      col.nodeId === "HUB-BAR" ||
      col.nodeId === "TERM-BIL";

    if (!isImportant && !isRegionalAnchor) {
      continue;
    }

    let ttbHours: number | null = null;
    if (col.banned) {
      ttbHours = null;
    } else if (col.depleted) {
      ttbHours = 0;
    } else if (isWatchHub && cascadeMode === "no_action") {
      ttbHours = Math.max(0, profile.depletionBucketIndex * CASCADE_STEP_HOURS - currentHours);
    } else if (col.fillRatio < 0.5) {
      ttbHours = Math.max(6, Math.round(col.fillRatio * 48));
    }

    const suffix = col.banned
      ? "BYPASS"
      : col.depleted
        ? "CLIFF 0t"
        : ttbHours !== null
          ? `${Math.round(col.tonnes)}t · TTB ${ttbHours}h`
          : `${Math.round(col.tonnes)}t`;

    const color =
      col.disrupted || col.depleted || (ttbHours !== null && ttbHours <= 12)
        ? DECK_COLOR_TOKENS.labelCritical!
        : col.banned || col.fillRatio < 0.44 || isSpotlight
          ? DECK_COLOR_TOKENS.labelWarn!
          : DECK_COLOR_TOKENS.labelInk!;

    labels.push({
      nodeId: col.nodeId,
      city: col.city,
      position: [col.position[0], col.position[1] + 0.22],
      text: `${col.nodeId} · ${suffix}`,
      color,
      priority:
        col.nodeId === disruptedNodeId || col.depleted || isSpotlight
          ? 3
          : isWatchHub || col.banned
            ? 2
            : 1,
      timeToBreachHours: ttbHours,
    });
  }

  return labels;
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
  const bannedNodeIds = input.bannedNodeIds ?? [];
  const activeSimEvents = input.activeSimEvents ?? [];
  const effectiveBucket = clampBucketIndex(input.activeBucketIndex ?? 0);
  const effectiveMode: CascadeCompareMode = input.cascadeMode ?? "no_action";
  const waveSwellWarnM = input.telemetry?.thresholds?.wave_swell_warn_m ?? 2.52;

  const seaLanesSource: readonly SeaLaneView[] =
    input.telemetry?.sea_lanes && input.telemetry.sea_lanes.length > 0
      ? input.telemetry.sea_lanes
      : FALLBACK_SEA_LANES;

  const { tracks, trips, ghostTrails, spatialDiffSummary } =
    buildOsrmTripsAndTracks({
      osrmRoutes,
      disruptedNodeId: input.disruptedNodeId,
      streamState: input.streamState,
      activeBranchId: input.activeBranchId,
      activePlan: input.activePlan,
      cascadeMode: input.cascadeMode,
      v1BaselinePlan: input.v1BaselinePlan,
      bannedNodeIds,
    });
  const { seaArcs, stormFracturedCount } = buildSeaCabotageArcs(
    marineWeather,
    input.telemetry?.thresholds?.wave_swell_warn_m ?? null,
    input.selectedScenarioId,
    input.contradictions,
    input.streamState,
  );
  const { seaLaneTracks, seaLaneTrips } = buildSeaLaneConvoys({
    seaLanes: seaLanesSource,
    marineWeather,
    waveSwellWarnM: input.telemetry?.thresholds?.wave_swell_warn_m ?? null,
    selectedScenarioId: input.selectedScenarioId,
    activeSimEvents,
  });
  const { portQueues, stormCells } = buildPortQueuesAndStormOverlay({
    marineWeather,
    waveSwellWarnM,
    disruptedNodeId: input.disruptedNodeId,
    selectedScenarioId: input.selectedScenarioId,
    activeBucketIndex: effectiveBucket,
    activeSimEvents,
  });
  const { columns, cliffBeacons } = buildInventoryColumnsAndBeacons({
    telemetry: input.telemetry,
    selectedScenarioId: input.selectedScenarioId,
    disruptedNodeId: input.disruptedNodeId,
    streamState: input.streamState,
    activeBranchId: input.activeBranchId,
    activePlan: input.activePlan,
    activeBucketIndex: input.activeBucketIndex,
    cascadeMode: input.cascadeMode,
    bannedNodeIds,
  });
  const hubLabels = buildHubInventoryTtbLabels({
    columns,
    selectedScenarioId: input.selectedScenarioId,
    activeBucketIndex: effectiveBucket,
    cascadeMode: effectiveMode,
    disruptedNodeId: input.disruptedNodeId,
    spotlightNodeId: input.spotlightNodeId ?? null,
  });

  if (input.previewImpactNodeId) {
    const previewNode = NODE_LOOKUP.get(input.previewImpactNodeId);
    if (previewNode) {
      cliffBeacons.push({
        nodeId: previewNode.id,
        city: previewNode.city,
        position: [previewNode.lon, previewNode.lat],
        kind: "impact_preview",
        label: `IMPACT PREVIEW · ${previewNode.id}`,
        radiusMeters: 34000,
        color: DECK_COLOR_TOKENS.columnForkHealthy!,
      });
    }
  }
  if (input.spotlightNodeId) {
    const spotNode = NODE_LOOKUP.get(input.spotlightNodeId);
    if (spotNode) {
      cliffBeacons.push({
        nodeId: spotNode.id,
        city: spotNode.city,
        position: [spotNode.lon, spotNode.lat],
        kind: "sim_event",
        label: `LIVE EVENT · ${spotNode.id}`,
        radiusMeters: 36000,
        color: DECK_COLOR_TOKENS.simEventSpotlight!,
      });
    }
  }
  const { dgtPins, dgtPulsePins } = buildDgtPins(
    input.telemetry,
    input.selectedScenarioId,
    input.streamState,
    input.contradictions,
  );

  return {
    tracks,
    ghostTrails,
    spatialDiffSummary,
    trips,
    seaArcs,
    seaLaneTracks,
    seaLaneTrips,
    portQueues,
    stormCells,
    hubLabels,
    columns,
    cliffBeacons,
    dgtPins,
    dgtPulsePins,
    stormFracturedCount,
  };
}
