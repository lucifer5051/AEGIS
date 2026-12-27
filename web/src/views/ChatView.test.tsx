import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ChatView } from "./ChatView";
import { useApp } from "../store/appStore";
import { api, type Approval } from "../lib/api";

function approval(id: string, overrides: Partial<Approval> = {}): Approval {
  return {
    request_id: id,
    task_id: "task-1",
    session_id: "s1",
    action_name: "windows.open_web_page",
    action: "open a web page",
    target: "https://example.com",
    risk_level: "medium",
    reversible: true,
    ...overrides,
  };
}

function seed(state: Record<string, unknown>) {  useApp.setState({
    messages: [],
    threadLoading: false,
    threadError: null,
    approvals: [],
    liveApprovals: [],
    activity: [],
    streaming: false,
    streamSessionId: null,
    streamText: "",
    phase: "",
    errors: {},
    status: null,
    activeSessionId: "s1",
    ...state,
  });
}

describe("ChatView approvals", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    Element.prototype.scrollTo = vi.fn() as never;
    vi.spyOn(api, "models").mockResolvedValue({ models: [], active_model: "qwen" } as never);
    vi.spyOn(api, "approvals").mockResolvedValue({ approvals: [] });
    vi.spyOn(api, "statusDetail").mockResolvedValue({} as never);
    vi.spyOn(api, "decideApprovals").mockResolvedValue([{}] as never);
  });

  it("gives every pending approval its own Approve and Reject after a reload", async () => {
    seed({ approvals: [approval("a1"), approval("a2")] });
    render(<ChatView />);

    const cards = await screen.findByLabelText("All pending approvals");
    expect(within(cards).getAllByRole("button", { name: /approve/i })).toHaveLength(3); // 2 + approve all
    expect(within(cards).getAllByRole("button", { name: /^reject$/i })).toHaveLength(2);
  });

  it("still shows the cards when the chat itself has no messages yet", async () => {
    seed({ messages: [], approvals: [approval("a1"), approval("a2")] });
    render(<ChatView />);

    expect(await screen.findByLabelText("All pending approvals")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^reject$/i })).toHaveLength(2);
  });

  it("shows the cards while the thread is still loading", async () => {
    seed({ threadLoading: true, approvals: [approval("a1")] });
    render(<ChatView />);

    expect(await screen.findByRole("button", { name: /^approve$/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^reject$/i })).toBeInTheDocument();
  });

  it("shows the cards when loading the thread failed", async () => {
    seed({ threadError: "Could not reach SAGE.", approvals: [approval("a1")] });
    render(<ChatView />);

    expect(await screen.findByRole("button", { name: /^approve$/i })).toBeInTheDocument();
  });

  it("renders two live approvals from one turn as two separate cards", async () => {
    seed({
      messages: [{ localId: "m1", role: "user", content: "open two things" }],
      liveApprovals: [approval("a1"), approval("a2", { target: "https://second.example" })],
      phase: "waiting_approval",
    });
    render(<ChatView />);

    const stack = await screen.findByLabelText("All pending approvals");
    expect(within(stack).getByText(/2 steps are waiting for approval/i)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^reject$/i })).toHaveLength(2);
  });

  it("decides only the card that was clicked", async () => {
    seed({ approvals: [approval("a1"), approval("a2")] });
    render(<ChatView />);

    const rejects = await screen.findAllByRole("button", { name: /^reject$/i });
    await userEvent.click(rejects[1]);

    await waitFor(() => expect(api.decideApprovals).toHaveBeenCalledWith(["a2"], "reject"));
    expect(api.decideApprovals).toHaveBeenCalledTimes(1);
  });

  it("offers approve all for several pending actions", async () => {
    seed({ approvals: [approval("a1"), approval("a2")] });
    render(<ChatView />);

    await userEvent.click(await screen.findByRole("button", { name: /approve all/i }));

    await waitFor(() => expect(api.decideApprovals).toHaveBeenCalledWith(["a1", "a2"], "approve"));
  });

  it("does not show approvals that belong to another chat", async () => {
    seed({ approvals: [approval("a1", { session_id: "other", task_id: null })] });
    render(<ChatView />);

    await screen.findByText(/Think out loud/i);
    expect(screen.queryByRole("button", { name: /^approve$/i })).not.toBeInTheDocument();
  });
});

  it("disables the buttons while a decision is in flight, then shows Running with Stop", async () => {
    seed({
      approvals: [approval("a1")],
      streaming: true,
      activeSessionId: "s1",
    });
    let resolve!: (v: unknown) => void;
    vi.spyOn(api, "decideApprovals").mockImplementation(
      () => new Promise((res: (v: never[]) => void) => { resolve = res as never; }),
    );

    render(<ChatView />);

    const approveBtn = await screen.findByRole("button", { name: /^approve$/i });
    await userEvent.click(approveBtn);
    // In flight: the same button shows the busy label and both are disabled.
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /approving/i })).toBeDisabled(),
    );
    resolve([{}]);
    await waitFor(() =>
      expect(screen.getByText(/Running… \(/)).toBeInTheDocument(),
    );
    expect(screen.getAllByRole("button", { name: /stop/i }).length).toBeGreaterThan(0);
  });
describe("ChatView activity cards and failure display", () => {
  const baseTask = {
    taskId: "t1",
    sessionId: "s1" as string | null,
    title: "Open notes.txt in notepad",
    state: "failed" as const,
    step: "Failed",
    startedAt: Date.now() - 1000,
    updatedAt: Date.now(),
    outcome: "That file does not exist in the workspace folder.",
    steps: [],
  };

  it("shows a failed card in its own chat with a descriptive title and one failure message", async () => {
    seed({
      activeSessionId: "s1",
      messages: [
        {
          message_id: "m1",
          role: "agent",
          content: "Task could not complete: ToolExecutionError: file not found",
          model_name: null,
          timestamp: "2026-12-12T10:00:00",
          tool_calls: [],
        },
      ],
      taskActivity: { t1: baseTask },
      errors: { s1: "Task could not complete: file not found" },
    });
    render(<ChatView />);

    expect(await screen.findByText("Open notes.txt in notepad")).toBeInTheDocument();
    expect(screen.queryByText(/Task could not complete/)).not.toBeInTheDocument();
    expect(screen.queryByText(/ToolExecutionError/)).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("does not show a task card without a session id in a new chat", async () => {
    seed({
      activeSessionId: null,
      taskActivity: { t1: { ...baseTask, sessionId: null, state: "done", title: "Old task" } },
    });
    render(<ChatView />);

    expect(screen.queryByText("Old task")).not.toBeInTheDocument();
  });

  it("renders a stopped task with neutral non-error styling", async () => {
    seed({
      taskActivity: { t1: { ...baseTask, state: "cancelled", outcome: "Stopped." } },
    });
    render(<ChatView />);

    const card = await screen.findByLabelText("Task t1");
    expect(card.className).toContain("task-activity-cancelled");
    expect(card.className).not.toContain("task-activity-failed");
    expect(screen.getByText("Open notes.txt in notepad")).toBeInTheDocument();
  });
});
