"use client";

import { useState } from "react";
import type {
  DataRegionState,
  MedallionFlowResponse,
  MedallionLayerSummaryApi,
} from "@/types/control-tower";
import { CtStateFrame } from "@/components/ui/Primitives";
import { formatInt } from "@/components/workbench/format";

export interface MedallionFlowStripProps {
  data: MedallionFlowResponse | null;
  state: DataRegionState;
  errorMessage: string | null;
  onRetry: () => void;
  onJumpToQuarantine: () => void;
}

export function MedallionFlowStrip({
  data,
  state,
  errorMessage,
  onRetry,
  onJumpToQuarantine,
}: MedallionFlowStripProps) {
  const [selectedLayer, setSelectedLayer] = useState<"bronze" | "silver" | "gold" | null>(
    null,
  );

  const activeLayerObj: MedallionLayerSummaryApi | null =
    data?.layers.find((layer) => layer.layer === selectedLayer) ?? null;

  return (
    <section
      id="wb-medallion"
      aria-label="Medallion Bronze to Silver to Gold pipeline"
      className="scroll-mt-[144px] border-b border-rule bg-paper"
    >
      <div className="flex flex-wrap items-center justify-between gap-sm px-md py-sm border-b border-rule bg-paper-2">
        <div className="flex items-baseline gap-sm">
          <h2 className="text-sm font-medium text-ink">
            Medallion pipeline flow
          </h2>
          <span className="ct-measure text-xs text-muted">
            GET /lakehouse/medallion
          </span>
        </div>
        {data?.latest_delta_version !== null && data?.latest_delta_version !== undefined ? (
          <span className="ct-measure text-xs text-accent-2">
            _delta_log HEAD v{data.latest_delta_version}
          </span>
        ) : null}
      </div>

      <CtStateFrame
        state={state}
        emptyTitle="Medallion warehouse not built yet"
        emptyDescription="Run make seed && make pipeline to materialize Bronze Delta tables and Silver/Gold dbt-duckdb models."
        errorMessage={errorMessage}
        onRetry={onRetry}
        loadingRows={2}
      >
        {data ? (
          <div className="flex flex-col">
            <div className="grid grid-cols-1 md:grid-cols-[1fr_auto_1fr_auto_1fr] items-stretch divide-y md:divide-y-0 border-b border-rule">
              {data.layers.map((layer, index) => {
                const isSelected = selectedLayer === layer.layer;
                const accentClass =
                  layer.layer === "bronze"
                    ? "text-warn"
                    : layer.layer === "silver"
                      ? "text-accent-2"
                      : "text-success";

                return (
                  <div key={layer.layer} className="contents">
                    <button
                      type="button"
                      onClick={() =>
                        setSelectedLayer((prev) =>
                          prev === layer.layer ? null : layer.layer,
                        )
                      }
                      aria-expanded={isSelected}
                      className={`text-left p-md flex flex-col gap-xs transition-colors duration-micro ease-ct-out cursor-pointer ${
                        isSelected
                          ? "bg-paper-2 ct-ticks"
                          : "bg-paper hover:bg-paper-2"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-sm">
                        <span className={`ct-measure text-xs uppercase font-medium ${accentClass}`}>
                          {layer.layer}
                        </span>
                        <span
                          className={`ct-measure text-xs ${
                            layer.available ? "text-success" : "text-error"
                          }`}
                        >
                          {layer.available ? "READY" : "MISSING"}
                        </span>
                      </div>
                      <div className="flex items-baseline gap-md">
                        <span className="ct-measure text-hud-sub font-medium text-ink">
                          {formatInt(layer.total_rows)}
                        </span>
                        <span className="text-xs text-muted">
                          rows across{" "}
                          <span className="ct-measure text-ink-2">
                            {layer.table_count}
                          </span>{" "}
                          tables
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-xs">
                        <span className="text-xs text-muted-2 truncate">
                          {layer.engine}
                        </span>
                        <span className="ct-measure text-xs text-muted">
                          {isSelected ? "[-]" : "[+]"}
                        </span>
                      </div>
                    </button>

                    {index < data.layers.length - 1 ? (
                      <div
                        aria-hidden="true"
                        className="hidden md:flex items-center justify-center px-xs border-l border-r border-rule bg-paper-3 text-muted ct-measure text-sm"
                      >
                        -&gt;
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>

            {activeLayerObj ? (
              <div className="p-md bg-paper-3 border-b border-rule">
                <div className="flex flex-wrap items-center justify-between gap-sm mb-sm">
                  <span className="text-xs font-medium text-ink">
                    {activeLayerObj.layer.toUpperCase()} schema tables (
                    <span className="ct-measure">{activeLayerObj.table_count}</span>)
                  </span>
                  <span className="ct-measure text-xs text-muted truncate max-w-[60ch]">
                    {activeLayerObj.layer === "bronze"
                      ? data.bronze_dir
                      : data.warehouse_path}
                  </span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-x-md gap-y-2xs border-t border-rule pt-xs">
                  {activeLayerObj.tables.map((tbl) => {
                    const isQuarantine =
                      tbl.schema_name === "silver" &&
                      tbl.table_name === "quarantine_records";
                    return (
                      <div
                        key={`${tbl.schema_name}.${tbl.table_name}`}
                        className="flex items-center justify-between gap-sm py-2xs border-b border-rule-2"
                      >
                        {isQuarantine ? (
                          <button
                            type="button"
                            onClick={onJumpToQuarantine}
                            className="ct-measure text-xs text-error underline underline-offset-2 cursor-pointer text-left truncate"
                          >
                            {tbl.schema_name}.{tbl.table_name}
                          </button>
                        ) : (
                          <span className="ct-measure text-xs text-ink-2 truncate">
                            {tbl.schema_name}.{tbl.table_name}
                          </span>
                        )}
                        <span className="ct-measure text-xs text-muted shrink-0">
                          {formatInt(tbl.row_count)}
                          {tbl.latest_version !== null
                            ? ` · v${tbl.latest_version}`
                            : ""}
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
      </CtStateFrame>
    </section>
  );
}
