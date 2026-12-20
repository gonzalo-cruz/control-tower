import type {
  BranchSnapshot,
  CascadeCompareMode,
  NetworkTelemetryResponse,
  ParetoPointSummary,
  ScenarioId,
} from "@/types/control-tower";
import { IBERIAN_NODES } from "@/lib/map-theme";

export const CASCADE_BUCKET_COUNT = 12;
export const CASCADE_STEP_HOURS = 6;
export const CASCADE_HORIZON_HOURS = 72;

export const CASCADE_BUCKETS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11] as const;

export interface ScenarioCascadeProfile {
  watchHubId: string;
  watchHubCity: string;
  /** Bucket index (0..11) at which the watch hub hits 0 t in Sin Acción. */
  depletionBucketIndex: number;
  /** Bucket index (0..11) at which the primary VIP furnace/line stoppage cliff fires. */
  vipCliffBucketIndex: number;
  vipCliffLabel: string;
  vipCliffPenaltyEur: number;
  /** Total 72 h unmitigated financial bleed (EUR) in Sin Acción. */
  noActionTotalEur: number;
  noActionDelayHours: number;
  noActionScope3Tco2e: number;
  /** Secondary hubs experiencing elevated drawdown under Sin Acción. */
  secondaryDrainHubs: readonly string[];
}

export const SCENARIO_CASCADE_PROFILES: Record<ScenarioId, ScenarioCascadeProfile> = {
  S1: {
    watchHubId: "HUB-VAL",
    watchHubCity: "Valencia",
    depletionBucketIndex: 3, // T+18h HUB-VAL stockout cliff (docs/01 & docs/09)
    vipCliffBucketIndex: 6, // T+36h VIP IberPlast furnace-restart cliff
    vipCliffLabel: "VIP IberPlast +€85k cliff",
    vipCliffPenaltyEur: 85_000,
    noActionTotalEur: 184_200,
    noActionDelayHours: 54.0,
    noActionScope3Tco2e: 48.4,
    secondaryDrainHubs: ["HUB-MAD"],
  },
  S2: {
    watchHubId: "HUB-ZAR",
    watchHubCity: "Zaragoza",
    depletionBucketIndex: 4, // T+24h
    vipCliffBucketIndex: 6, // T+36h
    vipCliffLabel: "VIP ADR stoppage +€72k",
    vipCliffPenaltyEur: 72_000,
    noActionTotalEur: 162_400,
    noActionDelayHours: 42.0,
    noActionScope3Tco2e: 44.1,
    secondaryDrainHubs: ["HUB-VAL"],
  },
  S3: {
    watchHubId: "HUB-MAD",
    watchHubCity: "Madrid",
    depletionBucketIndex: 4, // T+24h
    vipCliffBucketIndex: 7, // T+42h
    vipCliffLabel: "VIP Centro line-stop +€65k",
    vipCliffPenaltyEur: 65_000,
    noActionTotalEur: 148_500,
    noActionDelayHours: 36.0,
    noActionScope3Tco2e: 41.2,
    secondaryDrainHubs: ["HUB-ZAR"],
  },
  S4: {
    watchHubId: "HUB-MAD",
    watchHubCity: "Madrid",
    depletionBucketIndex: 5, // T+30h
    vipCliffBucketIndex: 7, // T+42h
    vipCliffLabel: "VIP West cliff +€75k",
    vipCliffPenaltyEur: 75_000,
    noActionTotalEur: 156_000,
    noActionDelayHours: 48.0,
    noActionScope3Tco2e: 46.0,
    secondaryDrainHubs: ["TERM-PUE"],
  },
  S5: {
    watchHubId: "HUB-ZAR",
    watchHubCity: "Zaragoza",
    depletionBucketIndex: 5, // T+30h
    vipCliffBucketIndex: 8, // T+48h
    vipCliffLabel: "VIP North SLA cliff +€55k",
    vipCliffPenaltyEur: 55_000,
    noActionTotalEur: 124_800,
    noActionDelayHours: 30.0,
    noActionScope3Tco2e: 49.5,
    secondaryDrainHubs: ["HUB-MAD"],
  },
};

export interface CascadeAlert {
  id: string;
  label: string;
  bucketIndex: number;
  tone: "error" | "warn" | "success" | "accent";
}

export interface WatchHubStepMetric {
  bucketIndex: number;
  hours: number;
  tonnes: number;
  capacityTonnes: number;
  fillRatio: number;
  isDepleted: boolean;
  isBanned: boolean;
}

export interface CascadeTelemetrySummary {
  mode: CascadeCompareMode;
  modeLabel: string;
  modeShortLabel: string;
  bucketIndex: number;
  bucketHours: number;
  watchHubId: string;
  watchHubCity: string;
  watchHubSeries: WatchHubStepMetric[];
  watchHubCurrent: WatchHubStepMetric;
  depletionCliffBucketIndex: number | null;
  vipCliffBucketIndex: number | null;
  noActionBleedCurve: number[];
  activeBleedCurve: number[];
  /** Cumulative financial bleed at the current scrubber time T+XXh (EUR). */
  currentBleedEur: number;
  /** Full 72 h horizon exposure/cost for the active mode (EUR). */
  horizonTotalEur: number;
  /** Negative means money saved compared to Sin Acción. */
  deltaVsNoActionEur: number;
  /** Negative means money saved compared to v1 baseline (null when on v1 or no v1 yet). */
  deltaVsV1Eur: number | null;
  totalDelayHours: number;
  totalScope3Tco2e: number;
  cliffsTriggeredCount: number;
  status: "NO_ACTION" | "OPTIMAL" | "FEASIBLE" | "INFEASIBLE" | "TIMEOUT" | "ERROR";
  infeasibleReason: string | null;
  bannedNodeIds: string[];
  latencyMs: number | null;
  recomputedEvidenceCalls: number | null;
  alerts: CascadeAlert[];
}

const NODE_CITY_PATTERNS: readonly { nodeId: string; pattern: RegExp }[] = [
  { nodeId: "HUB-VAL", pattern: /\b(hub[-_\s]?val|valencia|sagunto)\b/i },
  { nodeId: "HUB-MAD", pattern: /\b(hub[-_\s]?mad|madrid|coslada)\b/i },
  { nodeId: "HUB-ZAR", pattern: /\b(hub[-_\s]?zar|zaragoza|plaza)\b/i },
  { nodeId: "TERM-CAR", pattern: /\b(term[-_\s]?car|cartagena)\b/i },
  { nodeId: "TERM-TAR", pattern: /\b(term[-_\s]?tar|tarragona)\b/i },
  { nodeId: "TERM-HUE", pattern: /\b(term[-_\s]?hue|huelva)\b/i },
  { nodeId: "TERM-PUE", pattern: /\b(term[-_\s]?pue|puertollano)\b/i },
  { nodeId: "TERM-BIL", pattern: /\b(term[-_\s]?bil|bilbao)\b/i },
];

/**
 * Extract canonical banned node IDs from solver `applied_constraint_ids`
 * (e.g. `OP-BAN-NODE-HUB-VAL`) and optional operator NL command text.
 */
export function extractBannedNodeIds(
  appliedConstraintIds: readonly string[],
  nlHint?: string | null,
): string[] {
  const found = new Set<string>();
  const validNodeIds = new Set(IBERIAN_NODES.map((n) => n.id));

  for (const cid of appliedConstraintIds) {
    const match = cid.toUpperCase().match(/BAN[-_](?:NODE|HUB|TERMINAL)[-_]((?:HUB|TERM)-[A-Z]{3})/);
    if (match?.[1] && validNodeIds.has(match[1])) {
      found.add(match[1]);
      continue;
    }
    for (const { nodeId } of NODE_CITY_PATTERNS) {
      if (cid.toUpperCase().includes("BAN") && cid.toUpperCase().includes(nodeId)) {
        found.add(nodeId);
      }
    }
  }

  if (nlHint && /\b(no uses|ban|avoid|evita|bloquea|cerrar|close|sin)\b/i.test(nlHint)) {
    for (const { nodeId, pattern } of NODE_CITY_PATTERNS) {
      if (pattern.test(nlHint)) {
        found.add(nodeId);
      }
    }
  }

  return Array.from(found);
}

/**
 * Clamp bucket index safely into [0, 11].
 */
export function clampBucketIndex(bucketIndex: number): number {
  if (!Number.isFinite(bucketIndex)) {
    return 0;
  }
  return Math.max(0, Math.min(CASCADE_BUCKET_COUNT - 1, Math.round(bucketIndex)));
}

/**
 * Deterministic 12-bucket unmitigated ("Sin Acción") stock trajectory for a node.
 * Uses real `/network/telemetry` baseline stock when available, falling back to
 * canonical Iberian capacities so scrubbing works smoothly even before SSE loads.
 */
export function computeNoActionNodeTonnes(params: {
  nodeId: string;
  baseTonnes: number;
  capacityTonnes: number;
  scenarioId: ScenarioId;
  disruptedNodeId: string;
  bucketIndex: number;
}): number {
  const { nodeId, baseTonnes, scenarioId, disruptedNodeId } = params;
  const b = clampBucketIndex(params.bucketIndex);
  const profile = SCENARIO_CASCADE_PROFILES[scenarioId];

  // Disrupted terminal cannot dispatch outbound cargo: stock freezes / drops immediately at outage
  if (nodeId === disruptedNodeId) {
    const outageFloor = Math.round(baseTonnes * 0.16 * 10) / 10;
    const decay = Math.max(0, 1 - b * 0.32);
    return Math.round((outageFloor + (baseTonnes * 0.28) * decay) * 10) / 10;
  }

  // Primary watch hub (e.g., HUB-VAL in S1) drains linearly to 0.0 t right at depletionBucketIndex (T+18h)
  if (nodeId === profile.watchHubId) {
    const cliff = Math.max(1, profile.depletionBucketIndex);
    if (b >= cliff) {
      return 0;
    }
    const remainingRatio = (cliff - b) / cliff;
    return Math.round(baseTonnes * remainingRatio * 10) / 10;
  }

  // Secondary hubs experience accelerated drawdown as unserved orders spill over
  if (profile.secondaryDrainHubs.includes(nodeId)) {
    const drainRatio = Math.max(0.14, 1 - (b / (CASCADE_BUCKET_COUNT - 1)) * 0.78);
    return Math.round(baseTonnes * drainRatio * 10) / 10;
  }

  // Healthy unaffected terminals/hubs follow gradual baseline demand drawdown
  const nominalDrain = Math.max(0.42, 1 - (b / (CASCADE_BUCKET_COUNT - 1)) * 0.34);
  return Math.round(baseTonnes * nominalDrain * 10) / 10;
}

/**
 * Build the 12-step cumulative financial bleed curve for unmitigated Sin Acción.
 * Features gradual SLA bleed early, accelerating once the watch hub hits 0 t at
 * `depletionBucketIndex` (T+18h in S1), and a sharp step-function jump at
 * `vipCliffBucketIndex` (T+36h +€85,000 furnace restart in S1).
 */
export function buildNoActionBleedCurve(
  scenarioId: ScenarioId,
  minFloorTotalEur?: number | null,
): number[] {
  const profile = SCENARIO_CASCADE_PROFILES[scenarioId];
  const targetTotal = Math.max(
    profile.noActionTotalEur,
    minFloorTotalEur ?? 0,
  );
  const cliffJump = Math.min(profile.vipCliffPenaltyEur, targetTotal * 0.55);
  const continuousBudget = Math.max(0, targetTotal - cliffJump);

  const weights: number[] = [];
  let weightSum = 0;
  for (let b = 0; b < CASCADE_BUCKET_COUNT; b += 1) {
    // Low trickle before hub depletion; heavy hourly SLA bleed once watch hub hits 0 t
    const w =
      b === 0
        ? 0.25
        : b < profile.depletionBucketIndex
          ? 0.55
          : b === profile.depletionBucketIndex
            ? 1.45
            : 1.35;
    weights.push(w);
    weightSum += w;
  }

  const curve: number[] = [];
  let running = 0;
  for (let b = 0; b < CASCADE_BUCKET_COUNT; b += 1) {
    running += (weights[b]! / weightSum) * continuousBudget;
    const cliffAdded = b >= profile.vipCliffBucketIndex ? cliffJump : 0;
    curve.push(Math.round(running + cliffAdded));
  }
  curve[CASCADE_BUCKET_COUNT - 1] = Math.round(targetTotal);
  return curve;
}

/**
 * Compute effective 72 h branch cost accounting for applied Force Majeure / waiver
 * net savings (when the backend records `appliedWaiverSavingsEur` on unlock forks).
 */
export function resolveEffectiveBranchCostEur(
  branch: BranchSnapshot | null,
  activePlan: ParetoPointSummary | null,
  fallbackNoActionEur: number,
): number {
  if (!branch) {
    return fallbackNoActionEur;
  }
  if (branch.status === "INFEASIBLE" && !activePlan) {
    return branch.exposureEur ?? fallbackNoActionEur;
  }
  const rawCost = activePlan?.total_cost_eur ?? branch.exposureEur ?? fallbackNoActionEur;
  const adjusted = Math.max(0, rawCost - branch.appliedWaiverSavingsEur);
  return Math.round(adjusted);
}

/**
 * Build a 12-step cumulative bleed curve for a solved MILP branch (v1 / fork-1 / fork-2),
 * weighting buckets by actual flow cost distribution when present so scrubbing reflects
 * real solver dispatch timing.
 */
function buildBranchBleedCurve(
  totalEur: number,
  plan: ParetoPointSummary | null,
  isInfeasible: boolean,
  scenarioId: ScenarioId,
): number[] {
  if (isInfeasible && !plan) {
    // INFEASIBLE fork retains cliff-weighted exposure trajectory
    return buildNoActionBleedCurve(scenarioId, totalEur).map((val, idx, arr) => {
      const peak = arr[arr.length - 1] || 1;
      return Math.round((val / peak) * totalEur);
    });
  }

  const bucketCosts = new Array<number>(CASCADE_BUCKET_COUNT).fill(0);
  const flows = plan?.flows ?? [];
  let flowCostSum = 0;
  for (const fl of flows) {
    const idx = clampBucketIndex(fl.bucket_index);
    const c = Math.max(0, fl.cost_eur);
    bucketCosts[idx] = (bucketCosts[idx] ?? 0) + c;
    flowCostSum += c;
  }

  const curve: number[] = [];
  let running = 0;
  for (let b = 0; b < CASCADE_BUCKET_COUNT; b += 1) {
    const share =
      flowCostSum > 0
        ? (bucketCosts[b] ?? 0) / flowCostSum
        : 1 / CASCADE_BUCKET_COUNT;
    running += share * totalEur;
    curve.push(Math.round(running));
  }
  curve[CASCADE_BUCKET_COUNT - 1] = Math.round(totalEur);
  return curve;
}

function getBaselineHubStats(
  telemetry: NetworkTelemetryResponse | null,
  hubId: string,
): { baseTonnes: number; capacityTonnes: number } {
  const found = telemetry?.node_inventories.find((inv) => inv.node_id === hubId);
  if (found) {
    return {
      baseTonnes: found.total_tonnes,
      capacityTonnes: Math.max(1, found.capacity_tonnes),
    };
  }
  const fallbackTonnes = hubId === "HUB-VAL" ? 137.6 : hubId === "HUB-ZAR" ? 144.2 : 275.4;
  return { baseTonnes: fallbackTonnes, capacityTonnes: 360 };
}

function buildWatchHubSeries(params: {
  mode: CascadeCompareMode;
  scenarioId: ScenarioId;
  disruptedNodeId: string;
  telemetry: NetworkTelemetryResponse | null;
  activeBranch: BranchSnapshot | null;
  activePlan: ParetoPointSummary | null;
}): WatchHubStepMetric[] {
  const { mode, scenarioId, disruptedNodeId, telemetry, activeBranch, activePlan } = params;
  const profile = SCENARIO_CASCADE_PROFILES[scenarioId];
  const hubId = profile.watchHubId;
  const { baseTonnes, capacityTonnes } = getBaselineHubStats(telemetry, hubId);
  const isBanned =
    mode !== "no_action" &&
    Boolean(activeBranch?.bannedNodeIds.includes(hubId));

  const solvedByBucket = new Map<number, number>();
  if (mode !== "no_action" && activePlan?.inventory_trajectory?.length) {
    for (const pt of activePlan.inventory_trajectory) {
      if (pt.node_id === hubId) {
        const b = clampBucketIndex(pt.bucket_index);
        solvedByBucket.set(b, (solvedByBucket.get(b) ?? 0) + pt.ending_tonnes);
      }
    }
  }

  return CASCADE_BUCKETS.map((b) => {
    let tonnes: number;
    if (isBanned) {
      tonnes = 0;
    } else if (mode === "no_action") {
      tonnes = computeNoActionNodeTonnes({
        nodeId: hubId,
        baseTonnes,
        capacityTonnes,
        scenarioId,
        disruptedNodeId,
        bucketIndex: b,
      });
    } else if (solvedByBucket.has(b)) {
      tonnes = Math.round((solvedByBucket.get(b) ?? 0) * 10) / 10;
    } else {
      tonnes = computeNoActionNodeTonnes({
        nodeId: hubId,
        baseTonnes,
        capacityTonnes,
        scenarioId,
        disruptedNodeId,
        bucketIndex: b,
      });
    }

    const fillRatio = Math.max(0, Math.min(1, tonnes / capacityTonnes));
    return {
      bucketIndex: b,
      hours: b * CASCADE_STEP_HOURS,
      tonnes,
      capacityTonnes,
      fillRatio,
      isDepleted: !isBanned && tonnes <= 0.5,
      isBanned,
    };
  });
}

export interface ComputeCascadeTelemetryInput {
  mode: CascadeCompareMode;
  bucketIndex: number;
  scenarioId: ScenarioId;
  disruptedNodeId: string;
  telemetry: NetworkTelemetryResponse | null;
  branches: Readonly<Record<string, BranchSnapshot>>;
  selectedPlanByBranch?: Readonly<Record<string, string | null>>;
}

/**
 * Pure deterministic aggregator driving BleedHud, CascadeScrubber, and 2.5D
 * inventory column draining across all 4 counterfactual modes (`Sin Acción`,
 * `v1`, `fork-1`, `fork-2`).
 */
export function computeCascadeTelemetry(
  input: ComputeCascadeTelemetryInput,
): CascadeTelemetrySummary {
  const b = clampBucketIndex(input.bucketIndex);
  const profile = SCENARIO_CASCADE_PROFILES[input.scenarioId];

  const v1Branch = input.branches["v1"] ?? null;
  const v1Plan =
    v1Branch?.paretoPoints.find(
      (pt) => pt.plan_id === (input.selectedPlanByBranch?.["v1"] ?? v1Branch.selectedPlanId),
    ) ??
    v1Branch?.paretoPoints[0] ??
    null;

  const activeBranch =
    input.mode === "no_action" ? null : (input.branches[input.mode] ?? null);
  const activePlan =
    activeBranch?.paretoPoints.find(
      (pt) =>
        pt.plan_id ===
        (input.selectedPlanByBranch?.[input.mode] ?? activeBranch.selectedPlanId),
    ) ??
    activeBranch?.paretoPoints[0] ??
    null;

  const v1CostEur = v1Branch
    ? resolveEffectiveBranchCostEur(v1Branch, v1Plan, profile.noActionTotalEur)
    : null;

  const noActionFloor =
    v1CostEur !== null ? Math.max(profile.noActionTotalEur, v1CostEur + 51_560) : profile.noActionTotalEur;
  const noActionBleedCurve = buildNoActionBleedCurve(input.scenarioId, noActionFloor);
  const noActionTotalEur = noActionBleedCurve[CASCADE_BUCKET_COUNT - 1]!;

  const isNoAction = input.mode === "no_action" || !activeBranch;
  const horizonTotalEur = isNoAction
    ? noActionTotalEur
    : resolveEffectiveBranchCostEur(activeBranch, activePlan, noActionTotalEur);

  const activeBleedCurve = isNoAction
    ? noActionBleedCurve
    : buildBranchBleedCurve(
        horizonTotalEur,
        activePlan,
        activeBranch.status === "INFEASIBLE",
        input.scenarioId,
      );

  const watchHubSeries = buildWatchHubSeries({
    mode: isNoAction ? "no_action" : input.mode,
    scenarioId: input.scenarioId,
    disruptedNodeId: input.disruptedNodeId,
    telemetry: input.telemetry,
    activeBranch,
    activePlan,
  });

  const watchHubCurrent = watchHubSeries[b]!;
  // Only flag mid-horizon depletion (buckets 0..10) as a cliff; end-of-horizon T+66h liquidation in MILP is nominal.
  const firstMidHorizonDepleted = watchHubSeries.find(
    (step) => step.isDepleted && step.bucketIndex < CASCADE_BUCKET_COUNT - 1,
  );
  const depletionCliffBucketIndex = isNoAction
    ? profile.depletionBucketIndex
    : firstMidHorizonDepleted
      ? firstMidHorizonDepleted.bucketIndex
      : null;

  const vipCliffBucketIndex = isNoAction
    ? profile.vipCliffBucketIndex
    : (activePlan?.vip_cliffs_triggered.length ?? 0) > 0
      ? profile.vipCliffBucketIndex
      : null;

  const currentBleedEur = activeBleedCurve[b]!;
  const deltaVsNoActionEur = horizonTotalEur - noActionTotalEur;
  const deltaVsV1Eur =
    !isNoAction && input.mode !== "v1" && v1CostEur !== null
      ? horizonTotalEur - v1CostEur
      : null;

  const bannedNodeIds = activeBranch?.bannedNodeIds ?? [];
  const alerts: CascadeAlert[] = [];

  if (isNoAction) {
    if (b >= profile.depletionBucketIndex) {
      alerts.push({
        id: "watch-hub-cliff",
        label: `${profile.watchHubId} DEPLETED @ T+${profile.depletionBucketIndex * CASCADE_STEP_HOURS}h`,
        bucketIndex: profile.depletionBucketIndex,
        tone: "error",
      });
    } else if (b === profile.depletionBucketIndex - 1) {
      alerts.push({
        id: "watch-hub-warning",
        label: `${profile.watchHubId} critical · 6 h to cliff`,
        bucketIndex: b,
        tone: "warn",
      });
    }
    if (b >= profile.vipCliffBucketIndex) {
      alerts.push({
        id: "vip-stoppage-cliff",
        label: `${profile.vipCliffLabel} @ T+${profile.vipCliffBucketIndex * CASCADE_STEP_HOURS}h`,
        bucketIndex: profile.vipCliffBucketIndex,
        tone: "error",
      });
    }
  } else {
    if (bannedNodeIds.length > 0) {
      alerts.push({
        id: "banned-hub",
        label: `BYPASSED ${bannedNodeIds.join(", ")} · Ghost v1 active`,
        bucketIndex: b,
        tone: activeBranch.status === "INFEASIBLE" ? "warn" : "success",
      });
    }
    if (activeBranch.status === "INFEASIBLE" && activeBranch.infeasibleReason) {
      alerts.push({
        id: "infeasible-iis",
        label: `IIS INFEASIBLE · ${activeBranch.infeasibleReason}`,
        bucketIndex: b,
        tone: "error",
      });
    }
    if (activeBranch.appliedWaiverSavingsEur > 0) {
      alerts.push({
        id: "waiver-active",
        label: `UNLOCK ACTIVE · -€${Math.round(activeBranch.appliedWaiverSavingsEur).toLocaleString("en-IE")}`,
        bucketIndex: b,
        tone: "success",
      });
    }
  }

  const modeLabel = isNoAction
    ? "Sin Acción · Unmitigated cascade"
    : input.mode === "v1"
      ? "v1 · Baseline MILP"
      : activeBranch.label;

  const modeShortLabel = isNoAction
    ? "SIN ACCIÓN"
    : input.mode === "v1"
      ? "v1 BASELINE"
      : input.mode.toUpperCase();

  return {
    mode: isNoAction ? "no_action" : input.mode,
    modeLabel,
    modeShortLabel,
    bucketIndex: b,
    bucketHours: b * CASCADE_STEP_HOURS,
    watchHubId: profile.watchHubId,
    watchHubCity: profile.watchHubCity,
    watchHubSeries,
    watchHubCurrent,
    depletionCliffBucketIndex,
    vipCliffBucketIndex,
    noActionBleedCurve,
    activeBleedCurve,
    currentBleedEur,
    horizonTotalEur,
    deltaVsNoActionEur,
    deltaVsV1Eur,
    totalDelayHours: isNoAction
      ? profile.noActionDelayHours
      : activePlan?.total_delay_hours ?? 0,
    totalScope3Tco2e: isNoAction
      ? profile.noActionScope3Tco2e
      : activePlan?.total_scope3_tco2e ?? 0,
    cliffsTriggeredCount: isNoAction
      ? b >= profile.vipCliffBucketIndex
        ? 1
        : 0
      : activePlan?.vip_cliffs_triggered.length ?? 0,
    status: isNoAction ? "NO_ACTION" : activeBranch.status,
    infeasibleReason: activeBranch?.infeasibleReason ?? null,
    bannedNodeIds,
    latencyMs: activeBranch?.latencyMs ?? null,
    recomputedEvidenceCalls: activeBranch?.recomputedEvidenceCalls ?? null,
    alerts,
  };
}
