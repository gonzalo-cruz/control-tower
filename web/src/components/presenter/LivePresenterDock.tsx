"use client";

import { useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { PresenterCaptionBar } from "@/components/presenter/PresenterCaptionBar";
import type { PresenterScriptId } from "@/lib/presenter";

/**
 * Lightweight Guided Presenter Mode overlay mounted on `/` (`page.tsx`)
 * whenever `?presenter=1` is present in the URL — enabling live 1080p/60fps
 * video recording captions over the 2.5D WebGL Operations Theatre without
 * modifying `ControlTowerShell.tsx`.
 */
export function LivePresenterDock() {
  const searchParams = useSearchParams();
  const urlRequested = searchParams.get("presenter") === "1";
  const urlScript: PresenterScriptId =
    searchParams.get("script") === "fde-6min" ? "fde-6min" : "90s";
  const urlBeat = Number.parseInt(searchParams.get("beat") ?? "0", 10);

  const [active, setActive] = useState(urlRequested);
  const [scriptId, setScriptId] = useState<PresenterScriptId>(urlScript);
  const [beatIndex, setBeatIndex] = useState(Number.isFinite(urlBeat) ? urlBeat : 0);
  const [captionsVisible, setCaptionsVisible] = useState(
    searchParams.get("captions") !== "0",
  );
  const [cleanFeed, setCleanFeed] = useState(searchParams.get("clean") === "1");
  const [autoAdvance, setAutoAdvance] = useState(false);

  useEffect(() => {
    setActive(urlRequested);
  }, [urlRequested]);

  return (
    <PresenterCaptionBar
      active={active}
      scriptId={scriptId}
      beatIndex={beatIndex}
      captionsVisible={captionsVisible}
      cleanFeed={cleanFeed}
      autoAdvance={autoAdvance}
      onScriptChange={(nextScript) => {
        setScriptId(nextScript);
        setBeatIndex(0);
        setAutoAdvance(false);
      }}
      onBeatChange={setBeatIndex}
      onToggleCaptions={() => setCaptionsVisible((v) => !v)}
      onToggleCleanFeed={() => setCleanFeed((v) => !v)}
      onToggleAutoAdvance={() => setAutoAdvance((v) => !v)}
      onExit={() => {
        setActive(false);
        setAutoAdvance(false);
        setCleanFeed(false);
        if (typeof window !== "undefined") {
          const url = new URL(window.location.href);
          url.searchParams.delete("presenter");
          window.history.replaceState(null, "", url.toString());
        }
      }}
    />
  );
}
