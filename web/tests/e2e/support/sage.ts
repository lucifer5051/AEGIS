import { expect, type Page, type Request } from "@playwright/test";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

export interface SageTarget {
  port: number;
  token: string;
}

export function readTarget(): SageTarget {
  const override = process.env.SAGE_LOCK;
  const localAppData = process.env.LOCALAPPDATA || join(homedir(), "AppData", "Local");
  const lockPath = override || join(localAppData, "SAGE", "sage.lock");
  const raw = JSON.parse(readFileSync(lockPath, "utf-8")) as Partial<SageTarget>;
  if (!raw.port || !raw.token) throw new Error(`SAGE lock file at ${lockPath} has no port/token`);
  return { port: raw.port, token: raw.token };
}

let cachedTarget: SageTarget | null = null;

/** Target, read on first use so the lifecycle spec can launch SAGE first. */
export function getTarget(): SageTarget {
  cachedTarget ??= readTarget();
  return cachedTarget;
}

/** Drop the cached target after a restart, so the next use re-reads the lock. */
export function forgetTarget(): void {
  cachedTarget = null;
}

export const target: SageTarget = new Proxy({} as SageTarget, {
  get: (_t, prop: string) => getTarget()[prop as "port" | "token"],
});

const lazyOrigin = (): string => `http://127.0.0.1:${getTarget().port}`;

export const origin: string = new Proxy({} as Record<string | symbol, unknown>, {
  get: (_t, prop) => {
    if (prop === Symbol.toPrimitive || prop === "toString" || prop === "valueOf") return () => lazyOrigin();
    const real = lazyOrigin() as unknown as Record<string | symbol, unknown>;
    const value = real[prop];
    return typeof value === "function" ? (value as (...a: unknown[]) => unknown).bind(real) : value;
  },
  has: (_t, prop) => prop in lazyOrigin(),
}) as unknown as string;

export interface Diagnostics {
  consoleErrors: string[];
  pageErrors: string[];
  failedRequests: { url: string; status: number }[];
  requestErrors: string[];
}

const IGNORED_CONSOLE = [
  /data-myki|jcpwm|data-gr-|data-lastpass|data-1p-/i, // password-manager extensions
  /Failed to load resource: the server responded with a status of 404 \(Not Found\)$/i,
];

/**
 * Opens the workstation with the session token, then removes the token from
 * the address bar so screenshots and messages never carry the secret.
 */
export async function openApp(page: Page, view = "chat"): Promise<Diagnostics> {
  const diag: Diagnostics = {
    consoleErrors: [],
    pageErrors: [],
    failedRequests: [],
    requestErrors: [],
  };

  page.on("console", (msg) => {
    if (msg.type() !== "error") return;
    const text = msg.text();
    if (IGNORED_CONSOLE.some((re) => re.test(text))) return;
    diag.consoleErrors.push(text);
  });
  page.on("pageerror", (err) => diag.pageErrors.push(err.message));
  page.on("requestfailed", (req) => {
    const failure = req.failure()?.errorText || "unknown";
    if (/ERR_ABORTED/.test(failure)) return;
    diag.requestErrors.push(`${req.method()} ${req.url()} — ${failure}`);
  });
  page.on("response", (res) => {
    if (res.status() >= 400) {
      const url = res.url();
      if (/\/favicon\.ico$/.test(url)) return;
      diag.failedRequests.push({ url, status: res.status() });
    }
  });

  await page.goto(`${origin}/?token=${target.token}#/${view}`, { waitUntil: "domcontentloaded" });
  await page.evaluate(() => {
    const clean = `${window.location.pathname}${window.location.hash}`;
    window.history.replaceState(null, "", clean);
  });
  await page.getByRole("navigation", { name: "Main navigation" }).waitFor();
  return diag;
}

/** Navigate inside the SPA (server only serves the bundle with the token). */
export async function goToView(page: Page, view: string): Promise<void> {
  await page.evaluate((v) => {
    window.location.hash = `#/${v}`;
  }, view);
  if (view === "settings") {
    // Settings is a modal: deep-linking "#/settings" opens it and lands back on chat.
    await expect(page.getByRole("dialog").first()).toBeVisible();
    return;
  }
  await expect(page).toHaveURL(new RegExp(`#/${view}$`));
}

export async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(
    metrics.scrollWidth,
    `page scrolls sideways (${metrics.scrollWidth}px content in ${metrics.clientWidth}px viewport)`,
  ).toBeLessThanOrEqual(metrics.clientWidth + 1);
}

export async function apiJson<T>(page: Page, path: string): Promise<T> {
  const res = await page.request.get(`${origin}${path}`, {
    headers: { "X-SAGE-Token": target.token },
  });
  expect(res.status(), `${path} should answer 200`).toBe(200);
  return (await res.json()) as T;
}

export function assertClean(diag: Diagnostics): void {
  expect(diag.pageErrors, "uncaught page errors").toEqual([]);
  // /api/unattended answers 503 when 24h automation is unavailable; the UI
  // probes it on mount and catches that by design (Sidebar.tsx).
  const optional = (r: { url: string; status?: number }) => r.status === 503 && /\/api\/unattended$/.test(r.url);
  const apiFailures = diag.failedRequests.filter((r) => r.url.includes("/api/") && !optional(r));
  expect(apiFailures, "API responses with an error status").toEqual([]);
  expect(diag.requestErrors, "failed network requests").toEqual([]);
  const toleratedConsole = diag.failedRequests.some(optional)
    ? diag.consoleErrors.filter((line) => !(line.includes("Failed to load resource") && line.includes("503")))
    : diag.consoleErrors;
  expect(toleratedConsole, "console errors").toEqual([]);
}

export type { Request };
