import { create } from "zustand";
import {
  api,
  ApiError,
  streamChat,
  subscribeEvents,
  type ActiveTask,
  type ActivityEvent,
  type Approval,
  type TaskActivity,
  type Brief,
  type ChatMessage,
  type SessionSummary,
  type StatusDetail,
  type TaskInfo,
} from "../lib/api";

export type ViewId =
  | "chat"
  | "agents"
  | "skills"
  | "models"
  | "workflows"
  | "tasks"
  | "artifacts"
  | "schedules"
  | "memory"
  | "capabilities"
  | "connections"
  | "proposals"
  | "setup"
  | "settings";

interface Message extends ChatMessage {
  localId: string;
  /** What SAGE understood from the turn that produced this reply. */
  brief?: Brief | null;
}

interface QueuedTurn {
  id: string;
  text: string;
  model: string | null;
  mode: "chat" | "task";
  sessionId: string | null;
}

interface AppState {
  view: ViewId;
  theme: "dark" | "light";
  collapsed: boolean;
  drawerOpen: boolean;
  inspectorOpen: boolean;

  status: StatusDetail | null;
  statusError: string | null;
  sessions: SessionSummary[];
  sessionsLoading: boolean;
  activeSessionId: string | null;
  messages: Message[];
  threadLoading: boolean;
  threadError: string | null;

  streaming: boolean;
  /** Session that owns the in-flight reply; null while none is running. */
  streamSessionId: string | null;
  streamText: string;
  phase: string;
  /** Per-session turn errors, so a failure stays in the conversation that caused it. */
  errors: Record<string, string>;
  activity: ActivityEvent[];
  /** One live activity card per task, keyed by task id; survives a reload from stored state. */
  taskActivity: Record<string, TaskActivity>;
  approvals: Approval[];
  /** Approvals raised by the current turn, shown inline in the chat — one card each. */
  liveApprovals: Approval[];
  /** Approval ids with a decision in flight, so their buttons go busy. */
  approvalsBusy: Set<string>;
  /** Structured understanding of the current turn, shown above the reply. */
  liveBrief: Brief | null;
  /** Persisted task behind the in-flight turn, shown as a live status card. */
  streamTask: TaskInfo | null;
  pendingTask: unknown;
  /** Requests sent while a turn is running; each runs in order and shows its position. */
  queued: QueuedTurn[];

  setView: (view: ViewId) => void;
  toggleTheme: () => void;
  toggleSidebar: () => void;
  setDrawer: (open: boolean) => void;
  toggleInspector: () => void;

  bootstrap: () => Promise<void>;
  refreshStatus: () => Promise<void>;
  refreshSessions: () => Promise<void>;
  refreshApprovals: () => Promise<void>;
  openSession: (id: string) => Promise<void>;
  newSession: () => void;
  send: (text: string, model?: string | null, mode?: "chat" | "task") => Promise<void>;
  stop: () => Promise<void>;
  stopTask: (taskId: string) => Promise<void>;
  decideApproval: (requestId: string, decision: "approve" | "reject", reason?: string) => Promise<string | null>;
  decideApprovals: (requestIds: string[], decision: "approve" | "reject") => Promise<string | null>;
  dismissDraftError: () => void;
}

let counter = 0;
const localId = () => `local-${Date.now()}-${counter++}`;

function toMessage(raw: ChatMessage): Message {
  return { ...raw, localId: raw.message_id ? `db-${raw.message_id}` : localId() };
}

function errorText(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return String(error);
}

let unsubscribeEvents: (() => void) | null = null;
let abortController: AbortController | null = null;
/** Identifies the current turn so late callbacks from a stopped or replaced one are ignored. */
let streamRunId = 0;

type TaskPatch = Partial<Omit<TaskActivity, "steps">> & { stepEntry?: { index: number; tool: string; state: string } };

const GENERIC_OUTCOME = /^(?:finished|stopped|failed)\.?$/i;

/** Strip exception class prefixes (ToolExecutionError: ...) from user-facing failure text. */
function plainError(text: string): string {
  let out = text.trim();
  for (let i = 0; i < 3; i += 1) {
    const next = out.replace(/^[A-Za-z_][\w.]*(?:Error|Exception)\s*:\s*/i, "");
    if (next === out) break;
    out = next;
  }
  return out;
}

function mergeTask(tasks: Record<string, TaskActivity>, taskId: string, patch: TaskPatch): Record<string, TaskActivity> {
  const now = Date.now();
  const prev = tasks[taskId];
  const base: TaskActivity =
    prev ?? {
      taskId,
      sessionId: null,
      title: "",
      state: "running",
      step: "Starting",
      startedAt: now,
      updatedAt: now,
      outcome: "",
      steps: [],
    };
  const { stepEntry, ...rest } = patch;
  let steps = base.steps;
  if (stepEntry) {
    steps = [...steps.filter((s) => s.index !== stepEntry.index), stepEntry].sort((a, b) => a.index - b.index);
  }
  return { ...tasks, [taskId]: { ...base, ...rest, steps, updatedAt: now } };
}

export function nextActivityTasks(tasks: Record<string, TaskActivity>, event: ActivityEvent): Record<string, TaskActivity> | null {
  const taskId = typeof event.task_id === "string" && event.task_id ? event.task_id : null;
  if (!taskId) return null;
  const meta = (event.metadata ?? {}) as Record<string, unknown>;
  const index = typeof meta.step_index === "number" ? meta.step_index : 0;
  const tool = typeof meta.tool === "string" ? meta.tool : "";
  const stepEntry = index ? { index, tool, state: "" } : undefined;
  const setStep = (state: string) => (stepEntry ? { ...stepEntry, state } : undefined);
  const payloadTask = ((event.payload as { task?: Record<string, unknown> } | undefined)?.task ?? {}) as Record<string, unknown>;
  const eventSession =
    typeof payloadTask.session_id === "string" && payloadTask.session_id
      ? payloadTask.session_id
      : typeof event.session_id === "string" && event.session_id
        ? event.session_id
        : null;
  const eventTitle = typeof payloadTask.text === "string" ? payloadTask.text.trim().slice(0, 120) : "";
  const context: TaskPatch = {
    ...(eventSession ? { sessionId: eventSession } : {}),
    ...(eventTitle ? { title: eventTitle } : {}),
  };
  const merge = (patch: TaskPatch) => mergeTask(tasks, taskId, { ...context, ...patch });
  switch (event.event_type) {
    case "task.started":
      return merge({ state: "running", step: "Starting", outcome: "", collapsed: false });
    case "approval.granted":
      if (tasks[taskId]?.state !== "running") {
        return merge({ state: "running", step: "Continuing" });
      }
      return null;
    case "step.started":
      return merge({ state: "running", step: event.message || "Working", stepEntry: setStep("RUNNING") });
    case "step.completed":
      return merge({
        state: "running",
        step: event.message || tasks[taskId]?.step || "Step finished",
        stepEntry: setStep("COMPLETED"),
      });
    case "step.failed":
      return merge({ state: "failed", step: plainError(event.message || "Step failed"), stepEntry: setStep("FAILED") });
    case "task.updated":
      if (event.status === "AWAITING_APPROVAL") {
        return merge({ state: "waiting", step: "Waiting for your approval" });
      }
      return null;
    case "approval.requested":
      return merge({ state: "waiting", step: "Waiting for your approval" });
    case "task.completed": {
      const message = event.message && !GENERIC_OUTCOME.test(event.message.trim()) ? event.message : "";
      return merge({
        state: "done",
        step: "Finished",
        outcome: message || tasks[taskId]?.outcome || "",
        collapsed: false,
      });
    }
    case "task.failed":
      return merge({
        state: "failed",
        step: "Failed",
        outcome: plainError(event.message || "The task failed."),
        collapsed: false,
      });
    case "task.cancelled":
      return merge({ state: "cancelled", step: "Stopped", outcome: "Stopped." });
    default:
      return null;
  }
}

function activityFromActiveTask(task: ActiveTask): TaskActivity {
  const startedAt = Date.parse(task.started_at) || Date.now();
  const waiting = task.state === "AWAITING_APPROVAL";
  return {
    taskId: task.task_id,
    sessionId: task.session_id ?? null,
    state: waiting ? "waiting" : "running",
    step: task.step || (waiting ? "Waiting for your approval" : "Working"),
    startedAt: Math.min(startedAt, Date.now()),
    updatedAt: Date.now(),
    outcome: "",
    steps: task.steps ?? [],
    collapsed: false,
  };
}

function drainQueue() {
  const state = useApp.getState();
  if (state.streaming || state.queued.length === 0) return;
  const [next, ...rest] = state.queued;
  useApp.setState({ queued: rest });
  void state.send(next.text, next.model, next.mode);
}

export const useApp = create<AppState>((set, get) => ({
  view: "chat",
  theme: (localStorage.getItem("sage.theme") as "dark" | "light") || "dark",
  collapsed: localStorage.getItem("sage.collapsed") === "true",
  drawerOpen: false,
  inspectorOpen: false,

  status: null,
  statusError: null,
  sessions: [],
  sessionsLoading: false,
  activeSessionId: null,
  messages: [],
  threadLoading: false,
  threadError: null,

  streaming: false,
  streamSessionId: null,
  streamText: "",
  phase: "",
  errors: {},
  activity: [],
  taskActivity: {},
  approvals: [],
  liveApprovals: [],
  approvalsBusy: new Set(),
  liveBrief: null,
  streamTask: null,
  pendingTask: null,
  queued: [],

  setView: (view) => set({ view, drawerOpen: false }),

  toggleTheme: () => {
    const theme = get().theme === "dark" ? "light" : "dark";
    localStorage.setItem("sage.theme", theme);
    document.documentElement.dataset.theme = theme;
    set({ theme });
  },

  toggleSidebar: () => {
    const collapsed = !get().collapsed;
    localStorage.setItem("sage.collapsed", String(collapsed));
    set({ collapsed });
  },

  setDrawer: (open) => set({ drawerOpen: open }),

  toggleInspector: () => set({ inspectorOpen: !get().inspectorOpen }),

  bootstrap: async () => {
    document.documentElement.dataset.theme = get().theme;
    if (!unsubscribeEvents) {
      unsubscribeEvents = subscribeEvents((event) => {
        const activity = [event, ...get().activity].slice(0, 80);
        const patch: Partial<AppState> = { activity };
        if (event.event_type === "approval.requested") patch.inspectorOpen = true;
        const next = nextActivityTasks(get().taskActivity, event);
        if (next) patch.taskActivity = next;
        set(patch);
      });
    }
    await Promise.all([get().refreshStatus(), get().refreshSessions(), get().refreshApprovals()]);
    try {
      const { tasks } = await api.activeTasks();
      if (tasks.length) {
        set((state) => {
          const taskActivity = { ...state.taskActivity };
          for (const task of tasks) {
            const existing = taskActivity[task.task_id];
            if (existing && existing.state !== "running" && existing.state !== "waiting") continue;
            taskActivity[task.task_id] = { ...activityFromActiveTask(task), ...(existing ?? {}) };
          }
          return { taskActivity };
        });
      }
    } catch {
      /* the card still appears once an event arrives */
    }
  },

  refreshStatus: async () => {
    try {
      const status = await api.statusDetail();
      set({ status, statusError: null });
    } catch (error) {
      set({ statusError: errorText(error) });
    }
  },

  refreshSessions: async () => {
    set({ sessionsLoading: true });
    try {
      const { sessions } = await api.sessions();
      set({ sessions, sessionsLoading: false });
    } catch (error) {
      set({ sessionsLoading: false, threadError: errorText(error) });
    }
  },

  refreshApprovals: async () => {
    try {
      const { approvals } = await api.approvals();
      set({ approvals });
    } catch {
      /* approvals are also visible in the Proposals view with a real error state */
    }
  },

  openSession: async (id) => {
    set({ activeSessionId: id, threadLoading: true, threadError: null, view: "chat", drawerOpen: false });
    try {
      const { messages } = await api.session(id);
      set({ messages: messages.map(toMessage), threadLoading: false });
    } catch (error) {
      set({ threadLoading: false, threadError: errorText(error), messages: [] });
    }
  },

  newSession: () => {
    set({
      activeSessionId: null,
      messages: [],
      errors: {},
      threadError: null,
      view: "chat",
      drawerOpen: false,
    });
  },

  send: async (text, model, mode = "chat") => {
    const trimmed = text.trim();
    if (!trimmed) return;
    if (get().streaming) {
      set((state) => ({
        queued: [
          ...state.queued,
          { id: localId(), text: trimmed, model: model ?? null, mode, sessionId: state.activeSessionId },
        ],
      }));
      return;
    }

    const startedIn = get().activeSessionId;
    const runId = streamRunId + 1;
    streamRunId = runId;
    let streamSession = startedIn;

    const userMessage: Message = { role: "user", content: trimmed, localId: localId() };
    set({
      messages: [...get().messages, userMessage],
      streaming: true,
      streamSessionId: startedIn,
      streamText: "",
      phase: "starting",
      liveBrief: null,
      streamTask: null,
    });

    abortController = new AbortController();

    try {
      await streamChat(
        {
          text: trimmed,
          sessionId: startedIn,
          model: model ?? null,
          mode,
          signal: abortController.signal,
        },
        {
          onSession: (info) => {
            if (runId !== streamRunId) return;
            streamSession = info.session_id;
            // Only follow the new session when the user is still where the turn started.
            const stillWatching = get().activeSessionId === startedIn;
            set({
              streamSessionId: info.session_id,
              ...(stillWatching ? { activeSessionId: info.session_id } : {}),
            });
            void get().refreshSessions();
          },
          onStatus: (phase, _intent, payload) => {
            if (runId !== streamRunId) return;
            const prev = get().streamTask;
            const taskId = payload?.task_id;
            if (typeof taskId === "string") {
              set({
                phase,
                streamTask: {
                  id: taskId,
                  state: String(payload?.state ?? (phase === "queued" ? "queued" : prev?.state ?? "running")),
                  queue_position:
                    typeof payload?.queue_position === "number"
                      ? payload.queue_position
                      : prev?.queue_position ?? null,
                  lane: prev?.lane,
                },
              });
            } else {
              set({ phase });
            }
          },
          onTask: (task) => {
            if (runId === streamRunId) set({ streamTask: task });
          },
          onApproval: (approval) => {
            if (runId !== streamRunId) return;
            set((state) => ({
              // One card per pending approval: a turn can queue several.
              liveApprovals: state.liveApprovals.some((a) => a.request_id === approval.request_id)
                ? state.liveApprovals
                : [...state.liveApprovals, approval],
              phase: "waiting_approval",
            }));
            void get().refreshApprovals();
          },
          onToken: (chunk) => {
            if (runId === streamRunId) set({ streamText: get().streamText + chunk });
          },
          onBrief: (brief) => {
            if (runId === streamRunId) set({ liveBrief: brief });
          },
          onDone: (payload) => {
            if (runId !== streamRunId) return;
            const watching = get().activeSessionId === streamSession;
            const liveApprovals = payload.approvals ?? (payload.approval ? [payload.approval] : []);
            const brief = get().liveBrief;
            set({
              streaming: false,
              streamSessionId: null,
              streamText: "",
              streamTask: null,
              phase: liveApprovals.length ? "waiting_approval" : "",
              liveApprovals,
              liveBrief: null,
              pendingTask: payload.task ?? null,
              ...(watching
                ? {
                    messages: [
                      ...get().messages,
                      { ...toMessage({
                        role: "agent",
                        content: payload.text,
                        model_name: payload.model ?? null,
                        action: payload.action ?? null,
                      }), brief },
                    ],
                  }
                : {}),
            });
            void get().refreshSessions();
            void get().refreshStatus();
            if (liveApprovals.length) void get().refreshApprovals();
            queueMicrotask(drainQueue);
          },
          onError: (message) => {
            if (runId !== streamRunId) return;
            const key = streamSession ?? "new";
            set((state) => ({
              streaming: false,
              streamSessionId: null,
              streamText: "",
              streamTask: null,
              phase: "",
              errors: { ...state.errors, [key]: message },
            }));
            queueMicrotask(drainQueue);
          },
        },
      );
    } catch (error) {
      if (runId !== streamRunId) return;
      const key = streamSession ?? "new";
      const message = (error as Error).name === "AbortError" ? "Cancelled." : errorText(error);
      set((state) => ({
        streaming: false,
        streamSessionId: null,
        streamText: "",
        streamTask: null,
        phase: "",
        errors: { ...state.errors, [key]: message },
      }));
      queueMicrotask(drainQueue);
    } finally {
      if (runId === streamRunId) abortController = null;
    }
  },

  stop: async () => {
    const sessionId = get().streamSessionId ?? get().activeSessionId;
    if (sessionId) {
      try {
        await api.cancelChat(sessionId);
      } catch {
        /* the stream will end on its own if the session is gone */
      }
    }
    streamRunId += 1;
    abortController?.abort();
    set({ streaming: false, streamSessionId: null, streamText: "", streamTask: null, phase: "" });
    queueMicrotask(drainQueue);
  },

  stopTask: async (taskId) => {
    try {
      await api.cancelTask(taskId);
    } catch {
      /* cancel can race the task ending; the stream reports the real end state */
    }
    set((state) => ({
      taskActivity: mergeTask(state.taskActivity, taskId, { state: "cancelled", step: "Stopped", outcome: "Stopped." }),
    }));
  },

  decideApproval: async (requestId, decision) => {
    return get().decideApprovals([requestId], decision);
  },

  decideApprovals: async (requestIds, decision) => {
    try {
      set((state) => ({
        approvalsBusy: new Set([...state.approvalsBusy, ...requestIds]),
      }));
      const results = await api.decideApprovals(requestIds, decision);
      if (decision === "approve") {
        const started = results as unknown as Array<{ task_id?: string | null; message?: string }>;
        const taskId = started.map((r) => r?.task_id).find((id): id is string => typeof id === "string" && !!id);
        if (taskId) {
          set((state) => ({
            taskActivity: mergeTask(state.taskActivity, taskId, { state: "running", step: "Continuing", outcome: "", collapsed: false }),
          }));
        }
      }
      set((state) => ({
        // While the turn keeps streaming the approved card stays mounted and
        // shows Running with a Stop button; it leaves only when it is over.
        liveApprovals:
          get().streaming || state.liveApprovals.some((a) => !requestIds.includes(a.request_id))
            ? state.liveApprovals
            : state.liveApprovals.filter((a) => !requestIds.includes(a.request_id)),
        approvalsBusy: new Set(
          [...state.approvalsBusy].filter((id) => !requestIds.includes(id)),
        ),
      }));
      await Promise.all([get().refreshApprovals(), get().refreshStatus()]);
      const sessionId = get().activeSessionId;
      if (sessionId) await get().openSession(sessionId);
      const message = (results[results.length - 1] as { message?: string } | undefined)?.message;
      return message ?? null;
    } catch (error) {
      set((state) => ({
        approvalsBusy: new Set(
          [...state.approvalsBusy].filter((id) => !requestIds.includes(id)),
        ),
      }));
      return errorText(error);
    }
  },

  dismissDraftError: () =>
    set((state) => {
      const key = state.activeSessionId ?? "new";
      if (!(key in state.errors)) return state;
      const errors = { ...state.errors };
      delete errors[key];
      return { errors };
    }),
}));
