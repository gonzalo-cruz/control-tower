import { Suspense } from "react";
import { ControlTowerShell } from "@/components/shell/ControlTowerShell";
import { LivePresenterDock } from "@/components/presenter/LivePresenterDock";

function ShellFallback() {
  return (
    <div className="min-h-dvh bg-paper text-ink flex flex-col">
      <div className="h-rail border-b border-rule bg-paper-2" />
      <div className="flex-1 p-md flex flex-col gap-sm">
        <div className="ct-skeleton h-10 w-72" />
        <div className="ct-skeleton h-64 w-full" />
      </div>
    </div>
  );
}

export default function HomePage() {
  return (
    <Suspense fallback={<ShellFallback />}>
      <ControlTowerShell />
      <LivePresenterDock />
    </Suspense>
  );
}
