# Control Tower v2 — Roadmap Aprobado (v2.0 + v2.1)

> Estado: **aprobado como plan de arquitectura y backlog** (tareas propuestas en `kanvas.json`, bloqueadas detrás de `GT-07` hasta cerrar v1 `F5` + `F6`).
> Objetivo: consolidar el flagship personal Tier S+ de FDE / AI Engineering con autonomía controlada, gemelo digital ibérico ampliado y narrativa FDE completa (`Iberia Polymers`), eliminando el relleno de bajo ROI y los *faux-agents*.

## Premisas no negociables (heredadas de v1 + reforzadas en v2)

1. **v1 primero:** ninguna rama de v2 se abre hasta cerrar `F5-04`, `GT-06`, `F6-01..03` y `GT-07` (URL pública viva, `golden` congelado en `main`, vídeo 90 s).
2. **Frontera Poteto (`domain/` puro):** todo el Event Engine, el MILP 2 velocidades, Monte Carlo P90, Force Majeure, IIS/shadow prices y verifier viven en `src/control_tower/domain/` sin imports de LLM, LangGraph, DB ni HTTP.
3. **Sin inflación de agentes:** máximo **4 subgrafos LangGraph** y **5–6 roles reales**. Lo determinista (`Watchdog`, `Monte Carlo`, `Synthesizer`, `Post-mortem`) se implementa como nodos/servicios puros, nunca como "agentes" de marketing.
4. **SLA interactivo protegido (`fork_p95 < 300 ms`):** cap de **18–20 hubs ES+PT**, warm-start + alcance por corredor activo para el fork síncrono, y **Monte Carlo P90 asíncrono (`< 2 s` por SSE)**.
5. **Control estricto de coste LLM:** `replay = €0.00` (default en demo pública y CI), `demo-live <= €0.05/incidente` tras `X-Admin-Key`, caché content-addressed y kill switch `LLM_DISABLED=true`.
6. **Disciplina de evals y tests:** `golden` (15 incidentes v1) no se toca jamás; las nuevas métricas corren en `events_dev` (30 eventos por seed). Política E2E-first (`AGENTS.md` Regla 7) + `make verify` verde en cada gate.

## Fuera de alcance (explícitamente podado)

- **Capa enterprise pesada:** conectores reales SAP/Oracle/TMS, SSO/SCIM, RBAC/ABAC, WORM, multi-tenant, Helm/K8s, Slack/Teams.
- **Extras de bajo ROI descartados:** `Policy Lab` (simulador paralelo), `Scenario Studio` full UI builder (cubierto por What-If NL + seed + permalink), soporte `Local Ollama`, notas/comentarios CRUD por rama, los 3 plugins redundantes (`mock_tms`, `policy_playbooks`, `webhook_notifier`) y la fragmentación en 16 faux-agents.

---

## Release v2.0 — Autonomous Event-Driven Tower

**Meta:** pasar de torre reactiva a torre proactiva que detecta eventos reproducibles por seed, recomienda una acción con ROI demostrado por el solver, pide aprobación humana y bifurca con `0` recómputo en `evidence_join`.

### 1. Stochastic Event Engine (`domain/events`, puro y determinista)
- PRNG determinista por `(seed, scenario, event_rate)`.
- **Taxonomía cerrada de 10 tipos de evento** con contrato Pydantic (`event_type`, severidad, nodos/aristas/modos/SKUs afectados, curva duración/severidad, `legal_trigger`, `telemetry_proof_sha256`, cascadas):
  1. `PORT_STRIKE` (huelga portuaria)
  2. `CORRIDOR_CLOSURE_DGT` (cierre de corredor / accidente DGT)
  3. `MARINE_STORM` (tormenta marina / oleaje Open-Meteo)
  4. `REFINERY_OUTAGE` (avería de refinería / proveedor)
  5. `CARRIER_CAPACITY_DROP` (caída o quiebra de capacidad de carrier)
  6. `DEMAND_SPIKE` (pico inesperado de demanda VIP)
  7. `FUEL_PRICE_SHOCK` (subida abrupta MITECO / energía REData)
  8. `CONTRACT_ADDENDUM` (addendum contractual entrante)
  9. `WAREHOUSE_FAULT` (avería de almacén / pérdida de buffer)
  10. `CUSTOMS_INSPECTION` (retención aduanera / inspección ADR)
- Ingesta en Delta Bronze + endpoint `POST /sim/events` + streaming SSE.

### 2. MILP 2 Velocidades (Warm-Start `< 300 ms` + Monte Carlo P90 Async)
- **Velocidad 1 (síncrona, `< 300 ms`):** fork determinista con **warm-start** desde el plan base y alcance por corredor activo, garantizando `fork_p95 < 300 ms` incluso al escalar a 18–20 hubs.
- **Velocidad 2 (asíncrona, `< 2 s` por SSE):** `domain/risk.py` muestrea `N = 20–30` escenarios del Event Engine y emite P50/P90 de Coste EUR, Retraso h, Scope 3 tCO2e y `VaR`, pintando bandas de riesgo sobre el Pareto SVG sin bloquear el fork.

### 3. Proactive Watchdog -> Approve & Auto-Fork
- Monitor periódico (determinista: umbrales + EWMA) sobre los 5 feeds públicos y `erp.*`, con dedupe, cooldown y cola persistente.
- **Recommendation Card:** impacto esperado, ROI neto verificado por OR-Tools, shadow price causal, cláusula PDF/bbox y hashes de evidencia.
- `Approve & Fork` crea rama en `evidence_join` con **0 recómputo** de SQL/RAG; `Reject` registra motivo para `events_dev`. Mantiene `interrupt()`, `idempotency_key` y verifier fail-closed.

### 4. Arquitectura de 4 Subgrafos LangGraph (5–6 Roles Reales) + LLM Budget Guard
- **4 subgrafos tipados:** `data_graph`, `contracts_graph`, `decision_graph`, `action_graph`.
- **Roles reales (5 en v2.0 + 1 en v2.1):**
  1. `Event Triage` (System 1 Jev `Choice`/`Score` + reglas)
  2. `SQL Impact` (System 2 DeepSeek, 1 llamada + 1 retry acotado tras AST guard DuckDB)
  3. `Contracts & Contradiction` (Retrieval + System 2 batch acotado + `PyMuPDF` bbox verifier)
  4. `Independent Critic` (System 1 Jev `Noul` + heurísticas fail-closed; solo bloquea/escala)
  5. `Legal Drafting` (System 2 DeepSeek solo para redacción del aviso FM/waiver con citas ya verificadas)
  6. *(v2.1)* `Ops Copilot` (read-only on-demand con tools de consulta y citas)
- **Nodos deterministas puros (0 EUR, no LLM):** `Watchdog`, `Monte Carlo Risk`, `Recommendation Synthesizer`, `Post-mortem PDF Generator`.
- **Budget Guard en `graph/llm.py`:** `LLM_MAX_CALLS_PER_RUN`, `LLM_MAX_COST_PER_RUN_EUR=0.05`, `LLM_DAILY_BUDGET_EUR=1.00`, `LLM_DISABLED=true`, caché content-addressed `(role, prompt_version, model, input_hash)`, fallback determinista trazado en MLflow.

### 5. What-If NL Multi-Restricción + Explicabilidad + Post-mortem PDF
- NL -> DSL Pydantic -> restricciones OR-Tools (si es inviable, IIS exacto + editor de restricciones activas).
- Panel **"Why this plan?"** (alternativas descartadas + coste marginal de cada restricción) y **Post-mortem PDF firmado** (ReportLab, determinista desde el ledger con citas, hashes y forks).
- **Eval `events_dev`:** 30 eventos deterministas por seed (detección, aceptación de recomendación, calibración P90, `fork_p95 < 300 ms`, `0-recompute`, coste LLM).

### Gate v2.0 (`GT-08`)
- Evento aleatorio inyectado -> recomendación `< 2 s` -> `Approve & Fork` `< 300 ms` con Ghost diff -> bandas P90 async -> Post-mortem PDF firmado.
- `events_dev` PASS (sin tocar `golden` v1), `Cost Meter HUD` mostrando `€0.00` en Replay, `make verify` verde.

---

## Release v2.1 — Iberian Digital Twin 2.0, Plugin Kit & FDE Customer Story

**Meta:** ampliar la red ibérica con marítimo real bajo cap de rendimiento, demostrar extensibilidad limpia con 4 plugins locales y empaquetar la historia FDE completa de `Iberia Polymers` lista para entrevistas y demo pública.

### 1. Red Iberia 18–20 Hubs ES+PT + Sea-Lanes GeoJSON
- Escala controlada de 8 a **18–20 hubs** (refinerías, puertos clave de España + Sines/Lisboa/Porto + hubs interiores) y **35–40 clientes sintéticos** con contratos PDF/bbox reales.
- Aristas `SEA` sobre **GeoJSON cacheado** (rutas marítimas reales, no líneas rectas), `TripsLayer` de convoyes marítimos y overlay de tormentas/oleaje (Open-Meteo Marine).
- +5 escenarios nuevos reproducibles por seed (huelga portuaria, tormenta atlántica, avería refinería, cierre ferroviario, pico demanda) y **benchmark obligatorio `fork_p95 < 300 ms`** en `make verify`.

### 2. Plugin Kit Local (4 Conectores Core con Contract Tests)
- `PluginProtocol` + entry points + `uv run plugins list|validate` + config Pydantic via `ENABLED_PLUGINS` (solo plugins locales versionados, sin ejecución remota).
- **4 plugins incluidos:**
  1. `csv_topology_import` (importador de topología externa: prueba que no está hardcodeado a Iberia)
  2. `webhook_events` (ingesta de eventos vía webhook tipado)
  3. `pdf_folder_watcher` (detección de nuevos PDFs/addendums)
  4. `mock_erp_odata` (adapter ERP lectura + propuesta de escritura con contract tests)

### 3. Ops Copilot Read-Only, Memoria `pgvector`, Addendum Watcher y Replay por Nodo
- **Ops Copilot (read-only, on-demand):** chat con herramientas de solo lectura sobre estado, SSE, DB y lineage, con citas verificadas y rate limit (nunca SQL de escritura).
- **Memoria `pgvector`:** incidentes pasados, decisiones aceptadas y fiabilidad histórica de carriers (contexto estructurado).
- **Addendum Watcher:** detecta PDF nuevo/modificado vía `pdf_folder_watcher` y propone diff de reglas ERP detrás de aprobación humana.
- **Replay por nodo** (input/output/coste/latencia/prompt-hash por run) + tests adversariales de prompt injection en PDFs + GC de ramas antiguas.

### 4. Teatro 2.5D v2.1 + `Iberia Polymers` FDE Customer Story + Ops
- **Teatro 2.5D (60 fps a 1440 px):** barcos animados, colas de puerto, tormentas, **Modo Crisis 1-click** con seed visible + permalink + Demo Reset, comparación **2x2** Ghost-vs-Fork y barra lateral narrada.
- **Track FDE `Iberia Polymers` (cliente de referencia sintético):**
  - **Encuadre narrativo:** inspirado en patrones operativos del sector energético/industrial observados durante las prácticas en Repsol (logística multimodal, contratos complejos en PDF y coste oculto de interrupciones), pero construido con **0% datos propietarios** (100% entidades sintéticas + 5 APIs públicas españolas/UE, disclaimer explícito en README y `/case-study`).
  - Docs ejecutivos: one-pager, discovery guide (10–12 preguntas), guía de objeciones con sección empírica **"Why Not Just an LLM?"** (datos reales de ablación MLflow: `DeepSeek` 61.5% fallbacks / `15.3 s` p95 vs `Jev` 0% fallbacks / `212 ms` p95 + `OR-Tools` determinista), modelo ROI editable (cifras explícitamente simuladas) y guion de demo 5–8 min.
  - Superficies públicas: **`/case-study`** estático (con botón *Launch Replay*), **`/evals`** con JSON estático (sin exponer MLflow), **Presenter Mode** con captions para grabar vídeo y **Replay Player** compartible por permalink.
  - **Deployment & Ops:** clean-clone verificado, runbook operativo (rollback, backup/restore Postgres, rotación de claves, kill switch LLM), headers/CORS/rate-limit y SLOs best-effort honestos.

### Gate v2.1 (`GT-09`)
- Mapa 18–20 hubs + sea-lanes GeoJSON a 60 fps, `fork_p95 < 300 ms` verificado en CI.
- 4 plugins con contract tests, Ops Copilot read-only + tests prompt-injection verdes.
- `/case-study` + `/evals` + Presenter Mode + runbook operativos, `make verify` verde y vídeo v2 grabado.

---

## Decisiones de Arquitectura y Mapa Kanvas

- **ADRs:** `D20`–`D25` documentadas en [03-decisions.md](file:///home/gonza/Gonzalo/Proyectos/control-tower/docs/03-decisions.md).
- **Kanvas (`kanvas.json`):** 14 tareas nuevas (`6` en `V2.0 · Autonomous Tower` + `1` en `Design [UI]` + `GT-08`; `4` en `V2.1 · Digital Twin & FDE` + `2` en `Design [UI]` + `GT-09`), todas en estado `proposed` y dependientes de `GT-07`.
