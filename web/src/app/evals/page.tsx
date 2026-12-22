import fs from "node:fs";
import path from "node:path";
import type { Metadata } from "next";
import Link from "next/link";
import { PublicTopRail } from "@/components/shell/PublicTopRail";
import { EvalsDashboardClient } from "@/components/evals/EvalsDashboardClient";
import type { StaticEvalsBundle } from "@/lib/public-evals";

export const metadata: Metadata = {
  title: "Verified Evals & Ablations — Iberia Control Tower",
  description:
    "Static, MLflow-free empirical evaluation report: v1 frozen golden (15), v2 events_dev (30), System 1 Jev vs System 2 DeepSeek ablations, and 6/6 Chaos resilience suite.",
};

function loadStaticEvalsBundle(): StaticEvalsBundle {
  const filePath = path.join(process.cwd(), "public", "evals.json");
  const raw = fs.readFileSync(filePath, "utf8");
  return JSON.parse(raw) as StaticEvalsBundle;
}

export default function EvalsPage() {
  const bundle = loadStaticEvalsBundle();

  return (
    <div className="min-h-dvh bg-paper text-ink flex flex-col">
      <PublicTopRail
        activeRoute="evals"
        rightSlot={
          <Link
            href="/case-study"
            className="ct-btn min-h-[30px] text-xs no-underline"
          >
            Case Study
          </Link>
        }
      />
      <EvalsDashboardClient bundle={bundle} />
    </div>
  );
}
