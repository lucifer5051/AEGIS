import { test, expect } from "@playwright/test";
import { openApp, apiJson, assertClean, origin, target } from "./support/sage";

interface StatusPayload {
  runtime: string;
  components: Record<string, string>;
}

test("the status rail reflects the live backend", async ({ page }) => {
  const diag = await openApp(page);
  const status = await apiJson<StatusPayload>(page, "/api/status");

  expect(status.runtime).toBe("running");
  for (const [name, state] of Object.entries(status.components)) {
    expect(state, `${name} component`).toBe("ok");
  }

  const rail = page.getByRole("status", { name: "Runtime status" });
  await expect(rail).toBeVisible();
  await expect(rail).toContainText(/running/i);
  await expect(page.getByText("The backend did not answer")).toHaveCount(0);

  await page.getByRole("button", { name: "Refresh runtime status" }).click();
  await expect(rail).toContainText(/running/i);
  assertClean(diag);
});

test("authentication is enforced on the API", async ({ page }) => {
  await openApp(page);
  const noToken = await page.request.get(`${origin}/api/status`);
  expect(noToken.status()).toBe(401);

  const wrongToken = await page.request.get(`${origin}/api/status`, {
    headers: { "X-SAGE-Token": "definitely-not-the-token" },
  });
  expect(wrongToken.status()).toBe(401);

  const good = await page.request.get(`${origin}/api/status`, {
    headers: { "X-SAGE-Token": target.token },
  });
  expect(good.status()).toBe(200);

  // The loopback root serves the shell directly and injects the token into the
  // HTML: no redirect, so the token never lands in the address bar; every /api
  // route above still refuses a request without the token.
  const bundle = await page.request.get(`${origin}/`, { maxRedirects: 0 });
  expect(bundle.status(), "the root serves the shell without a token redirect").toBe(200);
  expect(bundle.headers()["location"], "no redirect carries the token").toBeUndefined();
  expect(await bundle.text()).toContain("__SAGE_TOKEN__");
});

test("models, agents and skills views show what the API returns", async ({ page }) => {
  const diag = await openApp(page);
  const models = await apiJson<{ models: { model_id: string; status: string }[]; active_model: string }>(
    page,
    "/api/models",
  );

  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: "Models", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: /^Models$/ })).toBeVisible();
  if (models.models.length > 0) {
    const ready = models.models.find((m) => m.status === "READY") ?? models.models[0];
    await expect(page.locator("main")).toContainText(ready.model_id);
  } else {
    await expect(page.locator("main")).toContainText(/no model|none/i);
  }

  const agents = await apiJson<{ agents: { name: string }[] }>(page, "/api/agents");
  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: "Agents", exact: true }).click();
  for (const agent of agents.agents.slice(0, 3)) {
    await expect(page.locator("main")).toContainText(agent.name);
  }

  const skills = await apiJson<{ skills: unknown[] }>(page, "/api/skills");
  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: "Skills", exact: true }).click();
  const cards = page.locator("main article, main .card, main li");
  if (skills.skills.length > 0) await expect(cards.first()).toBeVisible();

  assertClean(diag);
});

test("artifacts and tasks expose real data or an explicit empty state", async ({ page }) => {
  const diag = await openApp(page);
  const artifacts = await apiJson<{ artifacts: unknown[] }>(page, "/api/artifacts");

  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: "Artifacts", exact: true }).click();
  const main = page.locator("main");
  if (artifacts.artifacts.length === 0) {
    await expect(main).toContainText(/no artifacts|nothing yet|empty/i);
  } else {
    await expect(main.locator("article, .card, li").first()).toBeVisible();
  }
  await expect(page.getByText("The backend did not answer")).toHaveCount(0);

  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: "Tasks", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: /^Tasks$/ })).toBeVisible();
  await expect(page.getByText("The backend did not answer")).toHaveCount(0);

  assertClean(diag);
});

test("the capability and approval views stay in sync with their endpoints", async ({ page }) => {
  const diag = await openApp(page);
  const approvals = await apiJson<{ approvals: unknown[] }>(page, "/api/approvals");

  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: "Proposals" }).click();
  await expect(page.getByRole("heading", { level: 1, name: /^Proposals$/ })).toBeVisible();
  if (approvals.approvals.length === 0) {
    await expect(page.locator("main")).toContainText(/nothing|no proposals|clear/i);
  }

  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: "Capabilities" }).click();
  await expect(page.getByRole("heading", { level: 1, name: /^Capabilities$/ })).toBeVisible();
  await expect(page.getByText("The backend did not answer")).toHaveCount(0);

  assertClean(diag);
});
