import fs from "node:fs";
import path from "node:path";
import { Suspense } from "react";
import type { Metadata } from "next";
import { ReplayPlayerClient } from "@/components/replay/ReplayPlayerClient";
import type { StaticReplaysBundle } from "@/lib/replay-bundle";
import type { StaticEvalsBundle } from "@/lib/public-evals";

export const metadata: Metadata = {
  title: "Shareable Replay Player & Presenter Mode — Iberia Control Tower",
  description:
    "Zero-backend shareable Replay Player with permalink support and Guided Presenter Mode captions for recording 90-second and 5–8 minute demos.",
};

function loadBundle<T>(filename: string): T {
  const filePath = path.join(process.cwd(), "public", filename);
  return JSON.parse(fs.readFileSync(filePath, "utf8")) as T;
}

function ReplayFallback() {
  return (
    <div className="min-h-dvh bg-paper text-ink flex flex-col">
      <div className="h-rail border-b border-rule bg-paper-2" />
      <div className="flex-1 p-md flex flex-col gap-sm">
        <div className="ct-skeleton h-10 w-80" />
        <div className="ct-skeleton h-96 w-full" />
      </div>
    </div>
  );
}

export default function ReplayPage() {
  const replaysBundle = loadBundle<StaticReplaysBundle>("replays-bundle.json");
  const evalsBundle = loadBundle<StaticEvalsBundle>("evals.json");

  return (
    <Suspense fallback={<ReplayFallback />}>
      <ReplayPlayerClient
        replaysBundle={replaysBundle}
        evalsBundle={evalsBundle}
      />
    </Suspense>
  );
}
