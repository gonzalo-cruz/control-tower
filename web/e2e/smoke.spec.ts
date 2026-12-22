import { expect, test, type Page } from "@playwright/test";

import {
  ablationFixture,
  baselineRunSseBody,
  chaosFixture,
  copilotAnswerFixture,
  deltaDiffFixture,
  feedsFixture,
  healthFixture,
  lakehouseHealthFixture,
  medallionFixture,
  networkTelemetryFixture,
  nodeAuditFixture,
  quarantineRecordsFixture,
  riskEnvelopeSseBody,
  simEventsSseBody,
  watchdogApproveSseBody,
  watchdogRecommendationsFixture,
  whatIfFixture,
  whyThisPlanFixture,
} from "./fixtures";

const API_RESPONSES: Record<string, unknown> = {
  "/health": healthFixture,
  "/lakehouse/health": lakehouseHealthFixture,
  "/lakehouse/delta-diff": deltaDiffFixture,
  "/lakehouse/medallion": medallionFixture,
  "/lakehouse/feeds": feedsFixture,
  "/lakehouse/quarantine/records": quarantineRecordsFixture,
  "/ablation": ablationFixture,
  "/chaos": chaosFixture,
  "/network/telemetry": networkTelemetryFixture,
  "/watchdog/recommendations": watchdogRecommendationsFixture,
};

async function mockApi(page: Page): Promise<void> {
  await page.route("**/*", async (route) => {
    const requestUrl = new URL(route.request().url());
    if (
      requestUrl.hostname !== "127.0.0.1" &&
      requestUrl.hostname !== "localhost"
    ) {
      await route.abort();
      return;
    }
    const { pathname } = requestUrl;
    if (pathname === "/incidents/INC-F1-01/run") {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: baselineRunSseBody,
      });
      return;
    }
    if (pathname === "/risk/envelope") {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: riskEnvelopeSseBody,
      });
      return;
    }
    if (pathname === "/sim/events") {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: simEventsSseBody,
      });
      return;
    }
    if (pathname === "/copilot/ask") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(copilotAnswerFixture),
      });
      return;
    }
    if (pathname.startsWith("/incidents/INC-F1-01/audit/")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(nodeAuditFixture),
      });
      return;
    }
    if (pathname === "/watchdog/recommendations/REC-WD-001/approve") {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        headers: {
          "X-Recommendation-Id": "REC-WD-001",
          "X-Fork-Branch-Id": "fork-2",
        },
        body: watchdogApproveSseBody,
      });
      return;
    }
    if (pathname === "/watchdog/recommendations/REC-WD-002/reject") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          recommendation_id: "REC-WD-002",
          queue_id: 2,
          status: "rejected",
          actor: "ops-lead",
          reason: "Awaiting carrier confirmation",
          branch_id: null,
          decided_at: "2026-12-21T18:04:00Z",
          card_sha256: "c".repeat(64),
          audit_event_id: 42,
        }),
      });
      return;
    }
    if (pathname === "/incidents/INC-F1-01/what-if") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(whatIfFixture),
      });
      return;
    }
    if (pathname === "/incidents/INC-F1-01/why-this-plan") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(whyThisPlanFixture),
      });
      return;
    }
    if (pathname.startsWith("/incidents/INC-F1-01/post-mortem/")) {
      await route.fulfill({
        status: 200,
        contentType: "application/pdf",
        headers: {
          "Content-Disposition":
            'attachment; filename="post-mortem-INC-F1-01-thread-INC-F1-01.pdf"',
          "X-Postmortem-SHA256": "a".repeat(64),
          "X-Postmortem-Signature": "sig-ed25519-demo",
          "X-Postmortem-Content-SHA256": "b".repeat(64),
          "X-Postmortem-Ledger-Signature": "ledger-sig-demo",
          "X-Postmortem-Cost-EUR": "0.00",
        },
        body: "%PDF-1.4\n%Control Tower Signed Post-Mortem\n%%EOF\n",
      });
      return;
    }
    const fixture = API_RESPONSES[pathname];
    if (fixture !== undefined) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(fixture),
      });
      return;
    }
    await route.continue();
  });
}

function collectPageErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  return errors;
}

test("Operations Theatre renders the 2.5D theatre, HUD, scrubber and inspector", async ({
  page,
}) => {
  const pageErrors = collectPageErrors(page);
  await mockApi(page);
  await page.goto("/");

  await expect(
    page.getByRole("region", { name: "Iberian 2.5D Operations Theatre" }),
  ).toBeVisible();
  const mapCanvas = page.getByLabel("2.5D Iberian Peninsula geospatial map");
  const mapFallback = page.getByRole("img", {
    name: "Iberian Peninsula schematic network fallback",
  });
  await expect(mapCanvas.or(mapFallback).first()).toBeVisible();

  await expect(
    page.getByRole("region", { name: "Live financial bleed telemetry HUD" }),
  ).toBeVisible();
  await expect(
    page.getByRole("region", {
      name: "72-hour cascade timeline scrubber and counterfactual branch switcher",
    }),
  ).toBeVisible();
  await expect(page.getByLabel("Control Console Inspector")).toBeVisible();
  await expect(page.getByLabel("Five Iberian telemetry feeds")).toContainText(
    "REData",
  );

  const timeReadout = page.getByTestId("scrubber-time-readout");
  const initialReadout = await timeReadout.textContent();
  await page.getByRole("button", { name: "Step forward 6 hours" }).click();
  await expect(timeReadout).not.toHaveText(initialReadout ?? "");

  await page.getByRole("button", { name: "Play 72-hour cascade playback" }).click();
  await expect(
    page.getByRole("button", { name: "Pause 72-hour cascade playback" }),
  ).toBeVisible();

  expect(pageErrors).toEqual([]);
});

test("Operations Theatre CI fallback renders the deterministic schematic map", async ({
  page,
}) => {
  const pageErrors = collectPageErrors(page);
  await mockApi(page);
  await page.goto("/?fallback=1");

  await expect(
    page.getByRole("img", {
      name: "Iberian Peninsula schematic network fallback",
    }),
  ).toBeVisible();
  await expect(page.getByLabel("2.5D Iberian Peninsula geospatial map")).toHaveCount(
    0,
  );
  await expect(
    page.getByRole("region", { name: "Live financial bleed telemetry HUD" }),
  ).toBeVisible();
  await expect(
    page.getByRole("region", {
      name: "72-hour cascade timeline scrubber and counterfactual branch switcher",
    }),
  ).toBeVisible();
  await expect(page.getByTestId("bleed-hud-hero-value")).toBeVisible();

  expect(pageErrors).toEqual([]);
});

test("Forensics Workbench renders every Medallion, quarantine, telemetry, ablation and chaos panel", async ({
  page,
}) => {
  const pageErrors = collectPageErrors(page);
  await mockApi(page);
  await page.goto("/?view=workbench");

  await expect(
    page.getByRole("heading", { name: "Forensics Workbench" }),
  ).toBeVisible();

  const medallion = page.locator("#wb-medallion");
  const delta = page.locator("#wb-delta");
  const quarantine = page.locator("#wb-quarantine");
  const feeds = page.locator("#wb-feeds");
  const ablation = page.locator("#wb-ablation");
  const chaos = page.locator("#wb-chaos");

  for (const section of [medallion, delta, quarantine, feeds, ablation, chaos]) {
    await expect(section).toBeVisible();
  }

  await expect(medallion).toContainText("READY");
  await expect(medallion).toContainText("440");
  await expect(delta).toContainText("erp_orders_raw");
  await delta.getByRole("button", { name: "v0 -> v1" }).click();
  await expect(delta).toContainText("external_weather_raw");
  await expect(quarantine).toContainText("450");
  await expect(quarantine).toContainText("TERM-PUE:ADD-LUB-40");
  await expect(feeds).toContainText("SHA MATCH");
  await expect(ablation).toContainText("TypeSafe Jev");
  await expect(ablation).toContainText("DeepSeek");
  await expect(chaos).toContainText("6/6 PASSED");
  await expect(chaos).toContainText("CH-01");

  expect(pageErrors).toEqual([]);
});

test("Command Rail switches between Operations Theatre and Forensics Workbench", async ({
  page,
}) => {
  const pageErrors = collectPageErrors(page);
  await mockApi(page);
  await page.goto("/");

  await page.getByRole("tab", { name: "Forensics Workbench" }).click();
  await expect(page).toHaveURL(/view=workbench/);
  await expect(
    page.getByRole("heading", { name: "Forensics Workbench" }),
  ).toBeVisible();

  await page.getByRole("tab", { name: "Operations Theatre" }).click();
  await expect(page).toHaveURL(/view=theatre/);
  await expect(
    page.getByRole("region", { name: "Iberian 2.5D Operations Theatre" }),
  ).toBeVisible();

  expect(pageErrors).toEqual([]);
});

test("v2.0 surfaces: Cost Meter HUD, Watchdog cards + map preview, async P50/P90 Pareto, What-If IIS, Why-this-plan & Post-mortem PDF", async ({
  page,
}) => {
  const pageErrors = collectPageErrors(page);
  await mockApi(page);
  await page.goto("/?fallback=1&tab=pareto");

  // 1. Cost Meter HUD: Replay €0.00 + Kill Switch drawer
  const costTrigger = page.getByTestId("cost-meter-trigger");
  await expect(costTrigger).toContainText("€0.00");
  await costTrigger.click();
  await expect(page.getByTestId("cost-meter-drawer-hero")).toContainText("€0.00");
  await page.getByTestId("cost-meter-kill-switch").click();
  await expect(costTrigger).toContainText("LLM OFF");
  await page.getByTestId("cost-meter-kill-switch").click();
  await costTrigger.click();

  // 2. Proactive Watchdog Recommendation Cards tray + hover impact preview + Approve & Fork / Reject
  await page.getByTestId("watchdog-tray-toggle").click();
  const card1 = page.getByTestId("recommendation-card-REC-WD-001");
  await expect(card1).toBeVisible();
  await card1.hover();
  await expect(page.getByTestId("map-impact-preview-banner")).toContainText(
    "Impact Preview · TERM-CAR",
  );

  // Reject card 2 with traceable reason
  const card2 = page.getByTestId("recommendation-card-REC-WD-002");
  await card2.getByRole("button", { name: "Reject" }).click();
  await card2.locator("input").fill("Awaiting carrier confirmation");
  await card2.getByRole("button", { name: "Confirm reject" }).click();
  await expect(card2).toContainText("rejected");

  // Approve & Fork card 1 -> live SSE fork_created
  await card1.getByRole("button", { name: "Approve & Fork" }).click();
  await expect(card1).toContainText("fork-2");
  await page.getByTestId("watchdog-tray-toggle").click();

  // 3. Inject baseline run -> async Monte Carlo SSE P50/P90 bands on Pareto SVG (2D+Z & 3D ISO)
  await page.getByRole("button", { name: "Inject", exact: true }).click();
  await expect(page.getByTestId("pareto-risk-strip")).toContainText("MC P50/P90");
  await expect(page.getByTestId("pareto-risk-strip")).toContainText("€189.0k");
  await expect(page.getByTestId("pareto-risk-band-svg")).toBeVisible();
  await page.getByRole("button", { name: "3D ISO" }).click();
  await expect(page.getByTestId("pareto-risk-band-svg")).toBeVisible();

  // 4. What-If NL multi-restriction + active constraint/IIS editor
  await page.getByTestId("what-if-editor-toggle").click();
  await expect(page.getByTestId("what-if-constraint-editor")).toBeVisible();
  await page.locator("#ct-what-if-input").fill("No uses Valencia y evita tren");
  await page.getByTestId("what-if-solve-btn").click();
  await expect(page.getByTestId("what-if-result-banner")).toContainText("INFEASIBLE");
  await expect(page.getByTestId("what-if-active-constraints")).toContainText("HUB-VAL");

  // 5. Why-this-plan drawer
  await page.getByTestId("why-this-plan-btn").click();
  const whyDrawer = page.getByTestId("why-this-plan-drawer");
  await expect(whyDrawer).toBeVisible();
  await expect(whyDrawer).toContainText("Discarded Alternatives (2)");
  await expect(whyDrawer).toContainText("CAP-TERM-CAR-T18");
  await whyDrawer.getByRole("button", { name: "Close" }).click();
  await expect(whyDrawer).toHaveCount(0);

  // 6. Signed Post-mortem PDF download in Commit tab
  await page.getByRole("tab", { name: /Commit/ }).click();
  const downloadPromise = page.waitForEvent("download");
  await page.getByTestId("post-mortem-pdf-btn").click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toContain("post-mortem-INC-F1-01");
  await expect(page.getByTestId("post-mortem-receipt-banner")).toContainText("€0.00");

  expect(pageErrors).toEqual([]);
});

test("v2.1 Theatre: Crisis Mode 1-click + POST /sim/events scrubber + 0.5x/1x/2x + 2x2 Compare + Narrator/Audit + Read-Only Copilot + 60fps @ 1440px", async ({
  page,
}) => {
  const pageErrors = collectPageErrors(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockApi(page);
  await page.goto("/?fallback=1");

  // 1. Modo Crisis 1-click calls POST /sim/events and paints 10 markers on T+0..T+72h
  await page.getByTestId("crisis-mode-btn").click();
  await expect(page.getByTestId("crisis-mode-btn")).toContainText("10 ev");
  await expect(page.getByTestId("sim-event-marker-1")).toBeVisible();
  await expect(page.getByTestId("sim-event-marker-10")).toBeVisible();

  // 2. Speed selector 0.5x / 1x / 2x and Auto-pause toggle on 72h scrubber
  await page.getByTestId("scrubber-speed-0.5").click();
  await expect(page.getByTestId("scrubber-speed-0.5")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await page.getByTestId("scrubber-speed-2").click();
  await expect(page.getByTestId("scrubber-speed-2")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(page.getByTestId("scrubber-autopause-toggle")).toContainText(
    "Auto-pause ON",
  );

  // 3. Crossing/selecting an event marker triggers live alert + auto-opens Recommendation Card
  await page.getByTestId("sim-event-marker-1").click();
  await expect(page.getByTestId("sim-event-live-alert")).toContainText("EVENT #1");
  await expect(page.locator("#watchdog-recommendations-tray")).toContainText(
    "Approve & Fork",
  );

  // 4. Seed copy + Permalink + 2x2 Ghost-vs-Fork compare modal
  await page.getByTestId("crisis-copy-seed-btn").click();
  await expect(page.getByTestId("crisis-copy-seed-btn")).toHaveText("Copied");
  await page.getByTestId("crisis-copy-permalink-btn").click();
  await expect(page).toHaveURL(/crisis=1/);
  await expect(page).toHaveURL(/seed=202701/);

  await page.getByTestId("compare-2x2-toggle-btn").click();
  const compareModal = page.getByTestId("compare-2x2-modal");
  await expect(compareModal).toBeVisible();
  await expect(page.getByTestId("compare-2x2-quadrant-no_action")).toBeVisible();
  await expect(page.getByTestId("compare-2x2-quadrant-v1")).toBeVisible();
  await expect(page.getByTestId("compare-2x2-quadrant-fork-1")).toBeVisible();
  await expect(page.getByTestId("compare-2x2-quadrant-fork-2")).toBeVisible();
  await compareModal.getByRole("button", { name: /Close/ }).click();
  await expect(compareModal).toHaveCount(0);

  // 5. Role/Subgraph Narrator & Per-Node Replay Audit Inspector in Graph tab
  await page.getByRole("button", { name: "Inject", exact: true }).click();
  await page.getByTestId("graph-subview-narrator").click();
  await expect(page.getByTestId("role-subgraph-narrator")).toContainText(
    "SG-1 · Evidence",
  );
  await expect(page.getByTestId("role-subgraph-narrator")).toContainText(
    "Operations Optimizer",
  );
  await page.getByTestId("graph-subview-audit").click();
  await expect(page.getByTestId("node-replay-audit-inspector")).toContainText(
    "optimizer",
  );
  await page
    .getByTestId("node-replay-audit-inspector")
    .getByRole("button", { name: /optimizer/i })
    .click();
  await expect(page.getByTestId("node-replay-audit-detail")).toContainText(
    "Prompt SHA-256",
  );

  // 6. Read-only Ops Copilot tab
  await page.getByRole("tab", { name: /Copilot/ }).click();
  await expect(page.getByTestId("copilot-readonly-badge")).toContainText(
    "READ-ONLY",
  );
  await page
    .getByTestId("copilot-question-input")
    .fill("List active contract contradictions and verified PDF clauses");
  await page.getByTestId("copilot-ask-btn").click();
  await expect(page.getByTestId("copilot-answer-card")).toContainText(
    "Clause 11.3",
  );
  await expect(page.getByTestId("copilot-answer-card")).toContainText(
    "VERIFIED BBOX",
  );

  // 7. 60 fps frame-pacing verification at 1440x900 under active playback
  const frameStats = await page.evaluate(
    () =>
      new Promise<{ frames: number; elapsedMs: number; fps: number }>((resolve) => {
        const start = performance.now();
        let frames = 0;
        const step = (now: number) => {
          frames += 1;
          if (now - start >= 500) {
            const elapsedMs = now - start;
            resolve({
              frames,
              elapsedMs,
              fps: Math.round((frames * 1000) / elapsedMs),
            });
            return;
          }
          requestAnimationFrame(step);
        };
        requestAnimationFrame(step);
      }),
  );
  expect(frameStats.fps).toBeGreaterThanOrEqual(55);

  // 8. Demo Reset cleanly restores pristine baseline
  await page.getByTestId("demo-reset-btn").click();
  await expect(page.getByTestId("crisis-mode-btn")).toContainText(
    "Crisis Mode · 1-Click",
  );
  await expect(page.getByTestId("scrubber-time-readout")).toHaveText("T+0h");

  expect(pageErrors).toEqual([]);
});
