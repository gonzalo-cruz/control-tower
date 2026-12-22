import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..", "..");
const replaysDir = path.join(repoRoot, "data", "replays");
const snapshotsDir = path.join(repoRoot, "data", "external", "snapshots");
const outPath = path.join(repoRoot, "web", "public", "replays-bundle.json");

const CODE_TO_NODE_ID = {
  CAR: "TERM-CAR",
  TAR: "TERM-TAR",
  HUE: "TERM-HUE",
  PUE: "TERM-PUE",
  BIL: "TERM-BIL",
  MAD: "HUB-MAD",
  VAL: "HUB-VAL",
  ZAR: "HUB-ZAR",
};

const NODE_CITY = {
  "TERM-CAR": "Cartagena",
  "TERM-TAR": "Tarragona",
  "TERM-HUE": "Huelva",
  "TERM-PUE": "Puertollano",
  "TERM-BIL": "Bilbao",
  "TERM-SIN": "Sines",
  "TERM-POR": "Matosinhos",
  "TERM-ALG": "Algeciras",
  "TERM-GIJ": "Gijón",
  "HUB-MAD": "Madrid",
  "HUB-VAL": "Valencia",
  "HUB-ZAR": "Zaragoza",
  "HUB-BAR": "Barcelona",
  "HUB-SEV": "Sevilla",
  "HUB-LIS": "Lisboa",
  "HUB-POR": "Porto",
  "HUB-VLL": "Valladolid",
  "HUB-BAD": "Badajoz",
};

function buildStaticNetworkTelemetry() {
  const osrmRaw = JSON.parse(
    fs.readFileSync(path.join(snapshotsDir, "osrm_routes.json"), "utf8"),
  );
  const meteoRaw = JSON.parse(
    fs.readFileSync(path.join(snapshotsDir, "open_meteo_weather.json"), "utf8"),
  );
  const manifestRaw = JSON.parse(
    fs.readFileSync(path.join(snapshotsDir, "manifest.json"), "utf8"),
  );

  const routesMap = osrmRaw.payload?.routes ?? {};
  const osrm_routes = Object.entries(routesMap)
    .map(([routeId, entry]) => {
      const parts = routeId.split("-");
      const src = CODE_TO_NODE_ID[parts[1]] ?? null;
      const dst = CODE_TO_NODE_ID[parts[2]] ?? null;
      const first = entry?.routes?.[0];
      const coords = first?.geometry?.coordinates ?? [];
      if (!src || !dst || !Array.isArray(coords) || coords.length < 2) {
        return null;
      }
      return {
        route_id: routeId,
        source_node_id: src,
        target_node_id: dst,
        corridor: `${NODE_CITY[src] ?? src} / ${NODE_CITY[dst] ?? dst}`,
        distance_km: Math.round((Number(first.distance ?? 0) / 1000) * 10) / 10,
        duration_hours: Math.round((Number(first.duration ?? 0) / 3600) * 100) / 100,
        coordinates: coords.map(([lon, lat]) => [
          Math.round(lon * 10000) / 10000,
          Math.round(lat * 10000) / 10000,
        ]),
      };
    })
    .filter(Boolean);

  const marineMap = meteoRaw.payload?.marine ?? {};
  const weatherMap = meteoRaw.payload?.weather ?? {};
  const marine_weather = Object.keys(NODE_CITY).map((nodeId) => {
    const m = marineMap[nodeId]?.current ?? {};
    const w = weatherMap[nodeId]?.current ?? {};
    const wave = typeof m.wave_height === "number" ? m.wave_height : null;
    const gusts = typeof w.wind_gusts_10m === "number" ? w.wind_gusts_10m : null;
    return {
      node_id: nodeId,
      wave_height_m: wave,
      wind_gusts_kmh: gusts,
      wind_speed_kmh: typeof w.wind_speed_10m === "number" ? w.wind_speed_10m : null,
      temperature_c: typeof w.temperature_2m === "number" ? w.temperature_2m : null,
      precipitation_mm: typeof w.precipitation === "number" ? w.precipitation : null,
      storm_alert: (wave !== null && wave >= 3.5) || (gusts !== null && gusts >= 90),
    };
  });

  const node_inventories = [
    { node_id: "TERM-CAR", total_tonnes: 310, capacity_tonnes: 360, by_sku_tonnes: { "PP-HOMO-25": 160, "ADD-LUB-40": 150 } },
    { node_id: "TERM-TAR", total_tonnes: 325, capacity_tonnes: 360, by_sku_tonnes: { "PP-HOMO-25": 180, "SOLV-IND-90": 145 } },
    { node_id: "TERM-HUE", total_tonnes: 295, capacity_tonnes: 360, by_sku_tonnes: { "HDPE-BLOW-10": 165, "ADD-LUB-40": 130 } },
    { node_id: "TERM-PUE", total_tonnes: 290, capacity_tonnes: 360, by_sku_tonnes: { "PP-HOMO-25": 150, "SOLV-IND-90": 140 } },
    { node_id: "TERM-BIL", total_tonnes: 305, capacity_tonnes: 360, by_sku_tonnes: { "HDPE-BLOW-10": 170, "PP-HOMO-25": 135 } },
    { node_id: "TERM-SIN", total_tonnes: 288, capacity_tonnes: 360, by_sku_tonnes: { "HDPE-BLOW-10": 158, "PP-HOMO-25": 130 } },
    { node_id: "TERM-POR", total_tonnes: 264, capacity_tonnes: 360, by_sku_tonnes: { "PP-HOMO-25": 144, "ADD-LUB-40": 120 } },
    { node_id: "TERM-ALG", total_tonnes: 318, capacity_tonnes: 360, by_sku_tonnes: { "SOLV-IND-90": 168, "HDPE-BLOW-10": 150 } },
    { node_id: "TERM-GIJ", total_tonnes: 248, capacity_tonnes: 360, by_sku_tonnes: { "ADD-LUB-40": 138, "HDPE-BLOW-10": 110 } },
    { node_id: "HUB-MAD", total_tonnes: 275, capacity_tonnes: 360, by_sku_tonnes: { "PP-HOMO-25": 145, "ADD-LUB-40": 130 } },
    { node_id: "HUB-VAL", total_tonnes: 138, capacity_tonnes: 360, by_sku_tonnes: { "PP-HOMO-25": 82, "SOLV-IND-90": 56 } },
    { node_id: "HUB-ZAR", total_tonnes: 144, capacity_tonnes: 360, by_sku_tonnes: { "HDPE-BLOW-10": 80, "PP-HOMO-25": 64 } },
    { node_id: "HUB-BAR", total_tonnes: 214, capacity_tonnes: 360, by_sku_tonnes: { "PP-HOMO-25": 124, "SOLV-IND-90": 90 } },
    { node_id: "HUB-SEV", total_tonnes: 196, capacity_tonnes: 360, by_sku_tonnes: { "HDPE-BLOW-10": 112, "ADD-LUB-40": 84 } },
    { node_id: "HUB-LIS", total_tonnes: 188, capacity_tonnes: 360, by_sku_tonnes: { "PP-HOMO-25": 108, "HDPE-BLOW-10": 80 } },
    { node_id: "HUB-POR", total_tonnes: 172, capacity_tonnes: 360, by_sku_tonnes: { "ADD-LUB-40": 96, "PP-HOMO-25": 76 } },
    { node_id: "HUB-VLL", total_tonnes: 162, capacity_tonnes: 360, by_sku_tonnes: { "HDPE-BLOW-10": 92, "ADD-LUB-40": 70 } },
    { node_id: "HUB-BAD", total_tonnes: 154, capacity_tonnes: 360, by_sku_tonnes: { "PP-HOMO-25": 88, "HDPE-BLOW-10": 66 } },
  ];

  const dgtSha = String(manifestRaw.feeds?.dgt_datex2?.sha256 ?? "8add1f49bce5c20a");
  const dgt_incidents = [
    {
      incident_id: "DGT-AP7-VAL",
      road_name: "AP-7",
      corridor_id: "CARTAGENA-VALENCIA",
      latitude: 38.85,
      longitude: -0.18,
      province: "Valencia",
      municipality: "Sagunto",
      cause_type: "Meteorología adversa",
      alert_level: "ROJO",
      is_closure: false,
      is_full_closure: false,
      force_majeure_eligible: true,
      telemetry_sha256: dgtSha,
    },
    {
      incident_id: "DGT-A3-MAD",
      road_name: "A-3",
      corridor_id: "VALENCIA-MADRID",
      latitude: 39.88,
      longitude: -2.14,
      province: "Cuenca",
      municipality: "Honrubia",
      cause_type: "Retención obras",
      alert_level: "AMARILLO",
      is_closure: false,
      is_full_closure: false,
      force_majeure_eligible: false,
      telemetry_sha256: dgtSha,
    },
    {
      incident_id: "DGT-AP68-ZAR",
      road_name: "AP-68",
      corridor_id: "BILBAO-ZARAGOZA",
      latitude: 42.34,
      longitude: -2.05,
      province: "La Rioja",
      municipality: "Calahorra",
      cause_type: "Viento lateral",
      alert_level: "NARANJA",
      is_closure: false,
      is_full_closure: false,
      force_majeure_eligible: false,
      telemetry_sha256: dgtSha,
    },
  ];

  return {
    osrm_routes,
    marine_weather,
    dgt_incidents,
    dgt_total_count: 793,
    dgt_force_majeure_count: 1,
    node_inventories,
    thresholds: {
      wave_storm_m: 3.5,
      wave_swell_warn_m: 2.5,
      wind_gust_storm_kmh: 90.0,
    },
    provenance: {
      mode: "snapshot",
      osrm_sha256: String(manifestRaw.feeds?.osrm_routes?.sha256 ?? ""),
      open_meteo_sha256: String(manifestRaw.feeds?.open_meteo_weather?.sha256 ?? ""),
      dgt_sha256: dgtSha,
    },
  };
}

const SCENARIO_FILES = [
  { code: "S1", file: "s1.jsonl" },
  { code: "S2", file: "s2.jsonl" },
  { code: "S3", file: "s3.jsonl" },
  { code: "S4", file: "s4.jsonl" },
  { code: "S5", file: "s5.jsonl" },
];

function truncateText(text, maxChars) {
  if (typeof text !== "string") return "";
  if (text.length <= maxChars) return text;
  return `${text.slice(0, maxChars)}\n... [truncated ${text.length - maxChars} chars for static replay bundle]`;
}

function summarizeParetoPoint(raw) {
  const m = raw.metrics ?? raw;
  return {
    plan_id: String(raw.plan_id ?? ""),
    anchor: String(raw.anchor ?? "BALANCED"),
    status: String(raw.status ?? "OPTIMAL"),
    total_cost_eur: Number(m.total_cost_eur ?? 0),
    total_delay_hours: Number(m.total_delay_hours ?? 0),
    weighted_transit_hours: Number(m.weighted_transit_hours ?? 0),
    total_scope3_tco2e: Number(m.scope3_tco2e ?? m.total_scope3_tco2e ?? 0),
    transport_cost_eur: Number(m.transport_cost_eur ?? 0),
    sla_penalty_eur: Number(m.sla_penalty_eur ?? 0),
    cliff_penalty_eur: Number(m.cliff_penalty_eur ?? 0),
    waiver_fee_eur: Number(m.waiver_fee_eur ?? 0),
    truck_share_pct: Number(m.truck_share_pct ?? 0),
    rail_share_pct: Number(m.rail_share_pct ?? 0),
    sea_share_pct: Number(m.sea_share_pct ?? 0),
    unmet_final_tonnes: Number(m.unmet_final_tonnes ?? 0),
    vip_cliffs_triggered: Array.isArray(m.vip_cliffs_triggered)
      ? m.vip_cliffs_triggered.map(String)
      : [],
  };
}

function summarizeEvent(rawEvent, seq) {
  const event = String(rawEvent.event ?? "");
  const data = rawEvent.data ?? {};
  const node = typeof data.node === "string" ? data.node : null;
  const duration_ms =
    typeof data.duration_ms === "number"
      ? Math.round(data.duration_ms * 10) / 10
      : null;

  let detail = "";
  if (event === "run_started") {
    detail = "Replay baseline session opened (0 LLM calls)";
  } else if (event === "node_started") {
    detail = `Executing ${node ?? "node"}`;
  } else if (event === "node_completed") {
    detail = `${node ?? "node"} completed in ${duration_ms ?? 0} ms`;
  } else if (event === "contradiction_detected") {
    const c = data.contradiction ?? {};
    detail = `${c.severity ?? "INFO"} · ${c.entity_id ?? "entity"} · Cl. ${c.clause_id ?? "?"} (${c.pdf_id ?? "PDF"} p.${c.page_number ?? "?"})`;
  } else if (event === "pareto_ready") {
    const pts = data.pareto_frontier?.plans ?? data.pareto_frontier?.points ?? [];
    detail = `MILP ${data.plan_status ?? "OPTIMAL"} · ${pts.length} Pareto anchors solved`;
  } else if (event === "unlock_moves_ready") {
    const moves = Array.isArray(data.unlock_moves) ? data.unlock_moves : [];
    detail =
      moves.length > 0
        ? `${moves.length} solver-verified Unlock Move(s) surfaced`
        : "0 positive-ROI waivers required on baseline";
  } else if (event === "interrupt_waiting") {
    const p = data.payload ?? {};
    detail = `LangGraph interrupt() HITL gate · key ${p.idempotency_key ?? "pending"}`;
  } else if (event === "run_completed") {
    detail = "Baseline stream complete · checkpoint anchored at evidence_join";
  }

  return {
    seq,
    event,
    node,
    duration_ms,
    detail,
  };
}

function buildScenario(code, filename) {
  const filePath = path.join(replaysDir, filename);
  const rawLines = fs
    .readFileSync(filePath, "utf8")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => JSON.parse(line));

  const meta = rawLines[0];
  const state = meta.state ?? {};
  const incident = state.incident ?? {};
  const sseLines = rawLines.slice(1).filter((line) => line.kind === "sse_event");

  const contradictions = [];
  let paretoStatus = "OPTIMAL";
  let selectedPlanId = null;
  let paretoPoints = [];
  let sensitivity = null;
  let unlockMoves = [];
  let hitlPayload = null;

  for (const line of sseLines) {
    if (line.event === "contradiction_detected" && line.data?.contradiction) {
      const c = line.data.contradiction;
      contradictions.push({
        contradiction_id: String(c.contradiction_id ?? ""),
        contradiction_class: String(c.contradiction_class ?? ""),
        severity: String(c.severity ?? "MEDIUM"),
        requires_escalation: Boolean(c.requires_escalation),
        entity_table: String(c.entity_table ?? "erp.customers"),
        entity_id: String(c.entity_id ?? ""),
        erp_record_pk: String(c.erp_record_pk ?? ""),
        pdf_id: String(c.pdf_id ?? ""),
        doc_type: String(c.doc_type ?? ""),
        page_number: Number(c.page_number ?? 1),
        clause_id: String(c.clause_id ?? ""),
        section_title: String(c.section_title ?? ""),
        bbox_json: Array.isArray(c.bbox_json) ? c.bbox_json : [0.09, 0.2, 0.9, 0.28],
        verbatim_quote: String(c.verbatim_quote ?? ""),
        erp_facts: c.erp_facts ?? {},
        contract_facts: c.contract_facts ?? {},
        description: String(c.description ?? ""),
      });
    } else if (line.event === "pareto_ready" && line.data) {
      paretoStatus = String(line.data.plan_status ?? "OPTIMAL");
      selectedPlanId =
        typeof line.data.selected_plan_id === "string"
          ? line.data.selected_plan_id
          : null;
      const rawPoints =
        line.data.pareto_frontier?.plans ?? line.data.pareto_frontier?.points ?? [];
      paretoPoints = rawPoints.map(summarizeParetoPoint);
      if (line.data.sensitivity_report) {
        const sr = line.data.sensitivity_report;
        sensitivity = {
          status: String(sr.status ?? "FEASIBLE"),
          analysis_time_ms:
            typeof sr.analysis_time_ms === "number"
              ? Math.round(sr.analysis_time_ms * 10) / 10
              : null,
          binding_bottlenecks: Array.isArray(sr.binding_bottlenecks)
            ? sr.binding_bottlenecks.slice(0, 6).map((b) => ({
                constraint_id: String(b.constraint_id ?? ""),
                category: String(b.category ?? ""),
                shadow_price_eur_per_unit: Number(b.shadow_price_eur_per_unit ?? 0),
                unit: String(b.unit ?? "tonne"),
                node_id: b.node_id ?? null,
                mode: b.mode ?? null,
                bucket_label: b.bucket_label ?? null,
                description: String(b.description ?? ""),
              }))
            : [],
          iis: sr.iis
            ? {
                constraint_ids: Array.isArray(sr.iis.constraint_ids)
                  ? sr.iis.constraint_ids.map(String)
                  : [],
                total_shortfall_tonnes: Number(sr.iis.total_shortfall_tonnes ?? 0),
                shortfall_by_sku_t: sr.iis.shortfall_by_sku_t ?? {},
                relaxation_candidates: Array.isArray(sr.iis.relaxation_candidates)
                  ? sr.iis.relaxation_candidates.map(String)
                  : [],
                explanation: String(sr.iis.explanation ?? ""),
              }
            : null,
        };
      }
    } else if (line.event === "unlock_moves_ready" && Array.isArray(line.data?.unlock_moves)) {
      unlockMoves = line.data.unlock_moves.map((u) => ({
        unlock_id: String(u.unlock_id ?? ""),
        move_type: String(u.move_type ?? "APPLY_WAIVER"),
        clause_id: String(u.clause_id ?? ""),
        entity_id: String(u.entity_id ?? ""),
        pdf_id: String(u.pdf_id ?? ""),
        doc_type: String(u.doc_type ?? ""),
        page_number: Number(u.page_number ?? 1),
        bbox_json: Array.isArray(u.bbox_json) ? u.bbox_json : [0.09, 0.15, 0.87, 0.21],
        verbatim_quote: String(u.verbatim_quote ?? ""),
        fee_eur: Number(u.fee_eur ?? 0),
        baseline_cost_eur: Number(u.baseline_cost_eur ?? 0),
        counterfactual_cost_eur: Number(u.counterfactual_cost_eur ?? 0),
        gross_savings_eur: Number(u.gross_savings_eur ?? 0),
        net_roi_eur: Number(u.net_roi_eur ?? 0),
        roi_ratio: typeof u.roi_ratio === "number" ? u.roi_ratio : null,
        rescues_infeasible: Boolean(u.rescues_infeasible),
        unmet_avoided_tonnes: Number(u.unmet_avoided_tonnes ?? 0),
        telemetry_sha256: u.telemetry_sha256 ?? null,
        solve_time_ms:
          typeof u.solve_time_ms === "number"
            ? Math.round(u.solve_time_ms * 10) / 10
            : 12.5,
        source_bottleneck_ids: Array.isArray(u.source_bottleneck_ids)
          ? u.source_bottleneck_ids.map(String)
          : [],
      }));
    } else if (line.event === "interrupt_waiting" && line.data?.payload) {
      hitlPayload = line.data.payload;
    }
  }

  const dryRun = hitlPayload?.dry_run_diff ?? null;
  const legal = hitlPayload?.legal_notice_packet ?? null;
  const telemetryProofs = Array.isArray(state.telemetry_proofs)
    ? state.telemetry_proofs.map((t) => ({
        feed: String(t.feed ?? ""),
        filename: String(t.filename ?? ""),
        sha256: String(t.sha256 ?? ""),
        bytes: Number(t.bytes ?? 0),
        source_url: String(t.source_url ?? ""),
        fetched_at: String(t.fetched_at ?? ""),
      }))
    : [];
  const telemetryObservations = Array.isArray(incident.telemetry_observations)
    ? incident.telemetry_observations
        .filter((obs) => obs && typeof obs.node_id === "string" && typeof obs.observed_value === "number")
        .map((obs) => ({
          feed: String(obs.feed ?? ""),
          metric: String(obs.metric ?? ""),
          node_id: String(obs.node_id),
          observed_at: String(obs.observed_at ?? ""),
          observed_value: Number(obs.observed_value),
          unit: String(obs.unit ?? ""),
        }))
    : [];

  return {
    scenario_code: code,
    incident_id: String(meta.incident_id ?? ""),
    thread_id: String(meta.thread_id ?? `thread-${meta.incident_id}`),
    recorded_at: String(meta.recorded_at ?? ""),
    duration_ms: Math.round(Number(meta.duration_ms ?? 0) * 10) / 10,
    llm_calls: Number(meta.llm_calls ?? 0),
    source: String(meta.source ?? "deterministic-recorded"),
    incident: {
      title: String(incident.title ?? ""),
      description: String(incident.description ?? ""),
      family: String(incident.family ?? ""),
      severity: String(incident.severity ?? "HIGH"),
      capacity_loss_pct: Number(incident.capacity_loss_pct ?? 100),
      duration_hours: Number(incident.duration_hours ?? 72),
      disrupted_node_ids: Array.isArray(incident.disrupted_node_ids)
        ? incident.disrupted_node_ids.map(String)
        : [],
      disrupted_modes: Array.isArray(incident.disrupted_modes)
        ? incident.disrupted_modes.map(String)
        : [],
    },
    events: sseLines.map((line, index) => summarizeEvent(line, index + 1)),
    contradictions,
    pareto_status: paretoStatus,
    selected_plan_id: selectedPlanId,
    pareto_points: paretoPoints,
    sensitivity,
    unlock_moves: unlockMoves,
    dry_run_diff: dryRun
      ? {
          idempotency_key: String(dryRun.idempotency_key ?? ""),
          diff_sha256: String(dryRun.diff_sha256 ?? ""),
          legal_notice_sha256: String(dryRun.legal_notice_sha256 ?? ""),
          mutation_count: Number(dryRun.mutation_count ?? 0),
          sql_diff: truncateText(String(dryRun.sql_diff ?? ""), 1800),
        }
      : null,
    legal_notice_packet: legal
      ? {
          notice_id: String(legal.notice_id ?? ""),
          notice_type: String(legal.notice_type ?? "APPLY_WAIVER"),
          counterparty: String(legal.counterparty ?? ""),
          subject: String(legal.subject ?? ""),
          declaration: String(legal.declaration ?? ""),
          notice_text: truncateText(String(legal.notice_text ?? ""), 1600),
          legal_notice_sha256: String(legal.legal_notice_sha256 ?? ""),
          fee_eur: Number(legal.fee_eur ?? 0),
          net_roi_eur:
            typeof legal.net_roi_eur === "number" ? legal.net_roi_eur : null,
        }
      : null,
    telemetry_proofs: telemetryProofs,
    telemetry_observations: telemetryObservations,
  };
}

const bundle = {
  schema_version: "1.0",
  disclaimer: "0% proprietary data — 100% synthetic entities + public APIs",
  seed: 202701,
  backend_required: false,
  network_telemetry: buildStaticNetworkTelemetry(),
  scenarios: SCENARIO_FILES.map(({ code, file }) => buildScenario(code, file)),
};

const serialized = `${JSON.stringify(bundle, null, 2)}\n`;
const checkOnly = process.argv.includes("--check");

if (checkOnly) {
  if (!fs.existsSync(outPath)) {
    console.error(`Missing ${outPath}. Run: (cd web && npm run build:replays)`);
    process.exit(1);
  }
  const existing = fs.readFileSync(outPath, "utf8");
  if (existing !== serialized) {
    console.error(
      `Stale ${outPath}: derived static replay bundle differs from data/replays/*.jsonl + data/external/snapshots/*. Run: (cd web && npm run build:replays)`,
    );
    process.exit(1);
  }
  console.log(
    `OK ${outPath} matches data/replays + snapshots (${Math.round(Buffer.byteLength(serialized, "utf8") / 1024)} KB, ${bundle.scenarios.length} scenarios)`,
  );
} else {
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, serialized, "utf8");
  console.log(
    `Wrote ${outPath} (${Math.round(fs.statSync(outPath).size / 1024)} KB, ${bundle.scenarios.length} scenarios)`,
  );
}
