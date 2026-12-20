import type { ScenarioId } from "@/types/control-tower";

export interface IberianNodeFeature {
  id: string;
  city: string;
  role: "terminal" | "hub";
  lon: number;
  lat: number;
}

export interface IberianCorridorFeature {
  id: string;
  source: string;
  target: string;
  mode: "LAND" | "SEA";
  coordinates: [number, number][];
}

export const IBERIAN_NODES: readonly IberianNodeFeature[] = [
  { id: "TERM-CAR", city: "Cartagena", role: "terminal", lon: -0.986, lat: 37.605 },
  { id: "TERM-TAR", city: "Tarragona", role: "terminal", lon: 1.245, lat: 41.118 },
  { id: "TERM-HUE", city: "Huelva", role: "terminal", lon: -6.944, lat: 37.261 },
  { id: "TERM-PUE", city: "Puertollano", role: "terminal", lon: -4.107, lat: 38.687 },
  { id: "TERM-BIL", city: "Bilbao", role: "terminal", lon: -2.935, lat: 43.263 },
  { id: "HUB-MAD", city: "Madrid", role: "hub", lon: -3.561, lat: 40.423 },
  { id: "HUB-VAL", city: "Valencia", role: "hub", lon: -0.228, lat: 39.654 },
  { id: "HUB-ZAR", city: "Zaragoza", role: "hub", lon: -0.889, lat: 41.648 },
] as const;

const NODE_MAP = new Map<string, IberianNodeFeature>(
  IBERIAN_NODES.map((node) => [node.id, node]),
);

function landArc(sourceId: string, targetId: string, via?: [number, number]): IberianCorridorFeature {
  const src = NODE_MAP.get(sourceId)!;
  const dst = NODE_MAP.get(targetId)!;
  const coords: [number, number][] = via
    ? [
        [src.lon, src.lat],
        via,
        [dst.lon, dst.lat],
      ]
    : [
        [src.lon, src.lat],
        [dst.lon, dst.lat],
      ];
  return {
    id: `${sourceId}_${targetId}_LAND`,
    source: sourceId,
    target: targetId,
    mode: "LAND",
    coordinates: coords,
  };
}

/**
 * Canonical Iberian 2-echelon corridors matching src/control_tower/synthetic/network.py:
 * Cartagena-Tarragona coastal ring, Puertollano strategic pivot, Ebro backbone, Atlantic lifeline.
 */
export const IBERIAN_CORRIDORS: readonly IberianCorridorFeature[] = [
  // Coastal & Levant inland highways (AP-7 / A-3)
  landArc("TERM-CAR", "HUB-VAL", [-0.52, 38.62]),
  landArc("TERM-TAR", "HUB-VAL", [0.42, 40.38]),
  landArc("HUB-VAL", "HUB-MAD", [-1.95, 39.96]),
  // Puertollano pivot
  landArc("TERM-PUE", "HUB-MAD", [-3.85, 39.55]),
  landArc("TERM-PUE", "HUB-VAL", [-2.12, 39.12]),
  landArc("TERM-PUE", "HUB-ZAR", [-2.45, 40.28]),
  // Ebro low-carbon rail backbone
  landArc("TERM-TAR", "HUB-ZAR", [0.22, 41.48]),
  landArc("TERM-BIL", "HUB-ZAR", [-1.92, 42.42]),
  landArc("HUB-ZAR", "HUB-MAD", [-2.25, 41.05]),
  // Atlantic lifeline
  landArc("TERM-HUE", "HUB-MAD", [-5.42, 38.82]),
  landArc("TERM-HUE", "TERM-PUE", [-5.48, 37.98]),
  // Mediterranean SEA cabotage (offshore curved waypoints)
  {
    id: "TERM-CAR_HUB-VAL_SEA",
    source: "TERM-CAR",
    target: "HUB-VAL",
    mode: "SEA",
    coordinates: [
      [-0.986, 37.605],
      [0.35, 38.05],
      [0.58, 38.88],
      [-0.228, 39.654],
    ],
  },
  {
    id: "HUB-VAL_TERM-TAR_SEA",
    source: "HUB-VAL",
    target: "TERM-TAR",
    mode: "SEA",
    coordinates: [
      [-0.228, 39.654],
      [0.82, 40.02],
      [1.38, 40.62],
      [1.245, 41.118],
    ],
  },
  // Atlantic SEA cabotage (Huelva -> Bilbao around Portugal/Galicia)
  {
    id: "TERM-HUE_TERM-BIL_SEA",
    source: "TERM-HUE",
    target: "TERM-BIL",
    mode: "SEA",
    coordinates: [
      [-6.944, 37.261],
      [-9.35, 37.05],
      [-9.85, 39.85],
      [-9.55, 43.35],
      [-5.95, 43.95],
      [-2.935, 43.263],
    ],
  },
] as const;

export const SCENARIO_DISRUPTED_SEA: ReadonlySet<ScenarioId> = new Set([
  "S1",
  "S2",
]);

export const MAP_STYLE_URL =
  "https://basemaps.cartocdn.com/gl/dark-matter-nolabels-gl-style/style.json";

export const IBERIA_INITIAL_CAMERA = {
  center: [-3.1, 39.75] as [number, number],
  zoom: 5.75,
  pitch: 46,
  bearing: -5,
} as const;

/**
 * WebGL paint palette derived from tokens.css (Surgical Carbon / SpaceX-Rim).
 * Kept in one isolated module so React/CSS surfaces never embed literal color codes.
 */
export const MAP_PAINT_TOKENS = {
  landBase: "rgba(215, 222, 232, 0.24)",
  landActive: "rgba(96, 188, 240, 0.52)",
  seaBase: "rgba(96, 188, 240, 0.28)",
  seaFractured: "rgba(239, 68, 68, 0.56)",
  terminalFill: "#EFF0EE",
  hubFill: "#60BCF0",
  disruptedFill: "#EF4444",
  disruptedHalo: "rgba(239, 68, 68, 0.20)",
  haloStroke: "#08090B",
  labelInk: "#E2E6EC",
  labelDisrupted: "#FCA5A5",
} as const;

export type RgbaTuple = [number, number, number, number];

/**
 * Isolated RGBA WebGL color tokens for Deck.gl layers (Surgical Carbon / Rim).
 * Keeps React/CSS components free of hardcoded color literals.
 */
export const DECK_COLOR_TOKENS: Record<string, RgbaTuple> = {
  osrmTrackBase: [188, 198, 212, 42],
  osrmTrackActive: [96, 188, 240, 118],
  osrmTrackForkActive: [52, 211, 153, 185],
  osrmTrackDisrupted: [239, 68, 68, 95],
  ghostV1Trail: [203, 213, 225, 132],
  ghostV1TrailRemoved: [226, 232, 240, 210],
  tripTruckNominal: [228, 233, 240, 220],
  tripTruckSurge: [245, 166, 35, 245],
  tripRailActive: [96, 188, 240, 245],
  tripForkActive: [52, 211, 153, 250],
  tripDisrupted: [239, 68, 68, 150],
  seaArcCalmSource: [56, 162, 224, 215],
  seaArcCalmTarget: [148, 218, 255, 235],
  seaArcWarnSource: [245, 158, 11, 225],
  seaArcWarnTarget: [251, 191, 36, 215],
  seaArcFractureSource: [239, 68, 68, 248],
  seaArcFractureTarget: [245, 158, 11, 235],
  seaArcFractureBridge: [239, 68, 68, 78],
  columnTerminal: [212, 220, 232, 195],
  columnHub: [96, 188, 240, 205],
  columnDepleted: [245, 158, 11, 232],
  columnCritical: [239, 68, 68, 242],
  columnBanned: [120, 130, 145, 155],
  columnForkHealthy: [52, 211, 153, 225],
  columnStroke: [10, 12, 16, 240],
  cliffBeaconRing: [239, 68, 68, 225],
  bannedBeaconRing: [226, 232, 240, 205],
  dgtNegro: [239, 68, 68, 248],
  dgtRojo: [245, 158, 11, 240],
  dgtNaranja: [251, 191, 36, 185],
  dgtAmarillo: [148, 163, 184, 138],
  dgtBlanco: [148, 163, 184, 110],
  dgtPulseRing: [239, 68, 68, 160],
  dgtStroke: [8, 9, 11, 235],
};

export interface SeaCabotageArcSpec {
  id: string;
  label: string;
  basin: "MEDITERRANEAN" | "ATLANTIC";
  sourceNodeId: string;
  targetNodeId: string;
  sourcePosition: [number, number];
  targetPosition: [number, number];
  /** Offshore fracture endpoints when Open-Meteo storm breaks the sea arc */
  fracturePointA: [number, number];
  fracturePointB: [number, number];
  tilt: number;
  height: number;
}

export const SEA_CABOTAGE_ARCS: readonly SeaCabotageArcSpec[] = [
  {
    id: "SEA-CAR-VAL",
    label: "Cartagena -> Valencia Cabotage",
    basin: "MEDITERRANEAN",
    sourceNodeId: "TERM-CAR",
    targetNodeId: "HUB-VAL",
    sourcePosition: [-0.986, 37.605],
    targetPosition: [-0.228, 39.654],
    fracturePointA: [0.34, 38.22],
    fracturePointB: [0.46, 39.02],
    tilt: 26,
    height: 0.46,
  },
  {
    id: "SEA-VAL-TAR",
    label: "Valencia -> Tarragona Cabotage",
    basin: "MEDITERRANEAN",
    sourceNodeId: "HUB-VAL",
    targetNodeId: "TERM-TAR",
    sourcePosition: [-0.228, 39.654],
    targetPosition: [1.245, 41.118],
    fracturePointA: [0.76, 40.06],
    fracturePointB: [1.14, 40.64],
    tilt: 24,
    height: 0.42,
  },
  {
    id: "SEA-HUE-ATL-SOUTH",
    label: "Huelva -> Cape Finisterre Atlantic Leg",
    basin: "ATLANTIC",
    sourceNodeId: "TERM-HUE",
    targetNodeId: "TERM-BIL",
    sourcePosition: [-6.944, 37.261],
    targetPosition: [-9.65, 42.95],
    fracturePointA: [-9.45, 39.4],
    fracturePointB: [-9.85, 41.4],
    tilt: -38,
    height: 0.36,
  },
  {
    id: "SEA-ATL-NORTH-BIL",
    label: "Cape Finisterre -> Bilbao Cantabrian Leg",
    basin: "ATLANTIC",
    sourceNodeId: "TERM-HUE",
    targetNodeId: "TERM-BIL",
    sourcePosition: [-9.65, 42.95],
    targetPosition: [-2.935, 43.263],
    fracturePointA: [-7.4, 43.75],
    fracturePointB: [-5.1, 43.85],
    tilt: 32,
    height: 0.34,
  },
] as const;

/** Scenario-to-corridor map for SSE-reactive DGT DATEX II pin pulsing. */
export const SCENARIO_DGT_CORRIDORS: Record<ScenarioId, readonly string[]> = {
  S1: ["AP-7", "A-30", "A-3", "A-4"],
  S2: ["AP-7", "AP-2", "A-2", "AP-68"],
  S3: ["A-4", "A-3", "A-2", "A-42"],
  S4: ["A-66", "A-5", "A-4"],
  S5: ["AP-68", "AP-1", "A-1", "A-2"],
};
