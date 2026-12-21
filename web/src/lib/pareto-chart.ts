import type {
  ParetoAnchor,
  ParetoBranchSnapshot,
  ParetoPointSummary,
  RiskEnvelope,
  ScenarioId,
  StructuredUnlockActionPayload,
  UnlockMoveSummary,
} from "@/types/control-tower";

export type ParetoProjectionMode = "2d_z" | "iso_3d";
export type ParetoDelayMetric = "sla_delay" | "weighted_transit";

export const PARETO_SVG_WIDTH = 420;
export const PARETO_SVG_HEIGHT = 248;

export const PLOT_2D_BOUNDS = {
  left: 58,
  right: 398,
  top: 22,
  bottom: 204,
} as const;

export const ISO_CUBE = {
  originX: 210,
  originY: 148,
  exX: 126,
  exY: 36,
  eyX: -126,
  eyY: 36,
  ezX: 0,
  ezY: -108,
} as const;

export interface AxisDomain {
  min: number;
  max: number;
  ticks: number[];
}

export interface PlottedParetoNode {
  planId: string;
  anchor: ParetoAnchor;
  anchorLabel: string;
  rawCostEur: number;
  effectiveCostEur: number;
  delayMetricValue: number;
  slaDelayHours: number;
  weightedTransitHours: number | null;
  scope3Tco2e: number;
  vipCliffsTriggered: string[];
  x: number;
  y: number;
  floorX: number;
  floorY: number;
  radius: number;
  carbonNorm: number;
  carbonColorVar: string;
  isGhost: boolean;
  point: ParetoPointSummary;
}

export interface FrontierShiftDelta {
  fromBranchId: string;
  toBranchId: string;
  fromX: number;
  fromY: number;
  toX: number;
  toY: number;
  deltaCostEur: number;
  deltaDelayHours: number;
  deltaScope3Tco2e: number;
}

export interface UnlockPreviewProjection {
  waiverId: string;
  clauseId: string;
  label: string;
  fromX: number;
  fromY: number;
  toX: number;
  toY: number;
  projectedCostEur: number;
  netRoiEur: number;
  polyline: string;
  points: { x: number; y: number }[];
}

export interface IsoCubeGuide {
  origin: [number, number];
  xEnd: [number, number];
  yEnd: [number, number];
  zEnd: [number, number];
  xyEnd: [number, number];
  xzEnd: [number, number];
  yzEnd: [number, number];
  xyzEnd: [number, number];
  floorGridLines: { x1: number; y1: number; x2: number; y2: number }[];
}

export interface ParetoRiskBandGeometry {
  seed: number;
  nScenarios: number;
  costP50: number;
  costP90: number;
  var95Eur: number;
  var95LossEur: number;
  delayP50: number;
  delayP90: number;
  carbonP50: number;
  carbonP90: number;
  p50Point: { x: number; y: number };
  p90Point: { x: number; y: number };
  /** 2D+Z shaded P50-P90 uncertainty rectangle. */
  bandRect: { x: number; y: number; width: number; height: number };
  /** 2D+Z VaR 95% vertical threshold line x-coordinate. */
  var95X: number;
  /** 3D ISO projected floor footprint (Cost P50..P90 x Delay P50..P90). */
  isoFloorPolygon: string;
  /** 3D ISO projected P50 elevation face (Scope 3 P50). */
  isoP50FacePolygon: string;
  /** 3D ISO projected P90 ceiling face (Scope 3 P90). */
  isoP90FacePolygon: string;
  /** 3D ISO corner struts connecting P50 -> P90 faces. */
  isoPillars: { x1: number; y1: number; x2: number; y2: number }[];
}

export interface ParetoPlotModel {
  projection: ParetoProjectionMode;
  delayMetric: ParetoDelayMetric;
  delayAxisLabel: string;
  costDomain: AxisDomain;
  delayDomain: AxisDomain;
  carbonDomain: AxisDomain;
  activeNodes: PlottedParetoNode[];
  ghostNodes: PlottedParetoNode[];
  activePolyline: string;
  ghostPolyline: string;
  shiftDelta: FrontierShiftDelta | null;
  unlockPreview: UnlockPreviewProjection | null;
  riskBand: ParetoRiskBandGeometry | null;
  isoCube: IsoCubeGuide;
  appliedReliefEur: number;
}

export interface RankedUnlockMove {
  rank: number;
  move: UnlockMoveSummary;
  mechanismLabel: string;
  roiLabel: string;
  isRescue: boolean;
  actionPayload: StructuredUnlockActionPayload;
}

export interface QuickTimeTravelChip {
  id: string;
  label: string;
  command: string;
  category: "ban_node" | "ban_mode" | "unlock";
}

export function formatAnchorLabel(anchor: ParetoAnchor): string {
  switch (anchor) {
    case "MIN_COST":
      return "Min Cost";
    case "MIN_DELAY":
      return "Min Delay";
    case "PROTECT_VIP":
      return "Protect VIP";
    case "MIN_CARBON":
      return "Min Carbon";
    case "BALANCED":
    default:
      return "Balanced";
  }
}

export function formatCompactEur(value: number): string {
  const sign = value < 0 ? "-" : "";
  const abs = Math.abs(value);
  if (abs >= 1_000_000) {
    return `${sign}€${(abs / 1_000_000).toFixed(2)}M`;
  }
  if (abs >= 10_000) {
    return `${sign}€${(abs / 1_000).toFixed(1)}k`;
  }
  if (abs >= 1_000) {
    return `${sign}€${(abs / 1_000).toFixed(2)}k`;
  }
  return `${sign}€${Math.round(abs)}`;
}

export function formatSignedEur(value: number): string {
  const rounded = Math.round(value);
  const formatted = new Intl.NumberFormat("en-IE", {
    style: "currency",
    currency: "EUR",
    maximumFractionDigits: 0,
  }).format(Math.abs(rounded));
  if (rounded > 0) {
    return `+${formatted}`;
  }
  if (rounded < 0) {
    return `−${formatted}`;
  }
  return formatted;
}

/**
 * Determine whether an applied unlock's contractual relief (e.g., Force Majeure
 * legal waiver) is additive on top of MILP transport cost or already absorbed
 * into the solver's total_cost_eur. Prevents double-counting across waivers.
 */
export function resolveEffectiveBranchReliefEur(
  points: readonly ParetoPointSummary[],
  appliedUnlock: UnlockMoveSummary | null,
): number {
  if (!appliedUnlock || appliedUnlock.net_roi_eur <= 0 || points.length === 0) {
    return 0;
  }
  const minPlanCost = Math.min(...points.map((pt) => pt.total_cost_eur));
  if (
    typeof appliedUnlock.baseline_cost_eur === "number" &&
    Number.isFinite(appliedUnlock.baseline_cost_eur)
  ) {
    const solverObservedDrop = appliedUnlock.baseline_cost_eur - minPlanCost;
    if (solverObservedDrop >= appliedUnlock.net_roi_eur * 0.5) {
      return 0;
    }
  }
  return appliedUnlock.net_roi_eur;
}

function buildPaddedDomain(
  values: readonly number[],
  options: { floorZero?: boolean; minSpan?: number; tickCount?: number },
): AxisDomain {
  const tickCount = options.tickCount ?? 4;
  const minSpan = options.minSpan ?? 1;
  const finite = values.filter((v) => Number.isFinite(v));

  if (finite.length === 0) {
    const max = minSpan;
    return {
      min: 0,
      max,
      ticks: Array.from({ length: tickCount }, (_, i) => (max * i) / (tickCount - 1)),
    };
  }

  let rawMin = Math.min(...finite);
  let rawMax = Math.max(...finite);
  const rawSpan = rawMax - rawMin;

  if (rawSpan < 1e-6) {
    const pad = Math.max(Math.abs(rawMin) * 0.12, minSpan * 0.5);
    rawMin = options.floorZero ? Math.max(0, rawMin - pad) : rawMin - pad;
    rawMax = rawMax + pad;
  } else {
    const pad = rawSpan * 0.12;
    rawMin = options.floorZero ? Math.max(0, rawMin - pad) : rawMin - pad;
    rawMax = rawMax + pad;
  }

  if (rawMax - rawMin < 1e-6) {
    rawMax = rawMin + minSpan;
  }

  const ticks = Array.from(
    { length: tickCount },
    (_, i) => rawMin + ((rawMax - rawMin) * i) / (tickCount - 1),
  );

  return { min: rawMin, max: rawMax, ticks };
}

function normalizeValue(value: number, domain: AxisDomain): number {
  const span = domain.max - domain.min;
  if (span <= 1e-9 || !Number.isFinite(value)) {
    return 0.5;
  }
  return Math.max(0, Math.min(1, (value - domain.min) / span));
}

function selectDelayMetric(
  allPoints: readonly ParetoPointSummary[],
): ParetoDelayMetric {
  const hasNonZeroSlaDelay = allPoints.some(
    (pt) => Number.isFinite(pt.total_delay_hours) && pt.total_delay_hours > 0.01,
  );
  if (hasNonZeroSlaDelay) {
    return "sla_delay";
  }
  const transitValues = allPoints
    .map((pt) => pt.weighted_transit_hours)
    .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  if (transitValues.length >= 2) {
    const spread = Math.max(...transitValues) - Math.min(...transitValues);
    if (spread > 0.01) {
      return "weighted_transit";
    }
  }
  return "sla_delay";
}

function readDelayMetricValue(
  point: ParetoPointSummary,
  metric: ParetoDelayMetric,
): number {
  if (
    metric === "weighted_transit" &&
    typeof point.weighted_transit_hours === "number" &&
    Number.isFinite(point.weighted_transit_hours)
  ) {
    return point.weighted_transit_hours;
  }
  return Number.isFinite(point.total_delay_hours) ? point.total_delay_hours : 0;
}

function sortFrontierPoints(
  points: readonly ParetoPointSummary[],
  delayMetric: ParetoDelayMetric,
  reliefEur: number,
): ParetoPointSummary[] {
  return [...points].sort((a, b) => {
    const costDiff =
      Math.max(0, a.total_cost_eur - reliefEur) -
      Math.max(0, b.total_cost_eur - reliefEur);
    if (Math.abs(costDiff) > 1e-4) {
      return costDiff;
    }
    const delayDiff =
      readDelayMetricValue(a, delayMetric) - readDelayMetricValue(b, delayMetric);
    if (Math.abs(delayDiff) > 1e-4) {
      return delayDiff;
    }
    const carbonDiff = a.total_scope3_tco2e - b.total_scope3_tco2e;
    if (Math.abs(carbonDiff) > 1e-4) {
      return carbonDiff;
    }
    return a.plan_id.localeCompare(b.plan_id);
  });
}

function projectPoint(
  projection: ParetoProjectionMode,
  uCost: number,
  vDelay: number,
  wCarbon: number,
): { x: number; y: number; floorX: number; floorY: number } {
  if (projection === "iso_3d") {
    const floorX =
      ISO_CUBE.originX + uCost * ISO_CUBE.exX + vDelay * ISO_CUBE.eyX;
    const floorY =
      ISO_CUBE.originY + uCost * ISO_CUBE.exY + vDelay * ISO_CUBE.eyY;
    const x = floorX + wCarbon * ISO_CUBE.ezX;
    const y = floorY + wCarbon * ISO_CUBE.ezY;
    return { x, y, floorX, floorY };
  }

  const x =
    PLOT_2D_BOUNDS.left + uCost * (PLOT_2D_BOUNDS.right - PLOT_2D_BOUNDS.left);
  const y =
    PLOT_2D_BOUNDS.bottom -
    vDelay * (PLOT_2D_BOUNDS.bottom - PLOT_2D_BOUNDS.top);
  return { x, y, floorX: x, floorY: PLOT_2D_BOUNDS.bottom };
}

function buildIsoCubeGuide(): IsoCubeGuide {
  const p = (u: number, v: number, w: number): [number, number] => [
    ISO_CUBE.originX + u * ISO_CUBE.exX + v * ISO_CUBE.eyX + w * ISO_CUBE.ezX,
    ISO_CUBE.originY + u * ISO_CUBE.exY + v * ISO_CUBE.eyY + w * ISO_CUBE.ezY,
  ];

  const floorGridLines: { x1: number; y1: number; x2: number; y2: number }[] = [];
  for (const step of [0.333, 0.666]) {
    const [ax, ay] = p(step, 0, 0);
    const [bx, by] = p(step, 1, 0);
    floorGridLines.push({ x1: ax, y1: ay, x2: bx, y2: by });
    const [cx, cy] = p(0, step, 0);
    const [dx, dy] = p(1, step, 0);
    floorGridLines.push({ x1: cx, y1: cy, x2: dx, y2: dy });
  }

  return {
    origin: p(0, 0, 0),
    xEnd: p(1, 0, 0),
    yEnd: p(0, 1, 0),
    zEnd: p(0, 0, 1),
    xyEnd: p(1, 1, 0),
    xzEnd: p(1, 0, 1),
    yzEnd: p(0, 1, 1),
    xyzEnd: p(1, 1, 1),
    floorGridLines,
  };
}

function carbonColorForNorm(norm: number): string {
  if (norm <= 0.34) {
    return "var(--color-success)";
  }
  if (norm <= 0.68) {
    return "var(--color-accent-2)";
  }
  return "var(--color-warn)";
}

export interface BuildParetoPlotInput {
  points: readonly ParetoPointSummary[];
  activeBranchId: string;
  selectedPlanId: string | null;
  projection: ParetoProjectionMode;
  ghostBranch?: ParetoBranchSnapshot | null;
  appliedUnlock?: UnlockMoveSummary | null;
  previewUnlock?: UnlockMoveSummary | null;
  riskEnvelope?: RiskEnvelope | null;
}

/**
 * Pure geometry builder for the 3-axis Pareto Frontier SVG (Cost EUR x Delay h x Scope 3 tCO2e).
 * Supports both 2D+Z Precision Trade-Off and 3D Isometric Cube projections,
 * unified Ghost-vs-Fork scaling, and Unlock Move downward curve-shift previews.
 */
export function buildParetoPlotModel(
  input: BuildParetoPlotInput,
): ParetoPlotModel {
  const appliedReliefEur = resolveEffectiveBranchReliefEur(
    input.points,
    input.appliedUnlock ?? null,
  );
  const ghostPointsRaw = input.ghostBranch?.points ?? [];
  const ghostReliefEur = input.ghostBranch?.appliedReliefEur ?? 0;

  const combinedRaw = [...input.points, ...ghostPointsRaw];
  const delayMetric = selectDelayMetric(combinedRaw);
  const delayAxisLabel =
    delayMetric === "weighted_transit"
      ? "Transit h (0.0 h SLA)"
      : "SLA Delay (h)";

  const sortedActive = sortFrontierPoints(
    input.points,
    delayMetric,
    appliedReliefEur,
  );
  const sortedGhost = sortFrontierPoints(
    ghostPointsRaw,
    delayMetric,
    ghostReliefEur,
  );

  const previewReliefEur =
    input.previewUnlock && input.previewUnlock.net_roi_eur > 0
      ? input.previewUnlock.net_roi_eur
      : 0;

  const riskEnv = input.riskEnvelope ?? null;
  const riskCostP50 = riskEnv
    ? Math.max(0, riskEnv.cost_eur.p50 - appliedReliefEur)
    : null;
  const riskCostP90 = riskEnv
    ? Math.max(0, riskEnv.cost_eur.p90 - appliedReliefEur)
    : null;
  const riskVar95 = riskEnv
    ? Math.max(0, riskEnv.var_95_eur - appliedReliefEur)
    : null;

  const allCostValues: number[] = [
    ...sortedActive.map((pt) => Math.max(0, pt.total_cost_eur - appliedReliefEur)),
    ...sortedGhost.map((pt) => Math.max(0, pt.total_cost_eur - ghostReliefEur)),
  ];
  if (previewReliefEur > 0 && sortedActive.length > 0) {
    for (const pt of sortedActive) {
      allCostValues.push(
        Math.max(0, pt.total_cost_eur - appliedReliefEur - previewReliefEur),
      );
    }
  }
  if (riskCostP50 !== null && riskCostP90 !== null && riskVar95 !== null) {
    allCostValues.push(riskCostP50, riskCostP90, riskVar95);
  }

  const allDelayValues: number[] = [
    ...sortedActive.map((pt) => readDelayMetricValue(pt, delayMetric)),
    ...sortedGhost.map((pt) => readDelayMetricValue(pt, delayMetric)),
  ];
  if (riskEnv) {
    allDelayValues.push(riskEnv.delay_hours.p50, riskEnv.delay_hours.p90);
  }
  const allCarbonValues: number[] = [
    ...sortedActive.map((pt) => pt.total_scope3_tco2e),
    ...sortedGhost.map((pt) => pt.total_scope3_tco2e),
  ];
  if (riskEnv) {
    allCarbonValues.push(riskEnv.scope3_tco2e.p50, riskEnv.scope3_tco2e.p90);
  }

  const costDomain = buildPaddedDomain(allCostValues, {
    floorZero: true,
    minSpan: 10_000,
    tickCount: 4,
  });
  const delayDomain = buildPaddedDomain(allDelayValues, {
    floorZero: true,
    minSpan: 2,
    tickCount: 4,
  });
  const carbonDomain = buildPaddedDomain(allCarbonValues, {
    floorZero: true,
    minSpan: 5,
    tickCount: 3,
  });

  const mapNode = (
    point: ParetoPointSummary,
    reliefEur: number,
    isGhost: boolean,
  ): PlottedParetoNode => {
    const effectiveCostEur = Math.max(0, point.total_cost_eur - reliefEur);
    const delayVal = readDelayMetricValue(point, delayMetric);
    const u = normalizeValue(effectiveCostEur, costDomain);
    const v = normalizeValue(delayVal, delayDomain);
    const w = normalizeValue(point.total_scope3_tco2e, carbonDomain);
    const projected = projectPoint(input.projection, u, v, w);

    return {
      planId: point.plan_id,
      anchor: point.anchor,
      anchorLabel: formatAnchorLabel(point.anchor),
      rawCostEur: point.total_cost_eur,
      effectiveCostEur,
      delayMetricValue: delayVal,
      slaDelayHours: point.total_delay_hours,
      weightedTransitHours: point.weighted_transit_hours ?? null,
      scope3Tco2e: point.total_scope3_tco2e,
      vipCliffsTriggered: point.vip_cliffs_triggered,
      x: projected.x,
      y: projected.y,
      floorX: projected.floorX,
      floorY: projected.floorY,
      radius: isGhost ? 4.5 : 5.5 + w * 4.5,
      carbonNorm: w,
      carbonColorVar: carbonColorForNorm(w),
      isGhost,
      point,
    };
  };

  const activeNodes = sortedActive.map((pt) =>
    mapNode(pt, appliedReliefEur, false),
  );
  const ghostNodes = sortedGhost.map((pt) => mapNode(pt, ghostReliefEur, true));

  const toPolyline = (nodes: readonly PlottedParetoNode[]): string =>
    nodes.map((node) => `${node.x.toFixed(1)},${node.y.toFixed(1)}`).join(" ");

  let shiftDelta: FrontierShiftDelta | null = null;
  if (
    input.ghostBranch &&
    input.ghostBranch.branchId !== input.activeBranchId &&
    ghostNodes.length > 0 &&
    activeNodes.length > 0
  ) {
    const ghostAnchor =
      ghostNodes.find((n) => n.planId === input.ghostBranch?.selectedPlanId) ??
      ghostNodes[0]!;
    const activeAnchor =
      activeNodes.find((n) => n.planId === input.selectedPlanId) ??
      activeNodes[0]!;
    shiftDelta = {
      fromBranchId: input.ghostBranch.branchId,
      toBranchId: input.activeBranchId,
      fromX: ghostAnchor.x,
      fromY: ghostAnchor.y,
      toX: activeAnchor.x,
      toY: activeAnchor.y,
      deltaCostEur: activeAnchor.effectiveCostEur - ghostAnchor.effectiveCostEur,
      deltaDelayHours:
        activeAnchor.delayMetricValue - ghostAnchor.delayMetricValue,
      deltaScope3Tco2e: activeAnchor.scope3Tco2e - ghostAnchor.scope3Tco2e,
    };
  }

  let unlockPreview: UnlockPreviewProjection | null = null;
  if (
    input.previewUnlock &&
    previewReliefEur > 0 &&
    activeNodes.length > 0
  ) {
    const shiftedPoints = activeNodes.map((node) => {
      const projectedCost = Math.max(0, node.effectiveCostEur - previewReliefEur);
      const u = normalizeValue(projectedCost, costDomain);
      const v = normalizeValue(node.delayMetricValue, delayDomain);
      const w = normalizeValue(node.scope3Tco2e, carbonDomain);
      const pos = projectPoint(input.projection, u, v, w);
      return { x: pos.x, y: pos.y };
    });

    const activeRefIdx = Math.max(
      0,
      activeNodes.findIndex((n) => n.planId === input.selectedPlanId),
    );
    const refNode = activeNodes[activeRefIdx] ?? activeNodes[0]!;
    const targetPos = shiftedPoints[activeRefIdx] ?? shiftedPoints[0]!;

    unlockPreview = {
      waiverId: input.previewUnlock.waiver_id,
      clauseId: input.previewUnlock.clause_id,
      label: `${formatSignedEur(-previewReliefEur)} · Cl. ${input.previewUnlock.clause_id}`,
      fromX: refNode.x,
      fromY: refNode.y,
      toX: targetPos.x,
      toY: targetPos.y,
      projectedCostEur: Math.max(0, refNode.effectiveCostEur - previewReliefEur),
      netRoiEur: previewReliefEur,
      polyline: shiftedPoints
        .map((pt) => `${pt.x.toFixed(1)},${pt.y.toFixed(1)}`)
        .join(" "),
      points: shiftedPoints,
    };
  }

  let riskBand: ParetoRiskBandGeometry | null = null;
  if (
    riskEnv &&
    riskCostP50 !== null &&
    riskCostP90 !== null &&
    riskVar95 !== null &&
    activeNodes.length > 0
  ) {
    const u50 = normalizeValue(riskCostP50, costDomain);
    const u90 = normalizeValue(riskCostP90, costDomain);
    const uVar = normalizeValue(riskVar95, costDomain);
    const v50 = normalizeValue(riskEnv.delay_hours.p50, delayDomain);
    const v90 = normalizeValue(riskEnv.delay_hours.p90, delayDomain);
    const w50 = normalizeValue(riskEnv.scope3_tco2e.p50, carbonDomain);
    const w90 = normalizeValue(riskEnv.scope3_tco2e.p90, carbonDomain);

    const p50Proj = projectPoint(input.projection, u50, v50, w50);
    const p90Proj = projectPoint(input.projection, u90, v90, w90);
    const p50_2d = projectPoint("2d_z", u50, v50, w50);
    const p90_2d = projectPoint("2d_z", u90, v90, w90);
    const var2d = projectPoint("2d_z", uVar, v50, w50);

    const rawLeft = Math.min(p50_2d.x, p90_2d.x);
    const rawRight = Math.max(p50_2d.x, p90_2d.x);
    const rawTop = Math.min(p50_2d.y, p90_2d.y);
    const rawBottom = Math.max(p50_2d.y, p90_2d.y);
    const rectW = Math.max(8, rawRight - rawLeft);
    const rectH = Math.max(8, rawBottom - rawTop);

    const isoPt = (u: number, v: number, w: number) =>
      projectPoint("iso_3d", u, v, w);
    const floorCorners = [
      isoPt(u50, v50, 0),
      isoPt(u90, v50, 0),
      isoPt(u90, v90, 0),
      isoPt(u50, v90, 0),
    ];
    const p50Corners = [
      isoPt(u50, v50, w50),
      isoPt(u90, v50, w50),
      isoPt(u90, v90, w50),
      isoPt(u50, v90, w50),
    ];
    const p90Corners = [
      isoPt(u50, v50, w90),
      isoPt(u90, v50, w90),
      isoPt(u90, v90, w90),
      isoPt(u50, v90, w90),
    ];
    const polyStr = (pts: readonly { x: number; y: number }[]) =>
      pts.map((pt) => `${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(" ");

    riskBand = {
      seed: riskEnv.seed,
      nScenarios: riskEnv.n_scenarios,
      costP50: riskCostP50,
      costP90: riskCostP90,
      var95Eur: riskVar95,
      var95LossEur: riskEnv.var_95_loss_eur,
      delayP50: riskEnv.delay_hours.p50,
      delayP90: riskEnv.delay_hours.p90,
      carbonP50: riskEnv.scope3_tco2e.p50,
      carbonP90: riskEnv.scope3_tco2e.p90,
      p50Point: { x: p50Proj.x, y: p50Proj.y },
      p90Point: { x: p90Proj.x, y: p90Proj.y },
      bandRect: {
        x: Math.max(PLOT_2D_BOUNDS.left, rawLeft),
        y: Math.max(PLOT_2D_BOUNDS.top, rawTop),
        width: Math.min(PLOT_2D_BOUNDS.right - rawLeft, rectW),
        height: Math.min(PLOT_2D_BOUNDS.bottom - rawTop, rectH),
      },
      var95X: Math.min(PLOT_2D_BOUNDS.right, Math.max(PLOT_2D_BOUNDS.left, var2d.x)),
      isoFloorPolygon: polyStr(floorCorners),
      isoP50FacePolygon: polyStr(p50Corners),
      isoP90FacePolygon: polyStr(p90Corners),
      isoPillars: p50Corners.map((c, idx) => ({
        x1: c.x,
        y1: c.y,
        x2: p90Corners[idx]!.x,
        y2: p90Corners[idx]!.y,
      })),
    };
  }

  return {
    projection: input.projection,
    delayMetric,
    delayAxisLabel,
    costDomain,
    delayDomain,
    carbonDomain,
    activeNodes,
    ghostNodes,
    activePolyline: toPolyline(activeNodes),
    ghostPolyline: toPolyline(ghostNodes),
    shiftDelta,
    unlockPreview,
    riskBand,
    isoCube: buildIsoCubeGuide(),
    appliedReliefEur,
  };
}

export function buildStructuredUnlockAction(
  move: UnlockMoveSummary,
): StructuredUnlockActionPayload {
  const payload: StructuredUnlockActionPayload = {
    move_type: move.move_type,
  };
  if (move.waiver_id) {
    payload.unlock_id = move.waiver_id;
  }
  if (move.clause_id && move.clause_id !== "—") {
    payload.clause_id = move.clause_id;
  }
  return payload;
}

function formatMechanismLabel(move: UnlockMoveSummary): string {
  switch (move.move_type) {
    case "INVOKE_FORCE_MAJEURE":
      return "FORCE MAJEURE";
    case "SPOT_CHARTER":
      return "SPOT CHARTER";
    case "APPLY_WAIVER":
    default:
      return "RAIL WAIVER";
  }
}

function formatRoiLabel(move: UnlockMoveSummary): string {
  if (move.rescues_infeasible) {
    return "RESCUES IIS";
  }
  if (move.fee_eur <= 0 && move.net_roi_eur > 0) {
    return "ZERO-FEE RELIEF";
  }
  if (move.roi_multiple !== null && Number.isFinite(move.roi_multiple)) {
    return `${move.roi_multiple.toFixed(1)}x ROI`;
  }
  if (move.fee_eur > 0 && move.net_roi_eur > 0) {
    return `${(move.net_roi_eur / move.fee_eur).toFixed(1)}x ROI`;
  }
  return "PROVEN";
}

/**
 * Deterministic ROI ranking for solver-proven contractual Unlock Moves.
 * Rescue moves for INFEASIBLE branches always sort first, then highest net EUR ROI.
 */
export function rankUnlockMoves(
  moves: readonly UnlockMoveSummary[],
): RankedUnlockMove[] {
  const sorted = [...moves].sort((a, b) => {
    const rescueDiff =
      Number(Boolean(b.rescues_infeasible)) -
      Number(Boolean(a.rescues_infeasible));
    if (rescueDiff !== 0) {
      return rescueDiff;
    }
    const roiDiff = b.net_roi_eur - a.net_roi_eur;
    if (Math.abs(roiDiff) > 1e-4) {
      return roiDiff;
    }
    const feeDiff = a.fee_eur - b.fee_eur;
    if (Math.abs(feeDiff) > 1e-4) {
      return feeDiff;
    }
    return a.clause_id.localeCompare(b.clause_id);
  });

  return sorted.map((move, index) => ({
    rank: index + 1,
    move,
    mechanismLabel: formatMechanismLabel(move),
    roiLabel: formatRoiLabel(move),
    isRescue: Boolean(move.rescues_infeasible),
    actionPayload: buildStructuredUnlockAction(move),
  }));
}

/**
 * Scenario-tailored quick NL chips verified against backend constraint_parser.py
 * (Spanish & English negation + node/mode aliases + active unlock clauses).
 */
export function getQuickTimeTravelChips(
  scenarioId: ScenarioId,
  unlockMoves: readonly UnlockMoveSummary[],
): QuickTimeTravelChip[] {
  const chips: QuickTimeTravelChip[] = [];

  switch (scenarioId) {
    case "S1":
      chips.push(
        {
          id: "ban-valencia",
          label: "Ban Valencia hub",
          command: "No uses el almacén de Valencia",
          category: "ban_node",
        },
        {
          id: "ban-rail",
          label: "Ban rail",
          command: "No uses tren",
          category: "ban_mode",
        },
        {
          id: "ban-sea",
          label: "Avoid sea",
          command: "No uses barco",
          category: "ban_mode",
        },
      );
      break;
    case "S2":
      chips.push(
        {
          id: "ban-zaragoza",
          label: "Ban Zaragoza hub",
          command: "No uses el almacén de Zaragoza",
          category: "ban_node",
        },
        {
          id: "ban-rail",
          label: "Ban rail",
          command: "No uses tren",
          category: "ban_mode",
        },
        {
          id: "waiver-41",
          label: "Waiver 4.1",
          command: "Aplica waiver 4.1",
          category: "unlock",
        },
      );
      break;
    case "S3":
      chips.push(
        {
          id: "ban-madrid",
          label: "Ban Madrid hub",
          command: "No uses el almacén de Madrid",
          category: "ban_node",
        },
        {
          id: "ban-rail",
          label: "Ban rail",
          command: "No uses tren",
          category: "ban_mode",
        },
      );
      break;
    case "S4":
      chips.push(
        {
          id: "ban-puertollano",
          label: "Ban Puertollano",
          command: "No uses Puertollano",
          category: "ban_node",
        },
        {
          id: "ban-sea",
          label: "Avoid sea",
          command: "No uses barco",
          category: "ban_mode",
        },
      );
      break;
    case "S5":
    default:
      chips.push(
        {
          id: "ban-rail",
          label: "Ban rail (Scope 3)",
          command: "No uses tren",
          category: "ban_mode",
        },
        {
          id: "ban-zaragoza",
          label: "Ban Zaragoza hub",
          command: "No uses el almacén de Zaragoza",
          category: "ban_node",
        },
      );
      break;
  }

  const topUnlock = rankUnlockMoves(unlockMoves)[0]?.move;
  if (topUnlock && topUnlock.clause_id && topUnlock.clause_id !== "—") {
    const unlockCommand =
      topUnlock.move_type === "INVOKE_FORCE_MAJEURE"
        ? `Activa fuerza mayor ${topUnlock.clause_id}`
        : topUnlock.move_type === "SPOT_CHARTER"
          ? `Activa spot charter ${topUnlock.clause_id}`
          : `Aplica waiver ${topUnlock.clause_id}`;
    const alreadyPresent = chips.some(
      (chip) => chip.command.toLowerCase() === unlockCommand.toLowerCase(),
    );
    if (!alreadyPresent) {
      chips.push({
        id: `unlock-${topUnlock.clause_id}`,
        label:
          topUnlock.move_type === "INVOKE_FORCE_MAJEURE"
            ? `FM ${topUnlock.clause_id}`
            : `Cl. ${topUnlock.clause_id}`,
        command: unlockCommand,
        category: "unlock",
      });
    }
  }

  return chips;
}
