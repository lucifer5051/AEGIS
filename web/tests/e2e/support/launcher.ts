import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve, join } from "node:path";
import { fileURLToPath } from "node:url";

/**
 * Starts and stops a real SAGE instance for the lifecycle E2E.
 *
 * The suite launches the current source through the project venv launcher
 * (the packaged dist/SAGE/SAGE.exe may be older than src/), on a dedicated
 * port so it never collides with an instance the user started on 3000.
 * The launcher keeps one global lock file, so nothing else may run an
 * instance while these tests execute.
 */

export const SAGE_PORT = 3455;

const HERE = fileURLToPath(import.meta.url);
const ROOT = resolve(HERE, "../../../../../");
const PYTHON = process.env.SAGE_PYTHON || "C:/Users/digvi/.aegis/venv/Scripts/python.exe";
const LAUNCHER = join(ROOT, "src", "launcher.py");
const LOCK = join(process.env.LOCALAPPDATA || join(ROOT, "runtime"), "SAGE", "sage.lock");

export interface SageTarget {
  port: number;
  token: string;
  pid: number;
}

interface LockFile {
  pid?: number;
  port?: number;
  token?: string;
}

export function readLock(): LockFile {
  return JSON.parse(readFileSync(LOCK, "utf8")) as LockFile;
}

async function healthy(port: number, token: string): Promise<boolean> {
  try {
    const res = await fetch(`http://127.0.0.1:${port}/api/status`, {
      headers: { "X-SAGE-Token": token },
      signal: AbortSignal.timeout(2000),
    });
    return res.ok;
  } catch {
    return false;
  }
}

export async function waitForHealthy(target: SageTarget, timeoutMs = 90_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await healthy(target.port, target.token)) return;
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`SAGE on port ${target.port} never answered /api/status within ${timeoutMs}ms`);
}

export function readTarget(): SageTarget {
  const lock = readLock();
  if (!lock.port || !lock.token || !lock.pid) {
    throw new Error(`SAGE lock at ${LOCK} has no port/token/pid`);
  }
  return { port: lock.port, token: lock.token, pid: lock.pid };
}

let lastOutput = "";

/** Launch SAGE with the current source and wait until its API is healthy. */
export async function startSage(): Promise<SageTarget> {
  lastOutput = "";
  const child: ChildProcess = spawn(
    PYTHON,
    ["-m", "src.launcher", "--no-browser", "--port", String(SAGE_PORT)],
    { cwd: ROOT, stdio: ["ignore", "pipe", "pipe"] },
  );
  child.stdout?.on("data", (chunk: Buffer) => { lastOutput += chunk; });
  child.stderr?.on("data", (chunk: Buffer) => { lastOutput += chunk; });
  child.on("exit", (code) => { lastOutput += `\n[launcher exited code=${code}]`; });

  const deadline = Date.now() + 120_000;
  for (;;) {
    if (Date.now() > deadline) {
      throw new Error(`SAGE launcher did not become healthy in 120s. Output:\n${lastOutput.slice(-2000)}`);
    }
    try {
      const lock = readLock();
      if (lock.token && lock.port) {
        const target: SageTarget = { port: lock.port, token: lock.token, pid: lock.pid ?? 0 };
        if (await healthy(target.port, target.token)) return target;
      }
    } catch {
      // lock file not written yet
    }
    await new Promise((r) => setTimeout(r, 700));
  }
}

/** Stop the running instance via its own --stop path and wait for it to die. */
export async function stopSage(timeoutMs = 45_000): Promise<void> {
  const run = spawnSync(PYTHON, ["-m", "src.launcher", "--stop"], { cwd: ROOT, encoding: "utf8" });
  lastOutput += `\n[--stop] ${run.stdout || ""}${run.stderr || ""}`;
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    try {
      const { port, token } = readTarget();
      if (!(await healthy(port, token))) return;
    } catch {
      return; // lock gone: instance is down
    }
    if (Date.now() > deadline) throw new Error(`SAGE refused to stop within ${timeoutMs}ms`);
    await new Promise((r) => setTimeout(r, 500));
  }
}

/** Last 4KB of launcher output, for failure diagnostics. */
export function launcherOutput(): string {
  return lastOutput.slice(-4000);
}
