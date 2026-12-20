import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import * as jsxRuntime from "react/jsx-runtime";
import ts from "typescript";

const WEB_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SRC_ROOT = path.join(WEB_ROOT, "src");

function loadTsModule(relPath, moduleOverrides = {}) {
  const fullPath = path.join(SRC_ROOT, relPath);
  const source = fs.readFileSync(fullPath, "utf8");
  const transpiled = ts.transpileModule(source, {
    fileName: fullPath,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
      esModuleInterop: true,
    },
  }).outputText;

  const mod = { exports: {} };
  const localRequire = (specifier) => {
    if (Object.hasOwn(moduleOverrides, specifier)) {
      return moduleOverrides[specifier];
    }
    if (specifier === "react") {
      return React;
    }
    if (specifier === "react/jsx-runtime") {
      return jsxRuntime;
    }
    throw new Error(`Unexpected import in test loader: ${specifier}`);
  };

  new Function("exports", "require", "module", transpiled)(
    mod.exports,
    localRequire,
    mod,
  );
  return mod.exports;
}

const forensics = loadTsModule("lib/forensics.ts");
const apiStub = {
  ApiClientError: class ApiClientError extends Error {
    constructor(status, message) {
      super(message);
      this.status = status;
    }
  },
  fetchContractPageBlob: async () => {
    throw new Error("network disabled in static test");
  },
  fetchContractPageMetadata: async () => {
    throw new Error("network disabled in static test");
  },
  getContractPageImageUrl: (pdfId, pageNumber, dpi) =>
    `http://127.0.0.1:8000/contracts/${encodeURIComponent(pdfId)}/page/${pageNumber}${
      dpi !== undefined ? `?dpi=${dpi}` : ""
    }`,
};
const primitives = loadTsModule("components/ui/Primitives.tsx");
const { ForensicEvidencePanel } = loadTsModule(
  "components/inspector/ForensicEvidencePanel.tsx",
  {
    "@/lib/api": apiStub,
    "@/lib/forensics": forensics,
    "@/components/ui/Primitives": primitives,
  },
);

const FM_SHA = "b".repeat(64);

const S1_CONTRADICTION = {
  contradiction_id: "c-s1-72",
  contradiction_class: "stale_erp_vs_addendum_cliff",
  severity: "CRITICAL",
  requires_escalation: true,
  entity_table: "erp.customers",
  entity_id: "CUST-IBERPLAST",
  erp_record_pk: "CUST-IBERPLAST",
  pdf_id: "CTR-IBERPLAST-2026-ADD",
  doc_type: "ADDENDUM",
  page_number: 4,
  clause_id: "7.2",
  section_title: "Furnace Stoppage Cliff",
  bbox_json: [0.1, 0.25, 0.9, 0.42],
  verbatim_quote: "EUR 85,000 stoppage cliff after 24 hours.",
  erp_facts: { stoppage_cliff_eur: 0, sla_penalty_eur_per_hour: 1200 },
  contract_facts: { stoppage_cliff_eur: 85000, sla_penalty_eur_per_hour: 3500 },
  description: "ERP omits signed addendum stoppage cliff.",
  superseded_citation: {
    pdf_id: "CTR-IBERPLAST-2025-MSA",
    doc_type: "MSA",
    entity_id: "CUST-IBERPLAST",
    clause_id: "7.1",
    page_number: 3,
    bbox_json: [0.08, 0.5, 0.88, 0.62],
    verbatim_quote: "Original MSA liability cap.",
  },
};

const S2_CONTRADICTION = {
  contradiction_id: "c-s2-41",
  contradiction_class: "hidden_carrier_surcharge_min_lot_adr",
  severity: "CRITICAL",
  requires_escalation: true,
  entity_table: "erp.shipments",
  entity_id: "CARR-01",
  erp_record_pk: "SHP-1002",
  pdf_id: "CTR-CARR-2026",
  doc_type: "CARRIER_TARIFF",
  page_number: 2,
  clause_id: "4.1",
  section_title: "ADR Class 3 & Min-Lot",
  bbox_json: [0.12, 0.6, 0.86, 0.72],
  verbatim_quote: "Min-lot 250 t rail; emergency surcharge 28%.",
  erp_facts: { emergency_surcharge_pct: 0, adr_segregation_enforced: false },
  contract_facts: { emergency_surcharge_pct: 28, adr_segregation_enforced: true },
  description: "ERP ignores Clause 4.1 surcharge and ADR segregation.",
};

// Exact backend Pydantic UnlockMove wire shape (NO mechanism/waiver_id/title/notice_deadline_hours)
const BACKEND_UNLOCK_MOVES = [
  {
    unlock_id: "UNLOCK-INC-F5-01-SPOT",
    move_type: "SPOT_CHARTER",
    pdf_id: "CTR-CARR-2026",
    doc_type: "CARRIER_TARIFF",
    entity_id: "CARR-01",
    clause_id: "9.2",
    page_number: 5,
    bbox_json: [0.1, 0.2, 0.9, 0.3],
    verbatim_quote: "Spot charter capacity unlocked for EUR 12,000.",
    source_bottleneck_ids: ["CAP-CARTAGENA"],
    waiver: {
      waiver_id: "W-SPOT-01",
      fee_eur: 12000,
      waive_rail_min_lots: false,
      waived_rail_edge_ids: [],
      lifted_constraint_ids: [],
      extra_terminal_supply_t: {},
      extra_edge_capacity_pct: 20,
      sla_penalty_discount_pct: 0,
      sla_waived_customer_ids: [],
      cliff_waived_customer_ids: [],
    },
    fee_eur: 12000,
    baseline_cost_eur: 190000,
    counterfactual_cost_eur: 95000,
    gross_savings_eur: 95000,
    net_roi_eur: 83000,
    roi_ratio: 6.91,
    exposure_basis: "solver_feasible_delta",
    rescues_infeasible: true,
    unmet_avoided_tonnes: 120,
    telemetry_sha256: null,
    verified: true,
    roi_verified: true,
    citation_verified_independently: true,
    verification_issues: [],
    counterfactual_plan_id: "PLAN-SPOT-01",
    counterfactual_status: "OPTIMAL",
    solve_time_ms: 42.5,
  },
  {
    unlock_id: "UNLOCK-INC-F4-FM",
    move_type: "INVOKE_FORCE_MAJEURE",
    pdf_id: "CTR-FM-2026",
    doc_type: "MSA",
    entity_id: "TERM-HUELVA",
    clause_id: "11.3",
    page_number: 6,
    bbox_json: [0.1, 0.4, 0.9, 0.55],
    verbatim_quote: "Notify within 12 hours of storm.",
    source_bottleneck_ids: ["STORM-HUELVA"],
    waiver: {
      waiver_id: "W-FM-01",
      fee_eur: 0,
      waive_rail_min_lots: false,
      waived_rail_edge_ids: [],
      lifted_constraint_ids: [],
      extra_terminal_supply_t: {},
      extra_edge_capacity_pct: 0,
      sla_penalty_discount_pct: 100,
      sla_waived_customer_ids: ["CUST-IBERPLAST"],
      cliff_waived_customer_ids: ["CUST-IBERPLAST"],
    },
    fee_eur: 0,
    baseline_cost_eur: 190000,
    counterfactual_cost_eur: 105000,
    gross_savings_eur: 85000,
    net_roi_eur: 85000,
    roi_ratio: null,
    exposure_basis: "solver_feasible_delta",
    rescues_infeasible: false,
    unmet_avoided_tonnes: 0,
    telemetry_sha256: FM_SHA,
    verified: true,
    roi_verified: true,
    citation_verified_independently: true,
    verification_issues: [],
    counterfactual_plan_id: "PLAN-FM-01",
    counterfactual_status: "OPTIMAL",
    solve_time_ms: 31.2,
  },
];

test("F1 regression: real backend UnlockMove payloads never crash and extract FM certificate", () => {
  const fm = forensics.extractForceMajeureFromUnlockMoves(BACKEND_UNLOCK_MOVES);
  assert.ok(fm !== null);
  assert.equal(fm.clauseId, "11.3");
  assert.equal(fm.nodeId, "TERM-HUELVA");
  assert.equal(fm.telemetrySha256, FM_SHA);
  assert.equal(fm.eligible, true);
  assert.equal(fm.noticeWindowHours, 12);

  assert.equal(
    forensics.getUnlockMoveId(BACKEND_UNLOCK_MOVES[0]),
    "UNLOCK-INC-F5-01-SPOT",
  );
  assert.match(
    forensics.getUnlockMoveLabel(BACKEND_UNLOCK_MOVES[1]),
    /INVOKE FORCE MAJEURE.*TERM-HUELVA/,
  );

  // Scoped fallback prevents cross-clause misattribution
  assert.equal(
    forensics.extractForceMajeureFromUnlockMoves(BACKEND_UNLOCK_MOVES, {
      clauseId: "12.9",
      entityId: "TERM-OTHER",
    }),
    null,
  );
});

test("F4 regression: Scope 3 carbon delta badge preserves both positive and negative signs", () => {
  const positive = forensics.normalizeContradiction({
    ...S2_CONTRADICTION,
    contradiction_id: "c-co2-pos",
    contradiction_class: "scope3_carbon_excess_penalty",
    erp_facts: { scope3_penalty_eur_per_tco2e: 20 },
    contract_facts: { scope3_penalty_eur_per_tco2e: 85.5 },
  });
  assert.equal(positive.deltaBadgeLabel, "Δ +€65.50/tCO2e");

  const negative = forensics.normalizeContradiction({
    ...S2_CONTRADICTION,
    contradiction_id: "c-co2-neg",
    contradiction_class: "scope3_carbon_excess_penalty",
    erp_facts: { scope3_penalty_eur_per_tco2e: 100 },
    contract_facts: { scope3_penalty_eur_per_tco2e: 40 },
  });
  assert.equal(negative.deltaBadgeLabel, "Δ -€60.00/tCO2e");
});

test("F3 regression: FM contradiction without own extraction never borrows another contradiction's certificate", () => {
  const fmWithProof = {
    contradiction_id: "c-fm-other",
    contradiction_class: "force_majeure_eligibility",
    severity: "HIGH",
    requires_escalation: true,
    entity_table: "erp.execution_ledger",
    entity_id: "TERM-HUELVA",
    erp_record_pk: "TERM-HUELVA",
    pdf_id: "CTR-FM-OTHER",
    doc_type: "MSA",
    page_number: 6,
    clause_id: "11.3",
    section_title: "Force Majeure",
    bbox_json: [0.1, 0.4, 0.9, 0.55],
    verbatim_quote: "Notify within 12 hours.",
    erp_facts: { force_majeure_acknowledged: false },
    contract_facts: {
      force_majeure_acknowledged: true,
      telemetry_verified: true,
      telemetry_sha256: FM_SHA,
      notice_window_hours: 12,
    },
    description: "open_meteo_marine wave_height_m=5.4 m exceeded threshold.",
  };

  // Legacy FM contradiction yields forceMajeure === null in normalizer
  const fmWithoutOwnProof = {
    contradiction_id: "c-fm-empty",
    severity: "CONTRADICTION_CRITICAL",
    trap_class: "force_majeure_eligibility",
    erp_table: "erp.shipments",
    erp_row_pk: "SHP-BILBAO",
    erp_value: "Not acknowledged",
    contract_value: "Eligible FM",
    financial_delta_eur: null,
    citation: {
      pdf_id: "CTR-FM-BILBAO",
      page_number: 3,
      clause_id: "11.9",
      bbox: [0.1, 0.2, 0.8, 0.3],
      verbatim_quote: "Bilbao FM clause.",
    },
  };

  const html = renderToStaticMarkup(
    React.createElement(ForensicEvidencePanel, {
      contradictions: [fmWithProof, fmWithoutOwnProof],
      unlockMoves: BACKEND_UNLOCK_MOVES,
      selectedContradictionId: "c-fm-empty",
      dataState: "ready",
    }),
  );

  // Must NOT display TERM-HUELVA / Clause 11.3 SHA as evidence for Clause 11.9
  assert.doesNotMatch(html, /data-testid="fm-telemetry-certificate"/);
  assert.doesNotMatch(html, /bbbbbbbbbbbb/);
});

test("Acceptance render: S1/S2 CONTRADICTION_CRITICAL highlight exact bbox with real backend UnlockMove[] and zero PDF.js", () => {
  const s1Html = renderToStaticMarkup(
    React.createElement(ForensicEvidencePanel, {
      contradictions: [S1_CONTRADICTION, S2_CONTRADICTION],
      unlockMoves: BACKEND_UNLOCK_MOVES,
      selectedContradictionId: "c-s1-72",
      scenarioId: "S1",
      scenarioTitle: "Cartagena cascade",
      dataState: "ready",
      layout: "split",
    }),
  );
  assert.match(s1Html, /data-testid="pdf-bbox-highlight"/);
  assert.match(s1Html, /data-clause-id="7\.2"/);
  assert.match(s1Html, /left:10\.0000%/);
  assert.match(s1Html, /top:25\.0000%/);
  assert.match(s1Html, /width:80\.0000%/);
  assert.match(s1Html, /height:17\.0000%/);
  assert.match(s1Html, /\/contracts\/CTR-IBERPLAST-2026-ADD\/page\/4/);
  assert.match(s1Html, /data-testid="contradiction-delta-badge"/);
  assert.match(s1Html, /data-testid="fm-telemetry-certificate"/);
  assert.match(s1Html, /bbbbbbbbbbbb/);

  const s2Html = renderToStaticMarkup(
    React.createElement(ForensicEvidencePanel, {
      contradictions: [S1_CONTRADICTION, S2_CONTRADICTION],
      unlockMoves: BACKEND_UNLOCK_MOVES,
      selectedContradictionId: "c-s2-41",
      scenarioId: "S2",
      scenarioTitle: "Carrier surcharge",
      dataState: "ready",
      layout: "split",
    }),
  );
  assert.match(s2Html, /data-clause-id="4\.1"/);
  assert.match(s2Html, /left:12\.0000%/);
  assert.match(s2Html, /top:60\.0000%/);
  assert.match(s2Html, /width:74\.0000%/);
  assert.match(s2Html, /height:12\.0000%/);
  assert.match(s2Html, /\/contracts\/CTR-CARR-2026\/page\/2/);

  // Zero PDF.js anywhere in web/package.json or source imports
  const pkgText = fs.readFileSync(path.join(WEB_ROOT, "package.json"), "utf8");
  assert.doesNotMatch(pkgText, /pdfjs|pdf\.js|react-pdf/i);
});
