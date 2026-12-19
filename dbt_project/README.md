# dbt-duckdb Medallion project (F1-05)

Layered dbt project reading Bronze Delta tables in place with DuckDB's `delta`
extension (`delta_scan`) and materializing typed Silver + telemetry-enriched Gold
tables plus quarantine contracts (D2, D14, D16).

## Layers

- **staging (views):** typed Bronze ERP (`orders`, `inventory`, `shipments`,
  `telemetry_events`) and the five real feeds (MITECO, Open-Meteo, OSRM, DGT
  DATEX II XML, REData grid carbon). Telemetry schema drift
  (`delay_mins -> eta_slip_minutes`) and DGT XML rejection rules are normalized
  here.
- **silver (tables):** `orders`, `inventory`, `shipments`, `telemetry_events`,
  `fuel_prices`, `weather_conditions`, `dgt_incidents`, `grid_carbon`,
  `quarantine_records` (corrupt ERP rows + malformed DGT XML).
- **gold (tables):** `network_edges` (OSRM km/hours/GeoJSON, MITECO diesel
  EUR/km, Open-Meteo storm risk, DGT corridor incidents, REData rail gCO2/t-km),
  `dependency_graph` (`hours_to_buffer_depletion`, SPOF flag), `order_exposure`,
  and `lakehouse_health_metrics` (D2/D14/D16).

Reference seeds (`ref_network_*`, `ref_dgt_corridor_waypoints`) mirror
`src/control_tower/synthetic/network.py` and
`src/control_tower/external/dgt_datex2.py`; the integration test guards parity.

## Run

```bash
# from repo root: materialize Bronze Delta v0 -> v1 -> v2 first
uv run python -m control_tower.lakehouse.dirty_injector --force

# from dbt_project/ (profiles.yml is picked up from cwd)
cd dbt_project
uv run dbt build   # seeds + models + schema/singular tests
uv run dbt test
```

Override paths with `DUCKDB_PATH` / `BRONZE_DELTA_DIR` environment variables if
needed (defaults: `../data/control_tower.duckdb`,
`../data/delta/bronze` relative to `dbt_project/`).
