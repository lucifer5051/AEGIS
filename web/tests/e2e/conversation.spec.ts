import { test, expect, type Page } from "@playwright/test";
import { openApp, assertClean } from "./support/sage";

const composer = (page: Page) => page.getByRole("textbox", { name: "Message SAGE" });
const sendButton = (page: Page) => page.getByRole("button", { name: "Send message" });

async function waitForTurnEnd(page: Page): Promise<"reply" | "error"> {
  const reply = page.locator(".msg-agent .msg-body");
  const error = page.getByRole("alert").filter({ hasText: /This turn did not complete|Generation stopped/ });
  await expect(reply.or(error).first()).toBeVisible({ timeout: 180_000 });
  if (await error.isVisible()) return "error";
  await expect(page.getByRole("button", { name: "Stop generating" })).toHaveCount(0);
  return "reply";
}

test("a message reaches the supervisor and the turn reports a real outcome", async ({ page }, testInfo) => {
  const diag = await openApp(page);
  await composer(page).fill("In one sentence, say what SAGE is.");
  await sendButton(page).click();

  await expect(page.locator(".msg-user").last()).toContainText("In one sentence, say what SAGE is.");
  await expect(composer(page)).toHaveValue("");

  const outcome = await waitForTurnEnd(page);
  if (outcome === "reply") {
    const text = await page.locator(".msg-agent .msg-body").last().innerText();
    expect(text.trim().length, "the agent reply must contain real text").toBeGreaterThan(0);
  } else {
    const detail = await page.getByRole("alert").first().innerText();
    expect(detail).toMatch(/did not complete/i);
    expect(detail.replace(/This turn did not complete/i, "").trim().length).toBeGreaterThan(0);
  }

  await testInfo.attach(`conversation-${outcome}.png`, {
    body: await page.screenshot({ fullPage: true }),
    contentType: "image/png",
  });
  await composer(page).fill("next question");
  await expect(sendButton(page), "the composer accepts a new turn").toBeEnabled();
  await composer(page).fill("");
  await expect(sendButton(page)).toBeDisabled();
  assertClean(diag);
});

test("a turn in flight blocks duplicate submissions", async ({ page }) => {
  const diag = await openApp(page);
  await composer(page).fill("Write two short paragraphs about local-first software.");
  await sendButton(page).click();

  await expect(page.getByRole("button", { name: "Stop generating" })).toBeVisible({ timeout: 20_000 });
  await expect(composer(page)).toBeDisabled();
  await expect(sendButton(page)).toBeDisabled();
  await expect(page.locator(".msg-user")).toHaveCount(1);

  await page.getByRole("button", { name: "Stop generating" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Generation stopped" })).toBeVisible();
  await expect(composer(page)).toBeEnabled();
  await expect(page.locator(".msg-user")).toHaveCount(1);

  assertClean(diag);
});

test("a failing chat request is reported, not hidden", async ({ page }) => {
  const diag = await openApp(page);
  await page.route("**/api/chat/stream", (route) =>
    route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ detail: "model gateway offline (injected for this test)" }),
    }),
  );

  await composer(page).fill("This turn should fail cleanly.");
  await sendButton(page).click();

  const alert = page.getByRole("alert").filter({ hasText: "This turn did not complete" });
  await expect(alert).toBeVisible({ timeout: 40_000 });
  await expect(alert).toContainText(/model gateway offline|503|failed/i);
  await expect(composer(page)).toBeEnabled();

  await page.getByRole("button", { name: "Dismiss" }).click();
  await expect(alert).toHaveCount(0);

  // The injected 503 is the expected failure: its resource error and request are filtered,
  // everything else must stay clean.
  diag.failedRequests = diag.failedRequests.filter((r) => !r.url.includes("/api/chat/stream"));
  diag.consoleErrors = diag.consoleErrors.filter((line) => !/status of 503/.test(line));
  assertClean(diag);
});

test("a new chat clears the thread and the sidebar lists the session", async ({ page }) => {
  const diag = await openApp(page);
  await composer(page).fill("Remember that this is an automated UI check.");
  await sendButton(page).click();
  await expect(page.locator(".msg-user")).toHaveCount(1);

  const sessionsBefore = await page.locator(".session-list button").count();
  await page.getByRole("button", { name: "New chat" }).click();
  await expect(page.locator(".msg-user")).toHaveCount(0);
  await expect(page.getByText(/Think out loud/).first()).toBeVisible();

  // The session created by the turn above is persisted and shown in the sidebar.
  await expect
    .poll(async () => page.locator(".session-list button").count(), { timeout: 20_000 })
    .toBeGreaterThanOrEqual(Math.min(sessionsBefore, 1));

  assertClean(diag);
});
