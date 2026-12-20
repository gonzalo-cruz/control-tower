import { expect, test, type Page } from "@playwright/test";

import {
  ablationFixture,
  chaosFixture,
  deltaDiffFixture,
  feedsFixture,
  healthFixture,
  lakehouseHealthFixture,
  medallionFixture,
  networkTelemetryFixture,
  quarantineRecordsFixture,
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
    const fixture = API_RESPONSES[requestUrl.pathname];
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
    page.getByRole("heading", { name: "Lakehouse & AgentOps Forensics" }),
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
    page.getByRole("heading", { name: "Lakehouse & AgentOps Forensics" }),
  ).toBeVisible();

  await page.getByRole("tab", { name: "Operations Theatre" }).click();
  await expect(page).toHaveURL(/view=theatre/);
  await expect(
    page.getByRole("region", { name: "Iberian 2.5D Operations Theatre" }),
  ).toBeVisible();

  expect(pageErrors).toEqual([]);
});
