import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  session: vi.fn(),
  sessions: vi.fn(),
  cancel: vi.fn(),
  handlers: { current: null as Record<string, (arg?: never) => void> | null },
}));

vi.mock("../lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError,
    api: {
      session: (id: string) => mocks.session(id),
      sessions: () => mocks.sessions(),
      cancelChat: (id: string) => mocks.cancel(id),
    },
    streamChat: vi.fn(async (_body: unknown, handlers: Record<string, (arg?: never) => void>) => {
      mocks.handlers.current = handlers;
    }),
    subscribeEvents: vi.fn(() => () => {}),
  };
});

import { nextActivityTasks, useApp } from "./appStore";

function history(...contents: string[]) {
  return contents.map((content, index) => ({
    message_id: `m${index}`,
    role: index % 2 === 0 ? "user" : "agent",
    content,
    model_name: null,
    timestamp: "2026-12-12T10:00:00",
    tool_calls: [],
  }));
}

describe("appStore conversation isolation", () => {
  beforeEach(() => {
    mocks.handlers.current = null;
    mocks.session.mockReset().mockImplementation(async (id: string) => ({
      session_id: id,
      messages: history(`${id} question`, `${id} answer`),
      message_count: 2,
    }));
    mocks.sessions.mockReset().mockResolvedValue({ sessions: [] });
    mocks.cancel.mockReset().mockResolvedValue({ status: "cancelled" });
    useApp.setState({
      activeSessionId: null,
      messages: [],
      threadLoading: false,
      threadError: null,
      streaming: false,
      streamSessionId: null,
      streamText: "",
      phase: "",
      errors: {},
      pendingTask: null,
    });
  });

  it("loads each conversation's own history when it is opened", async () => {
    await useApp.getState().openSession("a");
    expect(useApp.getState().messages.map((m) => m.content)).toEqual(["a question", "a answer"]);

    await useApp.getState().openSession("b");
    expect(useApp.getState().activeSessionId).toBe("b");
    expect(useApp.getState().messages.map((m) => m.content)).toEqual(["b question", "b answer"]);
  });

  it("keeps a reply in the conversation that started it when the user switches away", async () => {
    useApp.setState({ activeSessionId: "a", messages: [] });
    const turn = useApp.getState().send("open chrome", "qwen3.5:4b");

    mocks.handlers.current?.onSession({ session_id: "a" } as never);
    mocks.handlers.current?.onToken("partial reply" as never);
    expect(useApp.getState().streamSessionId).toBe("a");

    await useApp.getState().openSession("b");
    // The live reply belongs to "a", so the UI must not render it in "b".
    expect(useApp.getState().streamSessionId).toBe("a");
    expect(useApp.getState().activeSessionId).toBe("b");

    mocks.handlers.current?.onDone({ text: "reply for a", model: "qwen3.5:4b" } as never);
    await turn;

    expect(useApp.getState().messages.map((m) => m.content)).toEqual(["b question", "b answer"]);
    expect(useApp.getState().streaming).toBe(false);
  });

  it("does not follow a new session if the user has already navigated away", async () => {
    useApp.setState({ activeSessionId: null, messages: [] });
    const turn = useApp.getState().send("first message", "qwen3.5:4b");

    await useApp.getState().openSession("b");
    mocks.handlers.current?.onSession({ session_id: "new-session" } as never);

    expect(useApp.getState().activeSessionId).toBe("b");
    expect(useApp.getState().streamSessionId).toBe("new-session");
    mocks.handlers.current?.onDone({ text: "reply", model: null } as never);
    await turn;
    expect(useApp.getState().messages.map((m) => m.content)).toEqual(["b question", "b answer"]);
  });

  it("new chat opens empty and the next reply lands in the new session", async () => {
    await useApp.getState().openSession("a");
    useApp.getState().newSession();
    expect(useApp.getState().activeSessionId).toBeNull();
    expect(useApp.getState().messages).toEqual([]);

    const turn = useApp.getState().send("hello", "qwen3.5:4b");
    mocks.handlers.current?.onSession({ session_id: "fresh" } as never);
    expect(useApp.getState().activeSessionId).toBe("fresh");
    mocks.handlers.current?.onDone({ text: "hi there", model: "qwen3.5:4b" } as never);
    await turn;

    expect(useApp.getState().messages.map((m) => [m.role, m.content])).toEqual([
      ["user", "hello"],
      ["agent", "hi there"],
    ]);
  });

  it("keeps a turn error with the session that produced it", async () => {
    useApp.setState({ activeSessionId: "a", messages: [] });
    const turn = useApp.getState().send("do a thing", "qwen3.5:4b");
    mocks.handlers.current?.onSession({ session_id: "a" } as never);
    mocks.handlers.current?.onError("Tool failed: boom" as never);
    await turn;

    expect(useApp.getState().errors.a).toBe("Tool failed: boom");
    await useApp.getState().openSession("b");
    expect(useApp.getState().errors.b).toBeUndefined();
  });
});

describe("nextActivityTasks session and title", () => {
  it("stores session id and title from task events and keeps a descriptive outcome", () => {
    const started = nextActivityTasks({}, {
      event_type: "task.started",
      task_id: "t9",
      payload: { task: { session_id: "sess-9", text: "Check gmail for new mail", state: "RUNNING" } },
    } as never);
    expect(started?.t9.sessionId).toBe("sess-9");
    expect(started?.t9.title).toBe("Check gmail for new mail");

    const completed = nextActivityTasks(started!, {
      event_type: "task.completed",
      task_id: "t9",
      message: "Finished.",
      payload: { task: { session_id: "sess-9", text: "Check gmail for new mail" } },
    } as never);
    expect(completed?.t9.sessionId).toBe("sess-9");
    expect(completed?.t9.title).toBe("Check gmail for new mail");
    expect(completed?.t9.outcome).toBe("");
  });

  it("strips class-name prefixes from failure messages", () => {
    const next = nextActivityTasks({}, {
      event_type: "task.failed",
      task_id: "t9",
      message: "ToolExecutionError: DesktopSecurityError: Notepad is not the active window.",
      payload: { task: { session_id: "sess-9", text: "New document" } },
    } as never);
    expect(next?.t9.outcome).toBe("Notepad is not the active window.");
    expect(next?.t9.sessionId).toBe("sess-9");
  });
});
