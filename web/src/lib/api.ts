/**
 * Typed client for the local SAGE API.
 *
 * The session token arrives injected by the backend (`window.__SAGE_TOKEN__`)
 * or as `?token=`; it is kept in sessionStorage so a reload keeps working.
 * Every request carries it as a header — never in the URL — so a third-party
 * page cannot read it.
 */

declare global {
  interface Window {
    __SAGE_TOKEN__?: string;
  }
}

const TOKEN_KEY = "sage.token";

function resolveToken(): string {
  let fromUrl = "";
  if (typeof window !== "undefined") {
    const url = new URL(window.location.href);
    fromUrl = url.searchParams.get("token") || "";
    if (fromUrl) {
      // Always scrub the token from the address bar, even when the backend
      // already injected it, so reloads keep working from sessionStorage.
      url.searchParams.delete("token");
      window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
    }
  }
  const injected = typeof window !== "undefined" ? window.__SAGE_TOKEN__ : undefined;
  if (injected) {
    try {
      sessionStorage.setItem(TOKEN_KEY, injected);
    } catch {
      /* private mode: header still works for this page load */
    }
    return injected;
  }
  if (fromUrl) {
    try {
      sessionStorage.setItem(TOKEN_KEY, fromUrl);
    } catch {
      /* ignore */
    }
    return fromUrl;
  }
  try {
    const stored = sessionStorage.getItem(TOKEN_KEY);
    if (stored) return stored;
  } catch {
    /* ignore */
  }
  return "";
}

export const TOKEN = resolveToken();

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = "ApiError";
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-SAGE-Token": TOKEN,
      ...(init.headers || {}),
    },
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body && typeof body.detail === "string") detail = body.detail;
      else if (body && body.detail) detail = JSON.stringify(body.detail);
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(response.status, detail);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/* ------------------------------------------------------------------ types -- */

export interface SessionSummary {
  session_id: string;
  agent_id: string;
  title: string;
  created_at: string;
  last_activity: string;
  status: string;
  message_count: number;
  preview: string;
  active_task_id?: string | null;
}

export interface ChatMessage {
  message_id?: string;
  session_id?: string;
  agent_id?: string;
  role: string;
  content: string;
  timestamp?: string;
  task_id?: string | null;
  model_name?: string | null;
  tool_calls?: unknown[];
  action?: string | null;
}

export interface StatusDetail {
  runtime: string;
  backend: string;
  ollama: string;
  active_model: string;
  models_ready: number;
  agents: AgentProfile[];
  agent_count: number;
  external_integrations: unknown[];
  pending_approvals: number;
  checked_at: string;
}

export interface AgentProfile {
  agent_id: string;
  name?: string;
  description?: string;
  persona?: string;
  model_alias?: string;
  status?: string;
  skills?: string[];
  tool_permissions?: string[];
  execution_mode?: string;
}

export interface ModelDescriptor {
  model_id: string;
  display_name?: string;
  provider_id: string;
  provider_type: string;
  status: string;
  context_window?: number | null;
  parameters?: Record<string, unknown>;
}

export interface ModelsResponse {
  models: ModelDescriptor[];
  counts: { total: number; local_ready: number; cloud_ready: number };
  active_model: string;
  ollama_reachable: boolean;
  checked_at: string;
}

export interface PermissionLevelInfo {
  level: number;
  name: string;
  summary: string;
  autonomous_risks: string;
}

export interface PermissionsPayload {
  levels: PermissionLevelInfo[];
  current: {
    level: number;
    name: string;
    tier: string;
    applied_tier: string | null;
  };
}

export interface Approval {
  request_id: string;
  task_id?: string | null;
  session_id?: string | null;
  step_id?: string | null;
  action_name?: string;
  target_resource?: string;
  parameters_summary?: string;
  expires_at?: string;
  /** Structured detail built from the validated tool call. */
  tool_name?: string | null;
  action?: string;
  target?: string | null;
  risk_level?: string;
  reversible?: boolean;
  undo?: string;
  binding?: string | null;
  details_available?: boolean;
  parameters?: Record<string, unknown>;
  status?: string;
}

export interface TaskRecord {
  task_id: string;
  goal?: string;
  state?: string;
  created_at?: string;
  updated_at?: string;
  error_summary?: string | null;
  step_count?: number;
}

export interface ActivityEvent {
  event_type: string;
  message?: string;
  session_id?: string | null;
  component?: string;
  status?: string;
  task_id?: string | null;
  step_id?: string | null;
  timestamp?: string;
  payload?: Record<string, unknown>;
  metadata?: Record<string, unknown>;
}

export interface SkillRecord {
  skill_id?: string;
  name: string;
  description?: string;
  category?: string;
  installed?: boolean;
  enabled?: boolean;
  assigned_model?: string | null;
  status?: string;
  executor?: string | boolean;
}

export interface Artifact {
  name: string;
  relative_path: string;
  type: string;
  size_bytes: number;
  modified_at: string;
}

export interface MemoryRecord {
  record_id?: string;
  content?: string;
  namespace?: string;
  created_at?: string;
  score?: number;
  [key: string]: unknown;
}

/* -------------------------------------------------------------------- API -- */

export interface BrowserOSStatus {
  state: "connected" | "disconnected";
  url: string;
  tools: string[];
  allowed_tools: string[];
  detail: string;
}

export interface GoogleWorkspaceStatus {
  state: "not_set_up" | "sign_in_needed" | "waiting_for_sign_in" | "connected" | "expired" | "error";
  label: string;
  detail?: string;
  read_only: boolean;
  services: string[];
  email?: string;
  last_checked?: string;
  auth_url?: string;
  tool_count: number;
}

export interface UnattendedStatus {
  running: boolean;
  kill_switch: boolean;
  tick_seconds: number;
  checkpoint: string | null;
  completed_items: number;
  pending_approvals: number;
  last_event: Record<string, unknown> | null;
}

export interface WhatsAppStatus {
  state: "not_connected" | "waiting_for_qr" | "connecting" | "connected" | "error" | "simulation";
  detail: string;
  paired: boolean;
  process_running: boolean;
  qr: string;
  qr_png?: string;
  simulation: boolean;
  owner_jid?: string;
  owner_set?: boolean;
  owner_saved?: boolean;
  auth_dir: string;
  log_tail: string[];
  contacts: { jid: string; label: string; style_mode: string; updated_at: string }[];
  max_contacts: number;
  bridge_ready: boolean;
  node_available: boolean;
}

export const api = {
  statusDetail: () => request<StatusDetail>("/api/status/detail"),
  requests: (sessionId: string, activeOnly = false) =>
    request<{ tasks: TaskInfo[] }>(
      `/api/requests?session_id=${encodeURIComponent(sessionId)}&active_only=${activeOnly ? "true" : "false"}`,
    ),
  cancelRequest: (taskId: string) =>
    request<TaskInfo>(`/api/requests/${encodeURIComponent(taskId)}/cancel`, { method: "POST" }),
  sessions: (agentId = "friday") =>
    request<{ sessions: SessionSummary[] }>(`/api/sessions?agent_id=${encodeURIComponent(agentId)}`),
  createSession: (agentId = "friday", title?: string) =>
    request<{ session: SessionSummary }>("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ agent_id: agentId, title }),
    }),
  session: (id: string) =>
    request<{ session: SessionSummary; messages: ChatMessage[] }>(`/api/sessions/${encodeURIComponent(id)}`),
  renameSession: (id: string, title: string) =>
    request<{ session: SessionSummary }>(`/api/sessions/${encodeURIComponent(id)}/rename`, {
      method: "POST",
      body: JSON.stringify({ title }),
    }),
  models: () => request<ModelsResponse>("/api/models"),
  modelRouting: () => request<{ mappings: Record<string, string>; persisted: boolean }>("/api/models/routing"),
  saveModelRouting: (mappings: Record<string, string>) =>
    request<{ mappings: Record<string, string>; saved: boolean }>("/api/models/routing", {
      method: "PUT",
      body: JSON.stringify({ mappings }),
    }),
  agents: () => request<{ agents: AgentProfile[] }>("/api/agents"),
  skills: () =>
    request<{
      skills: SkillRecord[];
      agent_skills?: { name: string; description: string }[];
    }>("/api/skills"),
  agentSkill: (name: string) =>
    request<{ name: string; description: string; body: string }>(
      `/api/skills/agent/${encodeURIComponent(name)}`,
    ),
  workflows: () => request<{ workflows: Record<string, unknown>[] }>("/api/workflows"),
  tasks: () => request<{ tasks: TaskRecord[] }>("/api/tasks/recent"),
  activeTasks: () => request<{ tasks: ActiveTask[] }>("/api/tasks/active"),
  task: (id: string) => request<Record<string, unknown>>(`/api/task/${encodeURIComponent(id)}`),
  artifacts: () => request<{ root: string; artifacts: Artifact[] }>("/api/artifacts"),
  revealArtifact: (name: string) =>
    request<{ status: string }>("/api/artifacts/reveal", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  schedules: () => request<{ schedules: Record<string, unknown>[]; scheduler_running: boolean | null }>("/api/schedules"),
  unattendedStatus: () => request<UnattendedStatus>("/api/unattended"),
  unattendedStart: () => request<UnattendedStatus & { started?: boolean }>("/api/unattended/start", { method: "POST" }),
  unattendedStop: () => request<UnattendedStatus>("/api/unattended/stop", { method: "POST" }),
  memory: (q = "", limit = 25) =>
    request<{ records: MemoryRecord[] }>(`/api/memory?q=${encodeURIComponent(q)}&limit=${limit}`),
  writeMemory: (content: string) =>
    request<{ record: MemoryRecord }>("/api/memory", {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  capabilities: () => request<{ tools: unknown[]; tool_count: number; mcp: unknown[] }>("/api/capabilities"),
  whatsappStatus: () => request<WhatsAppStatus>("/api/connections/whatsapp"),
  whatsappConnect: () =>
    request<WhatsAppStatus>("/api/connections/whatsapp/connect", { method: "POST" }),
  whatsappDisconnect: () =>
    request<WhatsAppStatus>("/api/connections/whatsapp/disconnect", { method: "POST" }),
  whatsappLogout: () =>
    request<WhatsAppStatus>("/api/connections/whatsapp/logout", { method: "POST" }),
  whatsappSimulation: (enabled: boolean) =>
    request<WhatsAppStatus>("/api/connections/whatsapp/simulation", {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),
  whatsappSetOwner: (number: string) =>
    request<WhatsAppStatus>("/api/connections/whatsapp/owner", {
      method: "POST",
      body: JSON.stringify({ number }),
    }),
  browserosStatus: () => request<BrowserOSStatus>("/api/connections/browseros"),
  googleWorkspaceStatus: () => request<GoogleWorkspaceStatus>("/api/connections/google_workspace"),
  googleWorkspaceConnect: () =>
    request<GoogleWorkspaceStatus>("/api/connections/google_workspace/connect", { method: "POST" }),
  googleWorkspaceDisconnect: () =>
    request<GoogleWorkspaceStatus>("/api/connections/google_workspace/disconnect", { method: "POST" }),
  googleWorkspaceTest: () =>
    request<GoogleWorkspaceStatus>("/api/connections/google_workspace/test", { method: "POST" }),
  setup: () => request<{ checks: { id: string; label: string; status: string; detail: string }[]; models_ready: number }>(
    "/api/setup",
  ),
  settings: () => request<{ config: Record<string, unknown>; modes: unknown[] }>("/api/settings"),
  approvals: () => request<{ approvals: Approval[] }>("/api/approvals"),
  permissions: () =>
    request<PermissionsPayload>("/api/permissions"),
  setPermissionLevel: (level: number, confirm_name?: string) =>
    request<{ status: string; level: number; name: string }>("/api/permissions", {
      method: "PUT",
      body: JSON.stringify({ level, confirm_name }),
    }),
  approve: (id: string) =>
    request<Record<string, unknown>>(`/api/approval/${encodeURIComponent(id)}/approve`, { method: "POST", body: "{}" }),
  reject: (id: string, reason = "") =>
    request<Record<string, unknown>>(`/api/approval/${encodeURIComponent(id)}/reject`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  decideApprovals: (ids: string[], decision: "approve" | "reject") =>
    Promise.all(
      ids.map((id) =>
        decision === "approve"
          ? request<Record<string, unknown>>(`/api/approval/${encodeURIComponent(id)}/approve`, {
              method: "POST",
              body: "{}",
            })
          : request<Record<string, unknown>>(`/api/approval/${encodeURIComponent(id)}/reject`, {
              method: "POST",
              body: JSON.stringify({ reason: "" }),
            }),
      ),
    ),
  cancelTask: (id: string) => request<Record<string, unknown>>(`/api/task/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  cancelChat: (sessionId: string) =>
    request<{ status: string }>(`/api/chat/${encodeURIComponent(sessionId)}/cancel`, { method: "POST" }),
  desktopControlStatus: () => request<DesktopControlStatus>("/api/desktop-control/status"),
  desktopControlRun: (goal: string) =>
    request<{ run_id: string; status: string }>("/api/desktop-control/run", {
      method: "POST",
      body: JSON.stringify({ goal }),
    }),
  desktopControlStop: () =>
    request<{ stopped: boolean }>("/api/desktop-control/stop", { method: "POST" }),
  desktopControlRunStatus: (runId: string) =>
    request<DesktopControlRun>(`/api/desktop-control/run/${encodeURIComponent(runId)}`),
  desktopControlApproval: (approvalId: string, decision: "approve" | "reject") =>
    request<{ decision: string; resumed: boolean }>("/api/desktop-control/approval", {
      method: "POST",
      body: JSON.stringify({ approval_id: approvalId, decision }),
    }),
};

export interface DesktopControlStep {
  step: number;
  proposed: string;
  parsed_action: string;
  status: string;
  detail: string;
  latency_s?: number;
  verified?: boolean;
  changed?: boolean;
}

export interface DesktopControlRun {
  run_id: string;
  goal: string;
  status: string;
  message: string;
  steps: DesktopControlStep[];
}

export interface DesktopControlStatus {
  busy: boolean;
  pending_approval: {
    run_id: string;
    approval_id: string;
    action: string;
    window: string;
    control: string;
    risk: string;
    detail: string;
  } | null;
  last: DesktopControlRun | null;
}

/* --------------------------------------------------------------- streaming -- */

export interface BriefPart {
  text: string;
  category: string;
  goal: string;
  risk: string;
  available?: boolean | null;
  confidence?: number;
  missing?: string[];
}

export interface Brief {
  source?: string;
  confidence?: number;
  question?: string | null;
  assumptions?: string[];
  parts: BriefPart[];
}

export interface TaskInfo {
  id: string;
  source?: string;
  session_id?: string | null;
  lane?: string;
  state: string;
  step?: string | null;
  queue_position?: number | null;
  elapsed_seconds?: number | null;
  error_summary?: string | null;
}

export interface ActiveTaskStep {
  index: number;
  tool: string;
  state: string;
}

export interface ActiveTask {
  task_id: string;
  session_id?: string | null;
  title?: string;
  state: string;
  step: string;
  started_at: string;
  steps: ActiveTaskStep[];
}

/** One live activity card per task; updated from SSE events and stored state. */
export interface TaskActivity {
  taskId: string;
  sessionId: string | null;
  state: "running" | "waiting" | "done" | "failed" | "cancelled";
  step: string;
  title?: string;
  startedAt: number;
  updatedAt: number;
  outcome: string;
  steps: ActiveTaskStep[];
  collapsed?: boolean;
}

export interface StreamHandlers {
  onSession: (info: { session_id: string; agent_id: string; title: string }) => void;
  onToken: (text: string) => void;
  onStatus: (phase: string, intent?: string, payload?: Record<string, unknown>) => void;
  onTask?: (task: TaskInfo) => void;
  onDone: (payload: { text: string; model?: string; action?: string; task?: unknown; approval?: Approval | null; approvals?: Approval[] }) => void;
  onApproval?: (approval: Approval) => void;
  onBrief?: (brief: Brief) => void;
  onError: (message: string) => void;
}

function parseBlock(block: string): { event: string; data: unknown } | null {
  const lines = block.split("\n");
  let event = "message";
  const data: string[] = [];
  for (const line of lines) {
    if (line.startsWith("event: ")) event = line.slice(7).trim();
    else if (line.startsWith("data: ")) data.push(line.slice(6));
  }
  if (!data.length) return null;
  try {
    return { event, data: JSON.parse(data.join("\n")) };
  } catch {
    return null;
  }
}

export interface StreamOptions {
  text: string;
  sessionId?: string | null;
  agentId?: string;
  model?: string | null;
  mode?: "chat" | "task";
  signal?: AbortSignal;
}

/**
 * Send a message and consume the server-sent event stream.
 * Resolves after the backend reports `done` or `error`; the caller never
 * assumes success on its own.
 */
export async function streamChat(options: StreamOptions, handlers: StreamHandlers): Promise<void> {
  const response = await fetch("/api/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-SAGE-Token": TOKEN },
    body: JSON.stringify({
      text: options.text,
      session_id: options.sessionId ?? null,
      agent_id: options.agentId ?? "friday",
      model: options.model ?? null,
      mode: options.mode ?? "chat",
    }),
    signal: options.signal,
  });

  if (!response.ok || !response.body) {
    let detail = `The backend rejected the message (${response.status}).`;
    try {
      const body = await response.json();
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      /* keep default */
    }
    handlers.onError(detail);
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let split = buffer.indexOf("\n\n");
      while (split !== -1) {
        const block = buffer.slice(0, split);
        buffer = buffer.slice(split + 2);
        const parsed = parseBlock(block);
        if (parsed) {
          const payload = parsed.data as Record<string, unknown>;
          switch (parsed.event) {
            case "session":
              handlers.onSession(payload as unknown as { session_id: string; agent_id: string; title: string });
              break;
            case "token":
              handlers.onToken(String(payload.text ?? ""));
              break;
            case "status":
              handlers.onStatus(String(payload.phase ?? ""), payload.intent as string | undefined, payload);
              break;
            case "task":
              handlers.onTask?.(payload as unknown as TaskInfo);
              break;
            case "approval":
              handlers.onApproval?.(payload as unknown as Approval);
              break;
            case "brief":
              handlers.onBrief?.(payload as unknown as Brief);
              break;
            case "done":
              handlers.onDone(payload as { text: string; model?: string; action?: string; task?: unknown; approval?: Approval | null; approvals?: Approval[] });
              return;
            case "error":
              handlers.onError(String(payload.message ?? "Unknown backend error."));
              return;
            default:
              break;
          }
        }
        split = buffer.indexOf("\n\n");
      }
    }
  } finally {
    reader.releaseLock();
  }
}

/** Subscribe to the live execution event stream (EventBus → SSE). */
export function subscribeEvents(onEvent: (event: ActivityEvent) => void): () => void {
  if (typeof EventSource === "undefined") return () => undefined;
  const source = new EventSource(`/api/events?token=${encodeURIComponent(TOKEN)}`);
  source.onmessage = (message) => {
    try {
      onEvent(JSON.parse(message.data) as ActivityEvent);
    } catch {
      /* ignore malformed frame */
    }
  };
  source.onerror = () => {
    // The browser retries automatically; nothing to do but stay quiet.
  };
  return () => source.close();
}
