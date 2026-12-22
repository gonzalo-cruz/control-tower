/**
 * Interactive Editable ROI Model for the Iberia Polymers FDE Case Study.
 *
 * Strictly mirrors docs/fde/04-roi-model.md and docs/fde/04-roi-model.csv.
 * Classification: SIMULATED_ILLUSTRATIVE_0_PCT_PROPRIETARY.
 */

export type RoiPresetKey = "Conservative" | "Base" | "Upside";

export interface RoiModelInputs {
  pilotCostEur: number;
  annualRunCostEur: number;
  disruptionsPerYear: number;
  avgExposureEur: number;
  /** Percentage in [0, 100], e.g. 15 for 15%. */
  avoidableLossPct: number;
  waiverHitsPerYear: number;
  avgWaiverNetRoiEur: number;
  analystHoursSavedPerIncident: number;
  analystRateEurPerHr: number;
}

export interface RoiModelProjection {
  totalYr1CostEur: number;
  penaltySavingsEur: number;
  waiverSavingsEur: number;
  laborSavingsEur: number;
  grossAnnualBenefitEur: number;
  yr1NetBenefitEur: number;
  yr1RoiPct: number;
  paybackMonths: number | null;
  zeroWaiverGrossBenefitEur: number;
  zeroWaiverNetBenefitEur: number;
  zeroWaiverRoiPct: number;
}

export const ROI_PRESETS: Record<RoiPresetKey, RoiModelInputs> = {
  Conservative: {
    pilotCostEur: 65_000,
    annualRunCostEur: 24_000,
    disruptionsPerYear: 12,
    avgExposureEur: 120_000,
    avoidableLossPct: 10,
    waiverHitsPerYear: 2,
    avgWaiverNetRoiEur: 25_000,
    analystHoursSavedPerIncident: 6,
    analystRateEurPerHr: 65,
  },
  Base: {
    pilotCostEur: 65_000,
    annualRunCostEur: 24_000,
    disruptionsPerYear: 18,
    avgExposureEur: 184_200,
    avoidableLossPct: 15,
    waiverHitsPerYear: 4,
    avgWaiverNetRoiEur: 42_000,
    analystHoursSavedPerIncident: 10,
    analystRateEurPerHr: 65,
  },
  Upside: {
    pilotCostEur: 65_000,
    annualRunCostEur: 24_000,
    disruptionsPerYear: 24,
    avgExposureEur: 240_000,
    avoidableLossPct: 20,
    waiverHitsPerYear: 6,
    avgWaiverNetRoiEur: 55_000,
    analystHoursSavedPerIncident: 14,
    analystRateEurPerHr: 65,
  },
};

function sanitizeNonNegative(value: number): number {
  if (!Number.isFinite(value) || value < 0) {
    return 0;
  }
  return value;
}

export function computeRoiProjection(raw: RoiModelInputs): RoiModelProjection {
  const pilotCostEur = sanitizeNonNegative(raw.pilotCostEur);
  const annualRunCostEur = sanitizeNonNegative(raw.annualRunCostEur);
  const disruptionsPerYear = sanitizeNonNegative(raw.disruptionsPerYear);
  const avgExposureEur = sanitizeNonNegative(raw.avgExposureEur);
  const avoidableLossPct = Math.min(100, sanitizeNonNegative(raw.avoidableLossPct));
  const waiverHitsPerYear = sanitizeNonNegative(raw.waiverHitsPerYear);
  const avgWaiverNetRoiEur = sanitizeNonNegative(raw.avgWaiverNetRoiEur);
  const analystHoursSavedPerIncident = sanitizeNonNegative(
    raw.analystHoursSavedPerIncident,
  );
  const analystRateEurPerHr = sanitizeNonNegative(raw.analystRateEurPerHr);

  const totalYr1CostEur = pilotCostEur + annualRunCostEur;
  const penaltySavingsEur = Math.round(
    disruptionsPerYear * avgExposureEur * (avoidableLossPct / 100),
  );
  const waiverSavingsEur = Math.round(waiverHitsPerYear * avgWaiverNetRoiEur);
  const laborSavingsEur = Math.round(
    disruptionsPerYear * analystHoursSavedPerIncident * analystRateEurPerHr,
  );
  const grossAnnualBenefitEur =
    penaltySavingsEur + waiverSavingsEur + laborSavingsEur;
  const yr1NetBenefitEur = grossAnnualBenefitEur - totalYr1CostEur;
  const yr1RoiPct =
    totalYr1CostEur > 0
      ? Math.round((yr1NetBenefitEur / totalYr1CostEur) * 1000) / 10
      : 0;
  const paybackMonths =
    grossAnnualBenefitEur > 0
      ? Math.round((totalYr1CostEur / grossAnnualBenefitEur) * 12 * 100) / 100
      : null;

  const zeroWaiverGrossBenefitEur = penaltySavingsEur + laborSavingsEur;
  const zeroWaiverNetBenefitEur = zeroWaiverGrossBenefitEur - totalYr1CostEur;
  const zeroWaiverRoiPct =
    totalYr1CostEur > 0
      ? Math.round((zeroWaiverNetBenefitEur / totalYr1CostEur) * 1000) / 10
      : 0;

  return {
    totalYr1CostEur,
    penaltySavingsEur,
    waiverSavingsEur,
    laborSavingsEur,
    grossAnnualBenefitEur,
    yr1NetBenefitEur,
    yr1RoiPct,
    paybackMonths,
    zeroWaiverGrossBenefitEur,
    zeroWaiverNetBenefitEur,
    zeroWaiverRoiPct,
  };
}

export function buildRoiCsvExport(
  label: string,
  inputs: RoiModelInputs,
  projection: RoiModelProjection,
): string {
  const headers = [
    "scenario",
    "data_classification",
    "pilot_cost_eur",
    "annual_run_cost_eur",
    "total_yr1_cost_eur",
    "disruptions_per_year",
    "avg_exposure_eur",
    "avoidable_loss_pct",
    "waiver_hits_per_year",
    "avg_waiver_net_roi_eur",
    "analyst_hours_saved_per_incident",
    "analyst_rate_eur_per_hr",
    "penalty_savings_eur",
    "waiver_savings_eur",
    "labor_savings_eur",
    "gross_annual_benefit_eur",
    "yr1_net_benefit_eur",
    "yr1_roi_pct",
    "payback_months",
  ];
  const row = [
    label,
    "SIMULATED_ILLUSTRATIVE_0_PCT_PROPRIETARY",
    inputs.pilotCostEur,
    inputs.annualRunCostEur,
    projection.totalYr1CostEur,
    inputs.disruptionsPerYear,
    inputs.avgExposureEur,
    (inputs.avoidableLossPct / 100).toFixed(4),
    inputs.waiverHitsPerYear,
    inputs.avgWaiverNetRoiEur,
    inputs.analystHoursSavedPerIncident,
    inputs.analystRateEurPerHr,
    projection.penaltySavingsEur,
    projection.waiverSavingsEur,
    projection.laborSavingsEur,
    projection.grossAnnualBenefitEur,
    projection.yr1NetBenefitEur,
    projection.yr1RoiPct.toFixed(1),
    projection.paybackMonths !== null ? projection.paybackMonths.toFixed(2) : "n/a",
  ];
  return `${headers.join(",")}\n${row.join(",")}\n`;
}

export function formatEurWhole(value: number): string {
  const sign = value < 0 ? "-" : "";
  return `${sign}€${Math.round(Math.abs(value)).toLocaleString("en-IE")}`;
}
