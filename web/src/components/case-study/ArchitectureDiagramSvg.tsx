/**
 * Technical-Brutalist Obsidian schematic of the Closed-Loop Neuro-Symbolic
 * Control Tower architecture (Medallion Lakehouse -> Parallel Evidence ->
 * Pure domain/ MILP + Dual Shadow Prices ⇄ Waiver Arbitrage -> HITL ACID).
 *
 * Uses CSS token variables strictly (zero hardcoded magic hex).
 */
export function ArchitectureDiagramSvg() {
  return (
    <div className="border border-rule-2 bg-paper-3 p-md ct-ticks overflow-x-auto">
      <div className="flex flex-wrap items-center justify-between gap-sm pb-sm mb-sm border-b border-rule">
        <span className="ct-measure text-xs text-ink font-medium">
          CLOSED-LOOP NEURO-SYMBOLIC ARCHITECTURE · POTETO BOUNDARY
        </span>
        <span className="ct-measure text-[11px] text-muted">
          domain/ = 0 LLM · 0 DB · 0 HTTP IMPORTS (CI AST-ENFORCED)
        </span>
      </div>

      <svg
        viewBox="0 0 1040 320"
        role="img"
        aria-label="Closed-loop architecture showing Medallion Lakehouse, Parallel SQL and Contract RAG, Checkpoint Forking, Pure OR-Tools MILP feeding shadow prices back to Legal Waiver Arbitrage, and HITL ACID execution"
        className="w-full min-w-[780px] h-auto"
      >
        <defs>
          <marker
            id="ct-arrow"
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 8 5 L 0 9 z" fill="var(--color-muted)" />
          </marker>
          <marker
            id="ct-arrow-success"
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 8 5 L 0 9 z" fill="var(--color-success)" />
          </marker>
          <marker
            id="ct-arrow-accent2"
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 8 5 L 0 9 z" fill="var(--color-accent-2)" />
          </marker>
        </defs>

        {/* Pillar 1: Medallion Lakehouse */}
        <rect
          x="12"
          y="24"
          width="210"
          height="214"
          fill="var(--color-paper-2)"
          stroke="var(--color-rule-2)"
          strokeWidth="1"
        />
        <text
          x="26"
          y="46"
          fill="var(--color-accent-2)"
          fontSize="10"
          fontFamily="var(--font-outlier)"
        >
          01 // LAKEHOUSE (DELTA v0→v2)
        </text>
        <text
          x="26"
          y="68"
          fill="var(--color-ink)"
          fontSize="13"
          fontWeight="600"
          fontFamily="var(--font-display)"
        >
          Medallion + 5 Public APIs
        </text>
        <line
          x1="26"
          y1="80"
          x2="208"
          y2="80"
          stroke="var(--color-rule)"
          strokeWidth="1"
        />
        <text x="26" y="102" fill="var(--color-ink-2)" fontSize="11" fontFamily="var(--font-outlier)">
          · MITECO diesel · Open-Meteo
        </text>
        <text x="26" y="120" fill="var(--color-ink-2)" fontSize="11" fontFamily="var(--font-outlier)">
          · OSRM · DGT XML · REData CO2
        </text>
        <text x="26" y="146" fill="var(--color-muted)" fontSize="11" fontFamily="var(--font-outlier)">
          · delta-rs _delta_log v0..v2
        </text>
        <text x="26" y="164" fill="var(--color-warn)" fontSize="11" fontFamily="var(--font-outlier)">
          · Silver Quarantine (-450 t)
        </text>
        <text x="26" y="182" fill="var(--color-muted)" fontSize="11" fontFamily="var(--font-outlier)">
          · DuckDB + dbt Gold graph
        </text>
        <text x="26" y="218" fill="var(--color-accent-2)" fontSize="10" fontFamily="var(--font-outlier)">
          SHA-256 SNAPSHOT FALLBACK
        </text>

        {/* Arrow 1 -> 2 */}
        <line
          x1="222"
          y1="130"
          x2="254"
          y2="130"
          stroke="var(--color-muted)"
          strokeWidth="1.2"
          markerEnd="url(#ct-arrow)"
        />

        {/* Pillar 2: Parallel Evidence + Checkpoint Anchor */}
        <rect
          x="256"
          y="24"
          width="228"
          height="94"
          fill="var(--color-paper-2)"
          stroke="var(--color-rule-2)"
          strokeWidth="1"
        />
        <text x="270" y="45" fill="var(--color-accent-2)" fontSize="10" fontFamily="var(--font-outlier)">
          02A // IMPACT SQL (SYSTEM 2)
        </text>
        <text x="270" y="66" fill="var(--color-ink)" fontSize="12" fontWeight="600" fontFamily="var(--font-display)">
          DuckDB Gold Cascade Audit
        </text>
        <text x="270" y="86" fill="var(--color-muted)" fontSize="10.5" fontFamily="var(--font-outlier)">
          SELECT-only AST guard · retry ≤ 3
        </text>
        <text x="270" y="104" fill="var(--color-success)" fontSize="10.5" fontFamily="var(--font-outlier)">
          100% exact match (dev + golden)
        </text>

        <rect
          x="256"
          y="144"
          width="228"
          height="94"
          fill="var(--color-paper-2)"
          stroke="var(--color-rule-2)"
          strokeWidth="1"
        />
        <text x="270" y="165" fill="var(--color-accent-2)" fontSize="10" fontFamily="var(--font-outlier)">
          02B // CONTRACTS RAG (SYSTEM 2)
        </text>
        <text x="270" y="186" fill="var(--color-ink)" fontSize="12" fontWeight="600" fontFamily="var(--font-display)">
          Hybrid BM25 + pgvector BBox
        </text>
        <text x="270" y="206" fill="var(--color-muted)" fontSize="10.5" fontFamily="var(--font-outlier)">
          MSA + Addendum + Tariff + ADR
        </text>
        <text x="270" y="224" fill="var(--color-success)" fontSize="10.5" fontFamily="var(--font-outlier)">
          100% PyMuPDF bbox (1,174/1,174)
        </text>

        {/* Evidence Join Checkpoint Barrier */}
        <line
          x1="484"
          y1="71"
          x2="516"
          y2="130"
          stroke="var(--color-accent-2)"
          strokeWidth="1.2"
          markerEnd="url(#ct-arrow-accent2)"
        />
        <line
          x1="484"
          y1="191"
          x2="516"
          y2="134"
          stroke="var(--color-accent-2)"
          strokeWidth="1.2"
          markerEnd="url(#ct-arrow-accent2)"
        />

        {/* Pillar 3: Pure Symbolic domain/ Core + Feedback Loop */}
        <rect
          x="518"
          y="24"
          width="248"
          height="136"
          fill="var(--color-paper)"
          stroke="var(--color-success)"
          strokeWidth="1.4"
        />
        <text x="532" y="45" fill="var(--color-success)" fontSize="10" fontFamily="var(--font-outlier)">
          03 // PURE domain/ (OR-TOOLS MILP)
        </text>
        <text x="532" y="67" fill="var(--color-ink)" fontSize="13" fontWeight="600" fontFamily="var(--font-display)">
          72h Multi-Period MILP + IIS
        </text>
        <text x="532" y="88" fill="var(--color-ink-2)" fontSize="10.5" fontFamily="var(--font-outlier)">
          · 6h buckets · VIP stoppage cliffs
        </text>
        <text x="532" y="106" fill="var(--color-ink-2)" fontSize="10.5" fontFamily="var(--font-outlier)">
          · ADR Class 3 · Rail min-lots · CO2
        </text>
        <text x="532" y="124" fill="var(--color-success)" fontSize="10.5" fontFamily="var(--font-outlier)">
          · 0.0000% gap · Dual Shadow Prices
        </text>
        <text x="532" y="144" fill="var(--color-muted)" fontSize="10" fontFamily="var(--font-outlier)">
          Warm-start fork p95: 170.0 ms (&lt;300ms)
        </text>

        {/* Waiver Arbitrage Feedback Box */}
        <rect
          x="518"
          y="180"
          width="248"
          height="58"
          fill="var(--color-paper-2)"
          stroke="var(--color-warn)"
          strokeWidth="1"
        />
        <text x="532" y="199" fill="var(--color-warn)" fontSize="10" fontFamily="var(--font-outlier)">
          CLOSED-LOOP WAIVER ARBITRAGE
        </text>
        <text x="532" y="218" fill="var(--color-ink-2)" fontSize="10.5" fontFamily="var(--font-outlier)">
          Shadow Price / IIS → RAG → Re-Solve ROI
        </text>

        {/* Bidirectional loop arrows between MILP and Waiver Arbitrage */}
        <line
          x1="600"
          y1="160"
          x2="600"
          y2="178"
          stroke="var(--color-success)"
          strokeWidth="1.2"
          markerEnd="url(#ct-arrow-success)"
        />
        <line
          x1="684"
          y1="180"
          x2="684"
          y2="162"
          stroke="var(--color-success)"
          strokeWidth="1.2"
          markerEnd="url(#ct-arrow-success)"
        />

        {/* Arrow 3 -> 4 */}
        <line
          x1="766"
          y1="112"
          x2="798"
          y2="112"
          stroke="var(--color-muted)"
          strokeWidth="1.2"
          markerEnd="url(#ct-arrow)"
        />

        {/* Pillar 4: Verifier, HITL & ACID ERP Commit */}
        <rect
          x="800"
          y="24"
          width="228"
          height="214"
          fill="var(--color-paper-2)"
          stroke="var(--color-rule-2)"
          strokeWidth="1"
        />
        <text x="814" y="46" fill="var(--color-accent)" fontSize="10" fontFamily="var(--font-outlier)">
          04 // GUARDED EXECUTION
        </text>
        <text x="814" y="68" fill="var(--color-ink)" fontSize="13" fontWeight="600" fontFamily="var(--font-display)">
          System 1 + HITL ACID
        </text>
        <line
          x1="814"
          y1="80"
          x2="1014"
          y2="80"
          stroke="var(--color-rule)"
          strokeWidth="1"
        />
        <text x="814" y="102" fill="var(--color-ink-2)" fontSize="10.5" fontFamily="var(--font-outlier)">
          · System 1 Jev gate (212ms p95)
        </text>
        <text x="814" y="120" fill="var(--color-ink-2)" fontSize="10.5" fontFamily="var(--font-outlier)">
          · Git-style Postgres SQL diff
        </text>
        <text x="814" y="138" fill="var(--color-ink-2)" fontSize="10.5" fontFamily="var(--font-outlier)">
          · Legal Notice + telemetry SHA
        </text>
        <text x="814" y="164" fill="var(--color-warn)" fontSize="10.5" fontFamily="var(--font-outlier)">
          · LangGraph interrupt() HITL
        </text>
        <text x="814" y="182" fill="var(--color-success)" fontSize="10.5" fontFamily="var(--font-outlier)">
          · erp.execution_ledger ACID
        </text>
        <text x="814" y="218" fill="var(--color-muted)" fontSize="10" fontFamily="var(--font-outlier)">
          IDEMPOTENCY_KEY · 0 DOUBLE WRITE
        </text>

        {/* Bottom Zero-Recompute Time-Travel Fork Rail */}
        <rect
          x="256"
          y="258"
          width="772"
          height="46"
          fill="var(--color-paper-2)"
          stroke="var(--color-accent-2)"
          strokeWidth="1"
          strokeDasharray="4 3"
        />
        <text x="272" y="278" fill="var(--color-accent-2)" fontSize="10.5" fontFamily="var(--font-outlier)">
          TIME-TRAVEL CHECKPOINT FORK (PostgresSaver @ evidence_join · v1 → fork-1 → fork-2)
        </text>
        <text x="272" y="294" fill="var(--color-ink-2)" fontSize="10.5" fontFamily="var(--font-outlier)">
          0 re-calls to impact_sql_agent or contracts_rag_agent · Live NL bans &amp; 1-click Unlock Moves solved in &lt; 300 ms
        </text>
      </svg>
    </div>
  );
}
