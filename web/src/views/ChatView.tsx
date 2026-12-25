import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, ArrowDown, CheckCircle2, Check, Monitor, ShieldQuestion, Square, Wrench, X } from "lucide-react";
import { useApp } from "../store/appStore";
import { useResource, formatClock } from "../lib/useResource";
import { api, type Approval, type Brief, type DesktopControlStatus, type TaskInfo } from "../lib/api";

function taskStatusLabel(task: TaskInfo | null, phase: string, elapsed: number): string {
  if (task?.state === "queued") {
    return `Queued${task.queue_position ? `, #${task.queue_position} in line` : ""} (${elapsed}s)`;
  }
  if (task?.step) return `${task.step} (${elapsed}s)`;
  if (task?.state === "running") return `Working (${elapsed}s)`;
  return `${phase === "executing" ? "Running" : "Thinking"} (${elapsed}s)`;
}
import { Markdown } from "../components/Markdown";
import { Composer } from "../components/Composer";
import { ErrorState } from "../components/ui";

const CATEGORY_LABEL: Record<string, string> = {
  chat: "Chat",
  question: "Question",
  information_lookup: "Look up",
  create_edit: "Create",
  file_operation: "Files",
  external_effect: "Sends / pays",
  scheduled_task: "Scheduled",
  app_web_media: "App / browser",
};

const STEP_VERB: Record<string, string> = {
  focus_window: "Focus window",
  click: "Click",
  toggle: "Toggle",
  invoke: "Invoke",
  type: "Type",
  set_value: "Set value",
  key: "Press keys",
  scroll: "Scroll",
  launch: "Launch app",
  wait: "Wait",
  done: "Done",
  ask: "Ask",
  refuse: "Refuse",
};

/** Typed desktop control: request box, live steps, Stop, and the one pending
 *  desktop approval. Hidden entirely when the backend has no worker. */
export function DesktopControlPanel() {
  const [status, setStatus] = useState<DesktopControlStatus | null>(null);
  const [available, setAvailable] = useState<boolean | null>(null);
  const [goal, setGoal] = useState("");
  const [busyStarting, setBusyStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [runId, setRunId] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const next = await api.desktopControlStatus();
      setStatus(next);
      setAvailable(true);
      setError(null);
    } catch {
      setAvailable(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const busy = status?.busy ?? false;
  const run = status?.last ?? null;
  const active = busy || run?.status === "running" || run?.status === "awaiting_approval";
  // A failed or finished run never shows an approval prompt.
  const pending = active ? status?.pending_approval ?? null : null;

  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => void refresh(), 1200);
    return () => window.clearInterval(timer);
  }, [active, refresh]);

  useEffect(() => {
    if (run && !runId) setRunId(run.run_id);
  }, [run, runId]);

  const start = async () => {
    const text = goal.trim();
    if (!text || busyStarting) return;
    setBusyStarting(true);
    setError(null);
    try {
      const started = await api.desktopControlRun(text);
      setRunId(started.run_id);
      setGoal("");
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusyStarting(false);
    }
  };

  const stop = async () => {
    try {
      await api.desktopControlStop();
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  };

  const decide = async (approvalId: string, decision: "approve" | "reject") => {
    try {
      await api.desktopControlApproval(approvalId, decision);
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  };

  if (available === false) return null;

  return (
    <section className="desktop-control" aria-label="Desktop control">
      <div className="desktop-control-head">
        <Monitor size={15} aria-hidden="true" />
        <h2>Desktop control</h2>
        <span className="desktop-control-mode">local model · your permission rules apply</span>
      </div>
      <form
        className="desktop-control-form"
        onSubmit={(event) => {
          event.preventDefault();
          void start();
        }}
      >
        <input
          type="text"
          value={goal}
          onChange={(event) => setGoal(event.target.value)}
          placeholder='e.g. "Open Notepad, write a shopping list and save it"'
          aria-label="Typed desktop task"
          disabled={busy}
        />
        {busy ? (
          <button type="button" className="btn btn-sm" onClick={() => void stop()}>
            <Square size={12} aria-hidden="true" /> Stop
          </button>
        ) : (
          <button type="submit" className="btn btn-primary btn-sm" disabled={!goal.trim() || busyStarting}>
            Run
          </button>
        )}
      </form>
      {error ? (
        <p className="desktop-control-error" role="alert">{error}</p>
      ) : null}
      {pending ? (
        <div className="approval" role="alert">
          <h3><ShieldQuestion size={14} aria-hidden="true" style={{ verticalAlign: "-2px", marginRight: 6 }} />Desktop action needs approval</h3>
          <dl className="approval-facts">
            <dt>Action</dt><dd className="mono-sm">{pending.action}</dd>
            <dt>Window</dt><dd className="mono-sm">{pending.window || "—"}</dd>
            <dt>Control</dt><dd className="mono-sm">{pending.control || "—"}</dd>
            <dt>Risk</dt><dd>{pending.risk}</dd>
          </dl>
          {pending.detail ? <p className="approval-note mono-sm">{pending.detail}</p> : null}
          <div className="approval-actions">
            <button type="button" className="btn btn-primary btn-sm" onClick={() => void decide(pending.approval_id, "approve")}>
              <Check size={12} aria-hidden="true" /> Approve and run
            </button>
            <button type="button" className="btn btn-sm" onClick={() => void decide(pending.approval_id, "reject")}>
              <X size={12} aria-hidden="true" /> Reject
            </button>
          </div>
        </div>
      ) : null}
      {run && run.steps.length ? (
        <ol className="desktop-steps">
          {run.steps.map((step, index) => (
            <li className={`desktop-step desktop-step-${step.status}`} key={`${step.step}-${index}`}>
              <span className="desktop-step-verb">{STEP_VERB[step.parsed_action] ?? (step.parsed_action || "Step")}</span>
              <span className="desktop-step-status">{step.status}</span>
              {step.changed ? <span className="desktop-step-flag">verified</span> : null}
              {step.detail ? <span className="desktop-step-detail mono-sm">{step.detail}</span> : null}
            </li>
          ))}
        </ol>
      ) : null}
      {run && !busy && run.message ? (
        <p className="desktop-control-result">{run.message}</p>
      ) : null}
    </section>
  );
}

function BriefBlock({ brief, failed }: { brief: Brief; failed?: boolean }) {
  const parts = brief.parts ?? [];
  if (!parts.length) return null;
  return (
    <div className="brief" aria-label="What SAGE understood">
      <span className="brief-title">Understood</span>
      <ul className="brief-parts">
        {parts.map((part, index) => (
          <li className="brief-part" key={`${index}-${part.text}`}>
            <span className="brief-category">{CATEGORY_LABEL[part.category] ?? part.category}</span>
            <span className="brief-text">{part.text}</span>
            {part.risk === "approval" && !failed ? (
              <span className="brief-flag" title="Approval is asked when this action runs">may need approval</span>
            ) : null}
            {part.available === false ? <span className="brief-flag">no tool for this</span> : null}
          </li>
        ))}
      </ul>
      {brief.assumptions?.length ? (
        <p className="brief-note">Assumed: {brief.assumptions.join("; ")}</p>
      ) : null}
    </div>
  );
}

function ToolTrail() {
  const activity = useApp((s) => s.activity);
  const tools = activity
    .filter((event) => event.event_type.startsWith("tool.") || event.event_type.startsWith("step."))
    .slice(0, 6);
  if (!tools.length) return null;
  return (
    <div style={{ display: "grid", gap: 8 }}>
      {tools.map((event, index) => (
        <details className="tool-card" key={`${event.event_type}-${index}`}>
          <summary>
            <Wrench size={13} aria-hidden="true" />
            <span className="tool-name">{event.event_type}</span>
            <span style={{ marginLeft: "auto", fontSize: "var(--fs-2xs)" }}>{formatClock(event.timestamp)}</span>
          </summary>
          <div className="tool-body">
            <span className="mono-sm">{event.component || "runtime"}</span>
            {event.message ? <p>{event.message}</p> : null}
            {event.payload ? <pre>{JSON.stringify(event.payload, null, 2)}</pre> : null}
          </div>
        </details>
      ))}
    </div>
  );
}

function ApprovalCard({ approval }: { approval: Approval }) {
  const decideApproval = useApp((s) => s.decideApproval);
  const busy = useApp((s) => s.approvalsBusy.has(approval.request_id));
  const streaming = useApp((s) => s.streaming);
  const stop = useApp((s) => s.stop);
  const [elapsedSec, setElapsedSec] = useState(0);
  const approved = useRef(false);

  useEffect(() => {
    if (!(approved.current && streaming)) return;
    const timer = window.setInterval(() => setElapsedSec((s) => s + 1), 1000);
    return () => window.clearInterval(timer);
  }, [streaming]);
  return (
    <div className="approval" role="alert">
      <h3>
        <ShieldQuestion size={14} aria-hidden="true" style={{ verticalAlign: "-2px", marginRight: 6 }} />
        Waiting for approval
      </h3>
      <p>
        SAGE wants to <strong>{approval.action || approval.action_name || "run a step"}</strong>
        {approval.target ? <> on <span className="mono-sm">{approval.target}</span></> : null}. Nothing runs
        until you approve it.
      </p>
      <dl className="approval-facts">
        <dt>Risk</dt>
        <dd>{approval.risk_level || "unknown"}</dd>
        <dt>Reversible</dt>
        <dd>{approval.reversible === true ? "yes" : approval.reversible === false ? "no" : "unknown"}</dd>
      </dl>
      {approval.tool_name || approval.parameters_summary ? (
        <details style={{ marginTop: 8 }}>
          <summary style={{ cursor: "pointer", fontSize: "var(--fs-xs)", color: "var(--muted)" }}>
            Advanced
          </summary>
          {approval.tool_name ? <p className="mono-sm" style={{ marginTop: 6 }}>Tool: {approval.tool_name}</p> : null}
          {approval.parameters_summary ? (
            <p className="approval-note mono-sm">{approval.parameters_summary}</p>
          ) : null}
        </details>
      ) : null}
      <div className="approval-actions">
        {approved.current && streaming && !busy ? (
          <p className="approval-note" role="status">
            Running… ({elapsedSec}s){" "}
            <button type="button" className="btn btn-sm" onClick={() => void stop()}>
              <X size={12} aria-hidden="true" /> Stop
            </button>
          </p>
        ) : (
          <>
            <button
              type="button"
              className="btn btn-primary"
              style={{ minHeight: 40, padding: "8px 18px", fontWeight: 600 }}
              disabled={busy}
              onClick={() => {
                approved.current = true;
                void decideApproval(approval.request_id, "approve");
              }}
            >
              <Check size={15} aria-hidden="true" /> {busy ? "Approving…" : "Approve"}
            </button>
            <button
              type="button"
              className="btn"
              style={{ minHeight: 40, padding: "8px 18px", fontWeight: 600 }}
              disabled={busy}
              onClick={() => void decideApproval(approval.request_id, "reject")}
            >
              <X size={15} aria-hidden="true" /> {busy ? "…" : "Reject"}
            </button>
          </>
        )}
      </div>
    </div>
  );
}

function usePendingApprovals(): Approval[] {
  const liveApprovals = useApp((s) => s.liveApprovals);
  const approvals = useApp((s) => s.approvals);
  const messages = useApp((s) => s.messages);
  const sessionId = useApp((s) => s.activeSessionId);
  // Mid-turn the approvals arrive on the stream; after a reload the pending
  // approvals of this chat come from the list. A turn can queue several, so
  // every pending request gets its own card.
  const taskId = [...messages].reverse().find((m) => m.task_id)?.task_id ?? null;
  const fromList = approvals.filter(
    (a) => (sessionId && a.session_id === sessionId) || (taskId && a.task_id === taskId),
  );
  const seen = new Set(liveApprovals.map((a) => a.request_id));
  return [...liveApprovals, ...fromList.filter((a) => !seen.has(a.request_id))];
}

function ApprovalPin({ approvals }: { approvals: Approval[] }) {
  const decideApproval = useApp((s) => s.decideApproval);
  const busyIds = useApp((s) => s.approvalsBusy);
  if (!approvals.length) return null;
  const first = approvals[0];
  const anyBusy = approvals.some((a) => busyIds.has(a.request_id));
  const label = first.action || first.action_name || first.tool_name || "an action";
  return (
    <div className="approval-pin" role="status" aria-live="polite">
      <span className="approval-pin-text">
        <ShieldQuestion size={15} aria-hidden="true" />
        <span>
          Approval needed: <strong>{label}</strong>
          {approvals.length > 1 ? ` (+${approvals.length - 1} more)` : ""}
        </span>
      </span>
      <span className="approval-pin-actions">
        <button
          type="button"
          className="btn btn-primary btn-sm"
          aria-label="Approve pinned action"
          disabled={anyBusy}
          onClick={() => void decideApproval(first.request_id, "approve")}
        >
          <Check size={13} aria-hidden="true" /> Approve
        </button>
        <button
          type="button"
          className="btn btn-sm"
          aria-label="Reject pinned action"
          disabled={anyBusy}
          onClick={() => void decideApproval(first.request_id, "reject")}
        >
          <X size={13} aria-hidden="true" /> Reject
        </button>
      </span>
    </div>
  );
}

function PendingApproval() {
  const decideApprovals = useApp((s) => s.decideApprovals);
  const pending = usePendingApprovals();
  if (!pending.length) return null;

  return (
    <div className="approval-stack" role="group" aria-label="All pending approvals">
      {pending.length > 1 ? (
        <div className="approval">
          <h3>
            <ShieldQuestion size={14} aria-hidden="true" style={{ verticalAlign: "-2px", marginRight: 6 }} />
            {pending.length} steps are waiting for approval
          </h3>
          <p>Nothing runs until you decide. You can approve or reject them one by one, or all at once.</p>
          <div className="approval-actions">
            <button
              type="button"
              className="btn btn-primary"
              style={{ minHeight: 40, padding: "8px 18px", fontWeight: 600 }}
              onClick={() => void decideApprovals(pending.map((a) => a.request_id), "approve")}
            >
              <Check size={15} aria-hidden="true" /> Approve all
            </button>
            <button
              type="button"
              className="btn"
              style={{ minHeight: 40, padding: "8px 18px", fontWeight: 600 }}
              onClick={() => void decideApprovals(pending.map((a) => a.request_id), "reject")}
            >
              <X size={15} aria-hidden="true" /> Reject all
            </button>
          </div>
        </div>
      ) : null}
      {pending.map((approval) => (
        <ApprovalCard approval={approval} key={approval.request_id} />
      ))}
    </div>
  );
}

const PROMPTS = [
  { label: "Summarise what this machine can do", detail: "capabilities" },
  { label: "Create a file called notes.md with today's plan", detail: "runs a real tool" },
  { label: "Explain how SAGE enforces approvals", detail: "design" },
  { label: "List the files in the demo workspace", detail: "workspace" },
];

export function ChatView() {
  const messages = useApp((s) => s.messages);
  const streaming = useApp((s) => s.streaming);
  const streamSessionId = useApp((s) => s.streamSessionId);
  const streamText = useApp((s) => s.streamText);
  const phase = useApp((s) => s.phase);
  const streamTask = useApp((s) => s.streamTask);
  const threadError = useApp((s) => s.threadError);
  const threadLoading = useApp((s) => s.threadLoading);
  const sessionId = useApp((s) => s.activeSessionId);
  const draftError = useApp((s) => s.errors[sessionId ?? "new"] ?? null);
  const dismissDraftError = useApp((s) => s.dismissDraftError);
  const send = useApp((s) => s.send);
  const stop = useApp((s) => s.stop);
  const status = useApp((s) => s.status);
  const openSession = useApp((s) => s.openSession);

  const models = useResource(() => api.models(), []);
  const scroller = useRef<HTMLDivElement>(null);
  const prevApprovalCount = useRef(0);
  const [newApprovalBelow, setNewApprovalBelow] = useState(false);
  const pendingApprovals = usePendingApprovals();
  const approvalCount = pendingApprovals.length;
  // A reply belongs to the session that started it: only render the live bubble there.
  const streamingHere = streaming && streamSessionId === sessionId;
  const streamingElsewhere = streaming && streamSessionId !== sessionId;

  const isNearBottom = (element: HTMLElement, slack = 140) =>
    element.scrollHeight - element.scrollTop - element.clientHeight < slack;

  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const nearBottom = isNearBottom(element, 260);
    if (nearBottom || streamingHere) {
      element.scrollTo({ top: element.scrollHeight, behavior: streamingHere ? "auto" : "smooth" });
    }
  }, [messages.length, streamText, streamingHere]);

  // A new approval appears at the bottom of the thread. Follow it down when the
  // user is at the end of the chat; if they scrolled up to read, stay put and
  // offer a jump instead of yanking the view.
  useEffect(() => {
    const grew = approvalCount > prevApprovalCount.current;
    prevApprovalCount.current = approvalCount;
    if (!grew) {
      if (approvalCount === 0) setNewApprovalBelow(false);
      return;
    }
    const element = scroller.current;
    if (!element) return;
    if (isNearBottom(element, 200)) {
      setNewApprovalBelow(false);
      window.requestAnimationFrame(() => {
        element.scrollTo({ top: element.scrollHeight, behavior: "smooth" });
      });
    } else {
      setNewApprovalBelow(true);
    }
  }, [approvalCount]);

  const jumpToApproval = () => {
    const element = scroller.current;
    if (element) element.scrollTo({ top: element.scrollHeight, behavior: "smooth" });
    setNewApprovalBelow(false);
  };

  const readyModels = (models.data?.models ?? []).filter((entry) => entry.status === "READY");
  const visibleModels = readyModels.length ? readyModels : models.data?.models ?? [];
  const showWelcome = !threadLoading && !threadError && messages.length === 0 && !streamingHere;
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    if (!streamingHere) {
      setElapsedSec(0);
      return;
    }
    const started = Date.now();
    const id = window.setInterval(() => setElapsedSec(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(id);
  }, [streamingHere]);

  return (
    <>
      <div className="conversation-shell">
        <div
          className="conversation"
        ref={scroller}
        aria-live="polite"
        aria-busy={streamingHere}
        onScroll={(event) => {
          if (newApprovalBelow && isNearBottom(event.currentTarget)) setNewApprovalBelow(false);
        }}
      >
        {threadLoading ? (
          <div className="thread">
            <div className="skeleton skeleton-row" style={{ height: 18 }} />
            <div className="skeleton skeleton-row" />
            <div className="skeleton skeleton-row" />
            <PendingApproval />
          </div>
        ) : threadError ? (
          <div className="thread">
            <ErrorState message={threadError} onRetry={() => (sessionId ? void openSession(sessionId) : undefined)} />
            <PendingApproval />
          </div>
        ) : showWelcome ? (
          <div className="welcome">
            <span className="view-eyebrow">Local-first assistant</span>
            <h1>
              Think out loud with an agent that can <em>act</em>.
            </h1>
            <p>
              Ask in plain language. SAGE plans, calls its tools and shows every step — model, approvals and
              artifacts stay visible without crowding the page you are reading.
            </p>
            <div className="prompt-grid">
              {PROMPTS.map((prompt) => (
                <button
                  type="button"
                  key={prompt.label}
                  className="prompt-chip"
                  onClick={() => void send(prompt.label, models.data?.active_model ?? null)}
                >
                  {prompt.label}
                  <span>{prompt.detail}</span>
                </button>
              ))}
            </div>
            <PendingApproval />
          </div>
        ) : (
          <div className="thread">
            {messages.map((message) => {
              const isUser = message.role === "user";
              return (
                <article className={`msg ${isUser ? "msg-user" : "msg-agent"}`} key={message.localId}>
                  <div className="msg-meta">
                    <span className="msg-author">{isUser ? "You" : status?.agents?.[0]?.name || "SAGE"}</span>
                    <span>{formatClock(message.timestamp)}</span>
                    {message.model_name && message.model_name !== "supervisor" ? (
                      <span>{message.model_name}</span>
                    ) : null}
                  </div>
                  <div className="msg-body">{isUser ? message.content : <Markdown text={message.content} />}</div>
                  {!isUser && message.brief ? (
                    <BriefBlock
                      brief={message.brief}
                      failed={/^(task could not complete|task failed|that did not finish|planning failed|couldn't finish)\b/i.test(
                        message.content.trim(),
                      )}
                    />
                  ) : null}
                </article>
              );
            })}

            {streamingHere ? (
              <article className="msg msg-agent">
                <div className="msg-meta">
                  <span className="msg-author">SAGE</span>
                  <span>{taskStatusLabel(streamTask, phase, elapsedSec)}</span>
                  <button type="button" className="btn btn-sm" onClick={() => void stop()}>
                    <X size={12} aria-hidden="true" /> Stop
                  </button>
                </div>
                <div className="msg-body">
                  {streamText ? <Markdown text={streamText} /> : null}
                  <ToolTrail />
                  {!streamText ? (
                    <span className="thinking" role="status">
                      <span className="thinking-line" aria-hidden="true" />
                      {streamTask?.state === "queued"
                        ? `Queued${streamTask.queue_position ? `, #${streamTask.queue_position} in line` : ""}…`
                        : streamTask?.step
                          ? `${streamTask.step}…`
                          : `${phase === "executing" ? "Running" : "Thinking"}…`}{" "}
                      ({elapsedSec}s)
                    </span>
                  ) : (
                    <span className="streaming-caret" aria-hidden="true" />
                  )}
                </div>
              </article>
            ) : null}

            {draftError ? (
              <div className="approval" role="alert">
                <h3 style={{ color: "var(--danger)" }}>
                  <AlertTriangle size={15} aria-hidden="true" style={{ verticalAlign: "-2px", marginRight: 6 }} />
                  {draftError === "Cancelled." ? "Generation stopped" : "This turn did not complete"}
                </h3>
                <p style={{ fontSize: "var(--fs-sm)" }}>{draftError}</p>
                <div className="approval-actions">
                  <button type="button" className="btn btn-sm" onClick={dismissDraftError}>
                    <X size={13} aria-hidden="true" /> Dismiss
                  </button>
                </div>
              </div>
            ) : null}

            <PendingApproval />

            {messages.some((message) => message.model_name === "supervisor") ? (
              <p style={{ fontSize: "var(--fs-2xs)", color: "var(--faint)" }}>
                <CheckCircle2 size={12} aria-hidden="true" style={{ verticalAlign: "-2px" }} /> Task turns are
                executed by the SAGE supervisor, not by the model alone.
              </p>
            ) : null}
          </div>
        )}
      </div>
      {newApprovalBelow && approvalCount > 0 ? (
        <button type="button" className="new-approval-bar" onClick={jumpToApproval}>
          <ArrowDown size={14} aria-hidden="true" /> New approval below
        </button>
      ) : null}
      </div>

      <ApprovalPin approvals={pendingApprovals} />
      <DesktopControlPanel />
      <Composer models={visibleModels} activeModel={models.data?.active_model ?? ""} />

      {streamingElsewhere ? (
        <div className="stream-elsewhere" role="status">
          <span>
            SAGE is still replying in another conversation. That reply stays there.
          </span>
          <span className="stream-elsewhere-actions">
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => (streamSessionId ? void openSession(streamSessionId) : undefined)}
            >
              Open that reply
            </button>
            <button type="button" className="btn btn-sm" onClick={() => void stop()}>
              Stop
            </button>
          </span>
        </div>
      ) : null}
    </>
  );
}
