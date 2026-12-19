import { test, expect, type Page } from "@playwright/test";
import { openApp, forgetTarget, apiJson, assertClean } from "./support/sage";
import { startSage, stopSage, readTarget, launcherOutput } from "./support/launcher";

/**
 * Phase 4 lifecycle E2E: the suite owns the SAGE process.
 *
 * Order matters (serial): launch -> conversation -> file task -> approval ->
 * restart persistence. This spec needs no SAGE already running; it uses the
 * global lock file for the lifetime of the file and stops its instance at the
 * end. It runs against the current source (venv launcher), not the stale
 * packaged exe.
 */

test.describe.configure({ mode: "serial" });

const CONVERSATION_PROMPT = "In one sentence, say what SAGE is.";
const FILE_PROMPT = "make a pdf about the history of the abacus and give it here";
const APPROVAL_PROMPT = "Open Calculator and add 12 and 30";

const composer = (page: Page) => page.getByRole("textbox", { name: "Message SAGE" });
const sendButton = (page: Page) => page.getByRole("button", { name: "Send message" });

async function waitForTurnEnd(page: Page, timeoutMs = 240_000): Promise<"reply" | "error"> {
  const reply = page.locator(".msg-agent .msg-body");
  const error = page.getByRole("alert").filter({ hasText: /This turn did not complete|Generation stopped/ });
  await expect(reply.or(error).last()).toBeVisible({ timeout: timeoutMs });
  await expect(page.getByRole("button", { name: "Stop generating" })).toHaveCount(0, { timeout: timeoutMs });
  if (await error.isVisible().catch(() => false)) return "error";
  return "reply";
}

let sessionId: string | null = null;

test.beforeAll(async () => {
  await startSage();
});

test.afterAll(async () => {
  if (!process.env.SAGE_E2E_KEEP) await stopSage();
});

test("launch: the app starts, answers, and strips the token from the address bar", async ({ page }) => {
  const target = readTarget();
  const diag = await openApp(page);
  expect(page.url()).not.toContain(target.token);
  expect(page.url()).not.toContain("token=");
  await expect(composer(page)).toBeEnabled();
  const sessions = await apiJson<{ sessions: { session_id?: string; id?: string }[] }>(page, "/api/sessions");
  expect(Array.isArray(sessions.sessions)).toBe(true);
  assertClean(diag);
});

test("conversation: a real message gets a real model reply", async ({ page }) => {
  test.setTimeout(300_000);
  const diag = await openApp(page);
  await composer(page).fill(CONVERSATION_PROMPT);
  await sendButton(page).click();
  await expect(page.locator(".msg-user").last()).toContainText(CONVERSATION_PROMPT);

  const outcome = await waitForTurnEnd(page);
  expect(outcome, `launcher output:\n${launcherOutput()}`).toBe("reply");
  const text = (await page.locator(".msg-agent .msg-body").last().innerText()).trim();
  expect(text.length, "agent reply must contain real text").toBeGreaterThan(0);

  const sessions = await apiJson<{ sessions: { session_id?: string; id?: string }[] }>(page, "/api/sessions");
  const first = sessions.sessions[0];
  sessionId = first?.session_id ?? first?.id ?? null;
  expect(sessionId, "the turn must be recorded in a session").toBeTruthy();
  assertClean(diag);
});

test("file task: asking for a PDF delivers a downloadable file card", async ({ page }) => {
  test.setTimeout(300_000);
  const diag = await openApp(page);
  const before = await apiJson<{ artifacts?: { name: string }[] }>(page, "/api/artifacts");
  const beforeNames = new Set((before.artifacts ?? []).map((a) => a.name));

  // The 4B planner sometimes answers a PDF request with prose instead of
  // calling the shortlisted tool (Round-5 finding g): retry once in a fresh
  // chat before failing.
  const approval = page.locator(".approval").first();
  for (let attempt = 1; ; attempt += 1) {
    await composer(page).fill(FILE_PROMPT);
    await sendButton(page).click();
    try {
      // make_pdf is approval-gated (filesystem.write): the run pauses for a card.
      await approval.waitFor({ state: "visible", timeout: 150_000 });
      break;
    } catch (e) {
      if (attempt >= 2) {
        throw new Error(`no approval card appeared for "${FILE_PROMPT}" after 2 attempts. Trace:\n${launcherOutput()}`);
      }
      await page.getByRole("button", { name: /new chat/i }).first().click().catch(() => {});
    }
  }
  await approval.getByRole("button", { name: /^Approve( and run)?$/ }).first().click();
  await expect(page.locator(".approval")).toHaveCount(0, { timeout: 120_000 });

  const outcome = await waitForTurnEnd(page);
  expect(outcome, `launcher output:\n${launcherOutput()}`).toBe("reply");

  const card = page.locator(".msg-agent .file-card").last();
  await expect(card, "the reply must carry a generated-file card").toBeVisible({ timeout: 60_000 });
  await expect(card).toHaveAttribute("data-tone", "ok");
  await expect(card.getByRole("link", { name: "Download" })).toBeVisible();
  const cardText = await card.innerText();
  expect(cardText.toLowerCase()).toContain(".pdf");

  const after = await apiJson<{ artifacts?: { name: string }[] }>(page, "/api/artifacts");
  const fresh = (after.artifacts ?? []).filter((a) => !beforeNames.has(a.name)).map((a) => a.name.toLowerCase());
  expect(fresh.some((n) => n.endsWith(".pdf")), `no new pdf artifact; got ${JSON.stringify(fresh)}`).toBe(true);
  assertClean(diag);
});

test("approval: a gated action shows one card, approving clears it, nothing stays pending", async ({ page }) => {
  test.setTimeout(300_000);
  const diag = await openApp(page);
  await composer(page).fill(APPROVAL_PROMPT);
  await sendButton(page).click();

  // The approval card can be the chat ApprovalCard or the desktop-control panel.
  const card = page.locator(".approval").first();
  await expect(card, `no approval card appeared for "${APPROVAL_PROMPT}". Trace:\n${launcherOutput()}`)
    .toBeVisible({ timeout: 240_000 });

  const approve = card.getByRole("button", { name: /^Approve( and run)?$/ }).first();
  await expect(approve).toBeVisible();
  await approve.click();

  // Round-5 evidence (f): the card must clear after approval, not linger.
  await expect(page.locator(".approval"), "approval card must disappear after approving")
    .toHaveCount(0, { timeout: 120_000 });

  await expect
    .poll(
      async () => (await apiJson<{ approvals: unknown[] }>(page, "/api/approvals")).approvals.length,
      { timeout: 60_000, message: "pending approvals must be empty after approving" },
    )
    .toBe(0);

  // Starting a new chat must not resurrect the approved card.
  await page.getByRole("button", { name: /new chat/i }).first().click().catch(() => {});
  await expect(page.locator(".approval")).toHaveCount(0);
  assertClean(diag);
});

test("restart persistence: after a full stop and relaunch the conversation is still there", async ({ page }) => {
  test.setTimeout(300_000);
  const old = readTarget();
  await stopSage();
  forgetTarget();
  await startSage();
  const fresh = readTarget();
  expect(fresh.pid, "relaunch must be a new process").not.toBe(old.pid);
  expect(fresh.token, "relaunch mints a fresh session token").not.toBe(old.token);

  const diag = await openApp(page);
  const sessions = await apiJson<{ sessions: { session_id?: string; id?: string }[] }>(page, "/api/sessions");
  const found = sessions.sessions.find((s) => (s.session_id ?? s.id) === sessionId);
  expect(found, `session ${sessionId} must survive restart`).toBeTruthy();

  const detail = await apiJson<{ messages: { content?: string; role?: string }[] }>(page, `/api/sessions/${sessionId}`);
  const contents = detail.messages.map((m) => m.content ?? "").join("\n");
  expect(contents).toContain(CONVERSATION_PROMPT);
  expect(contents).toContain(FILE_PROMPT);

  // And the UI shows it once the session is selected.
  await page.locator(".session-item").filter({ hasText: /./ }).first().click();
  await expect(page.locator(".msg-user").first()).toBeVisible({ timeout: 30_000 });
  assertClean(diag);
});
