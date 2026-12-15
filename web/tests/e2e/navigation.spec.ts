import { test, expect } from "@playwright/test";
import { openApp, goToView, expectNoHorizontalOverflow, assertClean } from "./support/sage";

const PAGES: { id: string; nav: string; heading: RegExp }[] = [
  { id: "chat", nav: "Conversation", heading: /Think out loud with an agent that can act/i },
  { id: "agents", nav: "Agents", heading: /^Agents$/ },
  { id: "skills", nav: "Skills", heading: /^Skills$/ },
  { id: "models", nav: "Models", heading: /^Models$/ },
  { id: "workflows", nav: "Workflows", heading: /^Workflows$/ },
  { id: "tasks", nav: "Tasks", heading: /^Tasks$/ },
  { id: "artifacts", nav: "Artifacts", heading: /^Artifacts$/ },
  { id: "schedules", nav: "Schedules", heading: /^Schedules$/ },
  { id: "memory", nav: "Memory", heading: /^Memory$/ },
  { id: "capabilities", nav: "Capabilities", heading: /^Capabilities$/ },
  { id: "proposals", nav: "Proposals", heading: /^Proposals$/ },
  { id: "setup", nav: "Setup", heading: /^Setup$/ },
  { id: "settings", nav: "Settings", heading: /^Settings$/ },
];

test("every view renders from live API data with a clean console", async ({ page }, testInfo) => {
  const diag = await openApp(page);
  const nav = page.getByRole("navigation", { name: "Main navigation" });

  for (const entry of PAGES) {
    await nav.getByRole("button", { name: entry.nav, exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`#/${entry.id}$`), {
      message: `${entry.nav} should update the URL`,
    });
    await expect(page.getByRole("heading", { level: 1, name: entry.heading })).toBeVisible();
    await expect(page.getByText("The backend did not answer")).toHaveCount(0);
    await expectNoHorizontalOverflow(page);
    await testInfo.attach(`${entry.id}.png`, {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
  }

  assertClean(diag);
});

test("deep links load the requested view", async ({ page }) => {
  const diag = await openApp(page, "artifacts");
  await expect(page.getByRole("heading", { level: 1, name: /^Artifacts$/ })).toBeVisible();
  await goToView(page, "memory");
  await expect(page.getByRole("heading", { level: 1, name: /^Memory$/ })).toBeVisible();
  assertClean(diag);
});

test("sidebar collapses and the mobile drawer exposes navigation", async ({ page }) => {
  const diag = await openApp(page);
  const shell = page.locator(".app");

  await page.getByRole("button", { name: /collapse|hide.*navigation/i }).click();
  await expect(shell).toHaveAttribute("data-collapsed", "true");
  await page.getByRole("button", { name: /expand|show.*navigation/i }).click();
  await expect(shell).toHaveAttribute("data-collapsed", "false");

  await page.setViewportSize({ width: 390, height: 844 });
  const menu = page.getByRole("button", { name: /open navigation|menu/i });
  if (await menu.isVisible()) {
    await menu.click();
    await expect(shell).toHaveAttribute("data-drawer", "open");
    await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: "Models", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: /^Models$/ })).toBeVisible();
  }
  await expectNoHorizontalOverflow(page);
  assertClean(diag);
});
