"use client";

import Link from "next/link";
import type { ReactNode } from "react";

export type PublicRouteId = "tower" | "case-study" | "evals" | "replay";

export interface PublicTopRailProps {
  activeRoute: PublicRouteId;
  rightSlot?: ReactNode;
}

const NAV_ITEMS: readonly {
  id: PublicRouteId;
  href: string;
  label: string;
  code: string;
}[] = [
  { id: "tower", href: "/", label: "Operations Tower", code: "00" },
  { id: "case-study", href: "/case-study", label: "Case Study", code: "01" },
  { id: "evals", href: "/evals", label: "Evals", code: "02" },
  { id: "replay", href: "/replay", label: "Replay Player", code: "03" },
];

export function PublicTopRail({ activeRoute, rightSlot }: PublicTopRailProps) {
  return (
    <header className="sticky top-0 z-[300] w-full bg-paper border-b border-rule">
      <div className="min-h-rail flex flex-wrap items-center justify-between gap-sm px-md py-2xs">
        <div className="flex items-center gap-md min-w-0">
          <Link
            href="/case-study"
            className="flex items-center gap-xs text-sm font-medium text-ink tracking-tight whitespace-nowrap no-underline hover:text-ink"
          >
            <span>Iberia Control Tower</span>
            <span className="ct-measure text-[11px] text-muted border border-rule-2 bg-paper-3 px-2xs py-[1px]">
              v2.1
            </span>
          </Link>

          <nav
            aria-label="Public portfolio surfaces"
            className="inline-flex items-center bg-paper-3 border border-rule-2 p-[2px] overflow-x-auto max-w-full"
          >
            {NAV_ITEMS.map((item) => {
              const isActive = activeRoute === item.id;
              return (
                <Link
                  key={item.id}
                  href={item.href}
                  aria-current={isActive ? "page" : undefined}
                  className={`flex items-center gap-2xs px-sm py-[5px] text-xs font-medium whitespace-nowrap no-underline transition-colors duration-micro ease-ct-out ${
                    isActive
                      ? "bg-accent text-accent-ink"
                      : "bg-transparent text-muted hover:text-ink"
                  }`}
                >
                  <span
                    className={`ct-measure text-[10px] ${
                      isActive ? "text-accent-ink/70" : "text-muted-2"
                    }`}
                  >
                    {item.code}
                  </span>
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </nav>
        </div>

        <div className="flex items-center gap-sm shrink-0">
          <span
            className="hidden xl:inline-flex items-center gap-xs border border-rule bg-paper-3 px-xs py-[4px] text-[11px] ct-measure text-muted"
            title="Zero proprietary data — 100% synthetic entities + 5 public zero-key APIs"
          >
            <span className="w-1.5 h-1.5 bg-success inline-block" aria-hidden="true" />
            0% PROPRIETARY · SYNTHETIC + PUBLIC APIS
          </span>
          {rightSlot}
        </div>
      </div>
    </header>
  );
}
