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
  landBase: "rgba(215, 222, 232, 0.36)",
  landActive: "rgba(96, 188, 240, 0.88)",
  seaBase: "rgba(96, 188, 240, 0.52)",
  seaFractured: "rgba(239, 68, 68, 0.94)",
  terminalFill: "#EFF0EE",
  hubFill: "#60BCF0",
  disruptedFill: "#EF4444",
  disruptedHalo: "rgba(239, 68, 68, 0.20)",
  haloStroke: "#08090B",
  labelInk: "#E2E6EC",
  labelDisrupted: "#FCA5A5",
} as const;
