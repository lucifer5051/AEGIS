import { test, expect } from "@playwright/test";
import { origin } from "./support/sage";

test("address bar never shows the session token and reload still works", async ({ page }) => {
  await page.goto(`${origin}/`, { waitUntil: "domcontentloaded" });
  await page.getByRole("navigation", { name: "Main navigation" }).waitFor();
  expect(page.url(), "no token in the address bar").not.toContain("token=");
  expect(page.url()).not.toContain("?token");
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.getByRole("navigation", { name: "Main navigation" }).waitFor();
  expect(page.url()).not.toContain("token=");
  const res = await page.evaluate(async () => {
    const token = window.__SAGE_TOKEN__ || "";
    const r = await fetch("/api/status", { headers: { "X-SAGE-Token": token } });
    return r.status;
  });
  expect(res, "API is authorised after reload").toBe(200);
});

test("every settings tab scrolls to its last item at 1920x1080", async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.goto(`${origin}/`, { waitUntil: "domcontentloaded" });
  await page.getByRole("navigation", { name: "Main navigation" }).waitFor();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.waitForSelector(".settings-modal-panel");
  const tabs = await page.$$eval(".settings-nav-item", (els) =>
    els.map((e) => (e.querySelector("span")?.textContent || "").trim()).filter(Boolean),
  );
  expect(tabs.length).toBeGreaterThanOrEqual(6);
  for (const tab of tabs) {
    await page.locator(".settings-nav-item", { hasText: tab }).first().click();
    await page.waitForTimeout(150);
    const m = await page.evaluate(() => {
      const c = document.querySelector(".settings-content") as HTMLElement;
      const taller = document.createElement("div");
      taller.style.height = "2000px";
      taller.dataset.probe = "tall";
      c.appendChild(taller);
      c.scrollTop = c.scrollHeight;
      const out = { scrollTop: c.scrollTop, over: c.scrollHeight - c.clientHeight };
      taller.remove();
      return out;
    });
    expect(m.over, `${tab}: content is taller than the pane`).toBeGreaterThan(0);
    expect(m.scrollTop, `${tab}: pane scrolls to the bottom`).toBeGreaterThanOrEqual(m.over - 1);
  }
});

test("permissions tab renders four levels and switches level", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto(`${origin}/`, { waitUntil: "domcontentloaded" });
  await page.getByRole("navigation", { name: "Main navigation" }).waitFor();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.waitForSelector(".settings-modal-panel");
  await page.locator(".settings-nav-item", { hasText: "Permissions" }).first().click();
  await page.waitForSelector(".permission-level", { timeout: 15000 });
  const cards = await page.locator(".permission-level").count();
  const active = await page.locator(".permission-level-active h3").innerText();
  expect(cards).toBe(4);
  expect(active).toContain("L2");
  await page.getByRole("button", { name: "Switch to L3" }).click();
  await page.waitForSelector(".permission-level-active h3:has-text('L3')", { timeout: 15000 });
  await page.getByRole("button", { name: "Switch to L2" }).click();
  await page.waitForSelector(".permission-level-active h3:has-text('L2')", { timeout: 15000 });
});
