import { create } from "zustand";
import {
  api,
  ApiError,
  streamChat,
  subscribeEvents,
  type ActivityEvent,
  type Approval,
  type ChatMessage,
  type SessionSummary,
  type StatusDetail,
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
  | "proposals"
  | "setup"
  | "settings";

interface Message extends ChatMessage {
  localId: string;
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
  streamText: string;
  phase: string;
  draftError: string | null;
  activity: ActivityEvent[];
  approvals: Approval[];
  pendingTask: unknown;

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
  streamText: "",
  phase: "",
  draftError: null,
  activity: [],
  approvals: [],
  pendingTask: null,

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
        set(patch);
      });
    }
    await Promise.all([get().refreshStatus(), get().refreshSessions(), get().refreshApprovals()]);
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
      streamText: "",
      draftError: null,
      threadError: null,
      view: "chat",
      drawerOpen: false,
    });
  },

  send: async (text, model, mode = "chat") => {
    const trimmed = text.trim();
    if (!trimmed || get().streaming) return;

    const userMessage: Message = { role: "user", content: trimmed, localId: localId() };
    set({
      messages: [...get().messages, userMessage],
      streaming: true,
      streamText: "",
      draftError: null,
      phase: "starting",
    });

    abortController = new AbortController();

    try {
      await streamChat(
        {
          text: trimmed,
          sessionId: get().activeSessionId,
          model: model ?? null,
          mode,
          signal: abortController.signal,
        },
        {
          onSession: (info) => {
            set({ activeSessionId: info.session_id });
            void get().refreshSessions();
          },
          onStatus: (phase) => set({ phase }),
          onToken: (chunk) => set({ streamText: get().streamText + chunk }),
          onDone: (payload) => {
            set({
              streaming: false,
              streamText: "",
              phase: "",
              pendingTask: payload.task ?? null,
              messages: [
                ...get().messages,
                toMessage({
                  role: "agent",
                  content: payload.text,
                  model_name: payload.model ?? null,
                }),
              ],
            });
            void get().refreshSessions();
            void get().refreshStatus();
          },
          onError: (message) => {
            set({ streaming: false, streamText: "", phase: "", draftError: message });
          },
        },
      );
    } catch (error) {
      if ((error as Error).name === "AbortError") {
        set({ streaming: false, streamText: "", phase: "", draftError: "Cancelled." });
      } else {
        set({ streaming: false, streamText: "", phase: "", draftError: errorText(error) });
      }
    } finally {
      abortController = null;
    }
  },

  stop: async () => {
    const sessionId = get().activeSessionId;
    if (sessionId) {
      try {
        await api.cancelChat(sessionId);
      } catch {
        /* the stream will end on its own if the session is gone */
      }
    }
    abortController?.abort();
    set({ streaming: false, streamText: "", phase: "" });
  },

  dismissDraftError: () => set({ draftError: null }),
}));
