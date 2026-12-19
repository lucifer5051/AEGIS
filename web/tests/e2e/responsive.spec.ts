import { test, expect, type Page } from "@playwright/test";
import { openApp, goToView, expectNoHorizontalOverflow, assertClean } from "./support/sage";

const VIEWPORTS = [
  { name: "1280x720-laptop-small", width: 1280, height: 720 },
  { name: "1366x768-laptop", width: 1366, height: 768 },
  { name: "1920x1080-desktop", width: 1920, height: 1080 },
  { name: "1024x768-tablet-landscape", width: 1024, height: 768 },
  { name: "768x1024-tablet", width: 768, height: 1024 },
  { name: "390x844-mobile", width: 390, height: 844 },
] as const;

const PAGES = ["chat", "agents", "artifacts", "models", "settings"] as const;

function overlap(a: { x: number; y: number; width: number; height: number }, b: typeof a): boolean {
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

for (const vp of VIEWPORTS) {
  test(`${vp.name}: layout holds and every page is screenshotted`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    const diag = await openApp(page);

    for (const view of PAGES) {
      await goToView(page, view);
      const heading = page.getByRole("heading", { level: 1 }).first();
      await expect(heading).toBeVisible();
      await expectNoHorizontalOverflow(page);

      const box = await heading.boundingBox();
      expect(box, `${view} heading must be measurable`).not.toBeNull();
      if (box) {
        expect(box.x, `${view} heading starts off-screen`).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width, `${view} heading overflows the viewport`).toBeLessThanOrEqual(vp.width + 1);
      }

      await testInfo.attach(`${vp.name}-${view}.png`, {
        body: await page.screenshot({ fullPage: false }),
        contentType: "image/png",
      });
    }

    assertClean(diag);
  });
}

test("390x844-mobile: navigation is reachable and the composer stays usable", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const diag = await openApp(page);
  const shell = page.locator(".app");

  await page.getByRole("button", { name: /open navigation/i }).click();
  await expect(shell).toHaveAttribute("data-drawer", "open");
  const nav = page.getByRole("navigation", { name: "Main navigation" });
  const artifacts = nav.getByRole("button", { name: "Artifacts", exact: true });
  if (!(await artifacts.isVisible())) await nav.getByText(/^More\b/).click();
  await artifacts.click();
  await expect(page.getByRole("heading", { level: 1, name: /^Artifacts$/ })).toBeVisible();

  await goToView(page, "chat");
  const composer = page.getByRole("textbox", { name: "Message SAGE" });
  await expect(composer).toBeVisible();
  const box = await composer.boundingBox();
  expect(box).not.toBeNull();
  if (box) {
    expect(box.y + box.height).toBeLessThanOrEqual(844);
    expect(box.width).toBeGreaterThan(200);
  }
  await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
  await expectNoHorizontalOverflow(page);

  // The composer must not sit under the top bar.
  const top = await page.locator(".topbar").boundingBox();
  if (top && box) expect(overlap(top, box), "composer overlaps the top bar").toBe(false);

  assertClean(diag);
});

test("768x1024-tablet: the inspector panel fits without overlapping content", async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  const diag = await openApp(page);
  await expectNoHorizontalOverflow(page);

  const toggle = page.getByRole("button", { name: /inspector|details|panel/i }).first();
  if (await toggle.isVisible()) {
    await toggle.click();
    const panel = page.locator(".inspector");
    if (await panel.isVisible()) {
      await expect
        .poll(async () => {
          const box = await panel.boundingBox();
          return box ? Math.round(box.x + box.width) : -1;
        }, { message: "inspector panel settles inside the viewport" })
        .toBeLessThanOrEqual(768);
      const box = await panel.boundingBox();
      expect(box).not.toBeNull();
      if (box) expect(box.x).toBeGreaterThanOrEqual(0);
      await expectNoHorizontalOverflow(page);
    }
    await toggle.click();
  }
  assertClean(diag);
});

test("long content does not break the layout", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const diag = await openApp(page, "artifacts");
  await page.evaluate(() => {
    const main = document.querySelector("main");
    if (!main) return;
    const probe = document.createElement("probe-long");
    probe.setAttribute("data-testid", "overflow-probe");
    probe.style.cssText =
      "display:block;max-width:100%;overflow-wrap:anywhere;padding:8px;font:12px/1.5 monospace;border:1px dashed #888";
    probe.textContent = "https://example.com/" + "a".repeat(400);
    main.appendChild(probe);
  });
  await expectNoHorizontalOverflow(page);
  assertClean(diag);
});

test("reduced motion is respected", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  const diag = await openApp(page);
  const durations = await page.evaluate(() => {
    const nodes = Array.from(document.querySelectorAll(".msg, .state, .btn, .sidebar"));
    return nodes
      .map((node) => getComputedStyle(node).animationDuration)
      // The reduced-motion reset uses 0.01ms, which the browser reports as "1e-05s".
      .filter((value) => value && Number.parseFloat(value) > 0.001);
  });
  expect(durations, `animations still running under prefers-reduced-motion: ${durations.join(", ")}`).toEqual([]);
  assertClean(diag);
});
