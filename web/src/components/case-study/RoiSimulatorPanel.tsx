"use client";

import { useMemo, useState } from "react";
import {
  ROI_PRESETS,
  buildRoiCsvExport,
  computeRoiProjection,
  formatEurWhole,
  type RoiModelInputs,
  type RoiPresetKey,
} from "@/lib/roi-model";
import { CtButton } from "@/components/ui/Primitives";

interface SliderFieldSpec {
  key: keyof RoiModelInputs;
  label: string;
  unit: string;
  min: number;
  max: number;
  step: number;
}

const INPUT_FIELDS: readonly SliderFieldSpec[] = [
  {
    key: "disruptionsPerYear",
    label: "Disruptions / year",
    unit: "incidents",
    min: 1,
    max: 60,
    step: 1,
  },
  {
    key: "avgExposureEur",
    label: "Avg. exposure / disruption",
    unit: "EUR",
    min: 20_000,
    max: 500_000,
    step: 5_000,
  },
  {
    key: "avoidableLossPct",
    label: "Avoidable loss capture",
    unit: "%",
    min: 0,
    max: 40,
    step: 1,
  },
  {
    key: "waiverHitsPerYear",
    label: "Waiver / Force Majeure rescues",
    unit: "/ year",
    min: 0,
    max: 15,
    step: 1,
  },
  {
    key: "avgWaiverNetRoiEur",
    label: "Avg. net ROI / waiver rescue",
    unit: "EUR",
    min: 0,
    max: 150_000,
    step: 2_500,
  },
  {
    key: "pilotCostEur",
    label: "One-time FDE discovery & pilot",
    unit: "EUR",
    min: 15_000,
    max: 200_000,
    step: 5_000,
  },
  {
    key: "annualRunCostEur",
    label: "Annual run & capped AI budget",
    unit: "EUR / yr",
    min: 6_000,
    max: 100_000,
    step: 2_000,
  },
  {
    key: "analystHoursSavedPerIncident",
    label: "Analyst hours saved / incident",
    unit: "h",
    min: 0,
    max: 40,
    step: 1,
  },
];

export function RoiSimulatorPanel() {
  const [activePreset, setActivePreset] = useState<RoiPresetKey | "Custom">(
    "Base",
  );
  const [inputs, setInputs] = useState<RoiModelInputs>(() => ({
    ...ROI_PRESETS.Base,
  }));

  const projection = useMemo(() => computeRoiProjection(inputs), [inputs]);

  const selectPreset = (preset: RoiPresetKey) => {
    setActivePreset(preset);
    setInputs({ ...ROI_PRESETS[preset] });
  };

  const updateField = (key: keyof RoiModelInputs, rawValue: string) => {
    const parsed = Number.parseFloat(rawValue);
    const safe = Number.isFinite(parsed) && parsed >= 0 ? parsed : 0;
    setActivePreset("Custom");
    setInputs((prev) => ({ ...prev, [key]: safe }));
  };

  const handleExportCsv = () => {
    const csv = buildRoiCsvExport(activePreset, inputs, projection);
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `iberia-polymers-roi-${activePreset.toLowerCase()}.csv`;
    anchor.click();
    URL.revokeObjectURL(url);
  };

  const totalBenefit = Math.max(1, projection.grossAnnualBenefitEur);
  const penaltyPct = Math.round((projection.penaltySavingsEur / totalBenefit) * 100);
  const waiverPct = Math.round((projection.waiverSavingsEur / totalBenefit) * 100);
  const laborPct = Math.max(0, 100 - penaltyPct - waiverPct);

  return (
    <div
      data-testid="roi-simulator"
      className="border border-rule-2 bg-paper-2 ct-ticks"
    >
      {/* Top classification bar + presets */}
      <div className="border-b border-rule px-md py-sm flex flex-wrap items-center justify-between gap-sm bg-paper-3">
        <div className="flex flex-wrap items-center gap-sm">
          <span className="ct-measure text-[11px] font-medium px-xs py-[2px] border border-warn bg-warn-soft text-warn">
            SIMULATED · ILLUSTRATIVE ONLY
          </span>
          <span className="text-xs text-muted">
            0% proprietary data · Replace defaults with discovery-validated customer inputs
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-xs">
          <div
            role="group"
            aria-label="ROI scenario presets"
            className="inline-flex border border-rule-2 bg-paper p-[2px]"
          >
            {(["Conservative", "Base", "Upside"] as const).map((preset) => (
              <button
                key={preset}
                type="button"
                data-testid={`roi-preset-${preset.toLowerCase()}`}
                onClick={() => selectPreset(preset)}
                className={`px-sm py-[4px] text-xs ct-measure cursor-pointer transition-colors duration-micro ${
                  activePreset === preset
                    ? "bg-accent text-accent-ink font-medium"
                    : "text-muted hover:text-ink"
                }`}
              >
                {preset}
              </button>
            ))}
          </div>
          <CtButton
            variant="default"
            onClick={handleExportCsv}
            className="min-h-[30px] text-xs ct-measure"
          >
            Export CSV
          </CtButton>
        </div>
      </div>

      {/* Asymmetric 55% inputs / 45% live financial readout */}
      <div className="grid grid-cols-1 lg:grid-cols-12 divide-y lg:divide-y-0 lg:divide-x divide-rule">
        {/* Editable sliders & numeric controls */}
        <div className="lg:col-span-7 p-md grid grid-cols-1 sm:grid-cols-2 gap-x-lg gap-y-md">
          {INPUT_FIELDS.map((field) => {
            const value = inputs[field.key];
            const inputId = `roi-input-${field.key}`;
            return (
              <div key={field.key} className="flex flex-col gap-2xs">
                <div className="flex items-baseline justify-between gap-xs">
                  <label
                    htmlFor={inputId}
                    className="text-xs font-medium text-ink-2"
                  >
                    {field.label}
                  </label>
                  <span className="ct-measure text-[11px] text-muted">
                    {field.unit}
                  </span>
                </div>
                <div className="flex items-center gap-sm">
                  <input
                    type="range"
                    aria-label={`${field.label} slider`}
                    min={field.min}
                    max={field.max}
                    step={field.step}
                    value={Math.min(field.max, Math.max(field.min, value))}
                    onChange={(event) => updateField(field.key, event.target.value)}
                    className="flex-1 accent-[var(--color-accent)] cursor-pointer h-1 bg-rule"
                  />
                  <input
                    id={inputId}
                    data-testid={inputId}
                    type="number"
                    min={0}
                    step={field.step}
                    value={value}
                    onChange={(event) => updateField(field.key, event.target.value)}
                    className="ct-input ct-measure w-28 min-h-[30px] text-right text-xs px-xs"
                  />
                </div>
              </div>
            );
          })}
        </div>

        {/* Live Scale-Jump Projection Readout */}
        <div className="lg:col-span-5 p-md flex flex-col justify-between gap-md bg-paper">
          <div className="flex flex-col gap-md">
            <div className="flex items-baseline justify-between border-b border-rule pb-sm">
              <span className="ct-measure text-xs uppercase tracking-wider text-muted">
                Year 1 Net Benefit ({activePreset})
              </span>
              <span
                className={`ct-measure text-xs px-xs py-[1px] border ${
                  projection.yr1NetBenefitEur >= 0
                    ? "border-success bg-success-soft text-success"
                    : "border-error bg-error-soft text-error"
                }`}
              >
                {projection.yr1NetBenefitEur >= 0 ? "POSITIVE ROI" : "NEGATIVE"}
              </span>
            </div>

            <div>
              <p
                data-testid="roi-net-benefit-value"
                className="ct-measure text-hud-hero font-medium text-ink leading-none"
              >
                {formatEurWhole(projection.yr1NetBenefitEur)}
              </p>
              <div className="mt-sm grid grid-cols-2 gap-sm border-t border-rule pt-sm">
                <div>
                  <span className="text-xs text-muted block">Year 1 ROI</span>
                  <span
                    data-testid="roi-pct-value"
                    className="ct-measure text-hud-sub font-medium text-success"
                  >
                    {projection.yr1RoiPct.toFixed(1)}%
                  </span>
                </div>
                <div className="border-l border-rule pl-sm">
                  <span className="text-xs text-muted block">Simple Payback</span>
                  <span
                    data-testid="roi-payback-value"
                    className="ct-measure text-hud-sub font-medium text-ink"
                  >
                    {projection.paybackMonths !== null
                      ? `${projection.paybackMonths.toFixed(2)} mo`
                      : "n/a"}
                  </span>
                </div>
              </div>
            </div>

            {/* Value Driver Decomposition Bar */}
            <div className="flex flex-col gap-xs">
              <div className="flex items-center justify-between text-xs">
                <span className="text-muted">Gross Annual Benefit</span>
                <span
                  data-testid="roi-gross-benefit-value"
                  className="ct-measure font-medium text-ink"
                >
                  {formatEurWhole(projection.grossAnnualBenefitEur)}
                </span>
              </div>
              <div
                className="h-3 w-full flex bg-paper-3 border border-rule overflow-hidden"
                aria-label="Benefit decomposition bar"
              >
                <div
                  className="h-full bg-accent"
                  style={{ width: `${penaltyPct}%` }}
                  title={`Avoided penalty/cliff bleed: ${penaltyPct}%`}
                />
                <div
                  className="h-full bg-success"
                  style={{ width: `${waiverPct}%` }}
                  title={`Waiver / Force Majeure ROI: ${waiverPct}%`}
                />
                <div
                  className="h-full bg-accent-2"
                  style={{ width: `${laborPct}%` }}
                  title={`Analyst time saved: ${laborPct}%`}
                />
              </div>

              <dl className="grid grid-cols-1 gap-2xs text-xs pt-2xs">
                <div className="flex items-center justify-between">
                  <dt className="flex items-center gap-xs text-ink-2">
                    <span className="w-2 h-2 bg-accent inline-block" />
                    Avoided penalty &amp; cliff bleed ({penaltyPct}%)
                  </dt>
                  <dd className="ct-measure text-ink">
                    {formatEurWhole(projection.penaltySavingsEur)}
                  </dd>
                </div>
                <div className="flex items-center justify-between">
                  <dt className="flex items-center gap-xs text-ink-2">
                    <span className="w-2 h-2 bg-success inline-block" />
                    Unlocked waiver / FM ROI ({waiverPct}%)
                  </dt>
                  <dd className="ct-measure text-ink">
                    {formatEurWhole(projection.waiverSavingsEur)}
                  </dd>
                </div>
                <div className="flex items-center justify-between">
                  <dt className="flex items-center gap-xs text-ink-2">
                    <span className="w-2 h-2 bg-accent-2 inline-block" />
                    Analyst hours saved ({laborPct}%)
                  </dt>
                  <dd className="ct-measure text-ink">
                    {formatEurWhole(projection.laborSavingsEur)}
                  </dd>
                </div>
                <div className="flex items-center justify-between border-t border-rule pt-2xs mt-2xs">
                  <dt className="text-muted">Total Year 1 Investment</dt>
                  <dd className="ct-measure text-warn">
                    -{formatEurWhole(projection.totalYr1CostEur)}
                  </dd>
                </div>
              </dl>
            </div>
          </div>

          {/* Candid Zero-Waiver Sensitivity Floor */}
          <div className="border-t border-rule pt-sm text-xs flex flex-col gap-2xs">
            <span className="ct-measure text-[11px] uppercase tracking-wider text-muted">
              Zero-Waiver Stress Floor (waiver_hits = 0)
            </span>
            <p className="text-ink-2 leading-relaxed">
              Even with zero contractual waiver hits, Year 1 net benefit stays{" "}
              <span className="ct-measure text-ink font-medium">
                {formatEurWhole(projection.zeroWaiverNetBenefitEur)}
              </span>{" "}
              (
              <span className="ct-measure text-ink font-medium">
                {projection.zeroWaiverRoiPct.toFixed(1)}%
              </span>
              {" "}ROI) from avoided stoppage cliffs alone.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
