import { expect, test, type Page } from "@playwright/test";

function collectPageErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  return errors;
}

async function blockExternalAndBackendTraffic(page: Page): Promise<void> {
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    // Allow Next.js dev/start localhost origin; abort any external/API port calls to prove 100% zero-backend operation
    if (
      (url.hostname === "127.0.0.1" || url.hostname === "localhost") &&
      url.port !== "8000"
    ) {
      await route.continue();
      return;
    }
    await route.abort();
  });
}

test("/case-study renders Iberia Polymers dossier, live editable ROI calculator and Launch Replay CTA", async ({
  page,
}) => {
  const pageErrors = collectPageErrors(page);
  await blockExternalAndBackendTraffic(page);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/case-study");

  await expect(
    page.getByRole("heading", { name: /Iberia Polymers/i }),
  ).toBeVisible();
  await expect(page.getByText(/0% PROPRIETARY DATA/i).first()).toBeVisible();

  // Verify ROI presets & live recalculation
  await expect(page.getByTestId("roi-net-benefit-value")).toHaveText("€588,040");
  await expect(page.getByTestId("roi-pct-value")).toHaveText("660.7%");

  await page.getByTestId("roi-preset-conservative").click();
  await expect(page.getByTestId("roi-net-benefit-value")).toHaveText("€109,680");

  await page.getByTestId("roi-input-disruptionsPerYear").fill("25");
  await expect(page.getByTestId("roi-net-benefit-value")).not.toHaveText(
    "€109,680",
  );

  // Navigate via Launch Replay CTA
  await page.getByTestId("launch-replay-cta").click();
  await expect(page).toHaveURL(/\/replay\?s=S1/);
  await expect(page.getByTestId("replay-iberian-map")).toBeVisible();

  expect(pageErrors).toEqual([]);
});

test("/evals renders static JSON metrics (v1 golden, v2 events_dev, Jev vs DeepSeek ablation, 6/6 chaos)", async ({
  page,
}) => {
  const pageErrors = collectPageErrors(page);
  await blockExternalAndBackendTraffic(page);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/evals");

  await expect(page.getByTestId("evals-kpi-golden")).toContainText("15/15 PASS");
  await expect(page.getByTestId("evals-kpi-events-dev")).toContainText(
    "30/30 PASS",
  );
  await expect(page.getByTestId("evals-kpi-chaos")).toContainText("6/6 PASS");

  // Switch split tab to v2 events_dev and verify isolated zero-golden metric
  await page.getByTestId("split-tab-v2_events_dev").click();
  await expect(page.getByTestId("active-split-panel")).toContainText(
    "170.0 ms",
  );
  await expect(page.getByTestId("active-split-panel")).toContainText(
    "golden used: 0",
  );

  // Switch ablation runs (pre-fix 61.5% fallbacks -> golden post-fix)
  await expect(page.getByTestId("ablation-active-panel")).toContainText(
    "61.5%",
  );
  await page.getByTestId("ablation-tab-golden_post_fix_frozen").click();
  await expect(page.getByTestId("ablation-active-panel")).toContainText(
    "9318.1 ms",
  );

  await expect(page.getByTestId("chaos-matrix")).toContainText("CH-01");
  await expect(page.getByTestId("chaos-matrix")).toContainText("CH-06");

  expect(pageErrors).toEqual([]);
});

test("/replay runs zero-backend from shareable permalink with Guided Presenter Mode captions", async ({
  page,
}) => {
  const pageErrors = collectPageErrors(page);
  await blockExternalAndBackendTraffic(page);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(
    "/replay?s=S1&t=36&branch=no_action&lens=events&presenter=1&script=90s&beat=0",
  );

  await expect(page.getByTestId("replay-iberian-map")).toBeVisible();
  await expect(page.getByTestId("presenter-caption-bar")).toBeVisible();
  await expect(page.getByTestId("presenter-caption-text")).toContainText(
    "Mediterranean storm",
  );

  // Step Presenter beat forward -> automatically choreographs lens to PDF BBox evidence (all 10 S1 contradictions selectable)
  await page.getByRole("button", { name: "Next presenter beat" }).click();
  await expect(page.getByTestId("presenter-caption-text")).toContainText(
    "bounding-box coordinates",
  );
  await expect(page.getByTestId("replay-pdf-bbox-highlight")).toBeVisible();
  await expect(
    page.getByTestId("replay-contradictions-list").getByRole("button"),
  ).toHaveCount(10);

  // Step to Beat 3 -> Pareto & Unlocks + Force Majeure 11.3
  await page.getByRole("button", { name: "Next presenter beat" }).click();
  await expect(page.getByTestId("replay-unlock-11.3")).toBeVisible();

  // Step to Beat 4 -> fork-2 active & 0 SQL/RAG recompute
  await page.getByRole("button", { name: "Next presenter beat" }).click();
  await expect(page).toHaveURL(/branch=fork-2/);
  await expect(page).toHaveURL(/beat=3/);

  // Toggle Clean Feed recording mode & restore
  await page.getByRole("button", { name: "Clean Feed" }).click();
  await expect(page.getByTestId("presenter-restore-controls")).toBeVisible();
  await page.getByTestId("presenter-restore-controls").click();
  await expect(page.getByTestId("presenter-control-deck")).toBeVisible();

  // Switching to S2 (0 recorded unlock moves) disables fork-2 and falls back cleanly to v1
  await page.getByTestId("replay-scenario-S2").click();
  await expect(page.getByTestId("replay-branch-fork-2")).toBeDisabled();
  await expect(page).toHaveURL(/branch=v1/);
  await expect(page.getByTestId("replay-no-unlock-notice")).toBeVisible();

  expect(pageErrors).toEqual([]);
});
