import { useEffect, useRef, useState } from "react";
import { AlertTriangle, ArrowDown, CheckCircle2, Check, ShieldQuestion, Wrench, X } from "lucide-react";
import { useApp } from "../store/appStore";
import { useResource, formatClock } from "../lib/useResource";
import { api, type Approval, type Brief, type TaskInfo } from "../lib/api";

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
import { TaskActivityCard } from "../components/TaskActivityCard";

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

function BriefBlock({ brief, failed }: { brief: Brief; failed?: boolean }) {
  const parts = brief.parts ?? [];
  if (!parts.length) return null;
  const addsInfo =
    parts.length > 1 ||
    Boolean(brief.assumptions?.length) ||
    parts.some(
      (part) =>
        (part.category !== "question" && part.category !== "chat") ||
        part.risk === "approval" ||
        part.available === false,
    );
  if (!addsInfo) return null;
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
    <details className="tool-card">
      <summary>
        <Wrench size={13} aria-hidden="true" />
        <span>Details</span>
      </summary>
      <div className="tool-body" style={{ display: "grid", gap: 8 }}>
        {tools.map((event, index) => (
          <div key={`${event.event_type}-${index}`}>
            <span className="mono-sm">{formatClock(event.timestamp)}</span>{" "}
            <span className="mono-sm">{event.event_type}</span>
            {event.message ? <p>{event.message}</p> : null}
            {event.payload ? <pre>{JSON.stringify(event.payload, null, 2)}</pre> : null}
          </div>
        ))}
      </div>
    </details>
  );
}

function looksTechnical(raw: string): boolean {
  return /traceback|exception|\bhttp\s*\d{3}\b|\b[45]\d\d\b|error:|errno|\{\s*"/i.test(raw);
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
            Details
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
  const taskActivity = useApp((s) => s.taskActivity);
  // Mid-turn the approvals arrive on the stream; after a reload the pending
  // approvals of this chat come from the list. A turn can queue several, so
  // every pending request gets its own card.
  const taskId = [...messages].reverse().find((m) => m.task_id)?.task_id ?? null;
  const fromList = approvals.filter(
    (a) => (sessionId && a.session_id === sessionId) || (taskId && a.task_id === taskId),
  );
  const seen = new Set(liveApprovals.map((a) => a.request_id));
  return [...liveApprovals, ...fromList.filter((a) => !seen.has(a.request_id))].filter(
    // Once approved, the task's live activity card replaces its approval card.
    (a) => !(a.task_id && taskActivity[a.task_id] && taskActivity[a.task_id].state !== "waiting"),
  );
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

function TaskActivityStack() {
  const taskActivity = useApp((s) => s.taskActivity);
  const sessionId = useApp((s) => s.activeSessionId);
  const streaming = useApp((s) => s.streaming);
  const streamTask = useApp((s) => s.streamTask);
  const cards = Object.values(taskActivity)
    .filter((t) => t.sessionId !== null && t.sessionId === sessionId)
    .filter((t) => !(streaming && streamTask?.id === t.taskId && t.state !== "done" && t.state !== "failed"))
    .sort((a, b) => a.startedAt - b.startedAt)
    .slice(-3);
  if (!cards.length) return null;
  return (
    <div className="task-activity-stack">
      {cards.map((task) => (
        <TaskActivityCard key={task.taskId} task={task} />
      ))}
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
  const openSession = useApp((s) => s.openSession);
  const taskActivity = useApp((s) => s.taskActivity);
  const failedCardVisible = Object.values(taskActivity).some(
    (t) => t.sessionId !== null && t.sessionId === sessionId && (t.state === "failed" || t.state === "cancelled"),
  );

  const models = useResource(() => api.models(), []);
  const scroller = useRef<HTMLDivElement>(null);
  const prevApprovalCount = useRef(0);
  const [newApprovalBelow, setNewApprovalBelow] = useState(false);
  const pendingApprovals = usePendingApprovals();
  const approvalCount = pendingApprovals.length;
  // A reply belongs to the session that started it: only render the live bubble there.
  const streamingHere = streaming && streamSessionId === sessionId;
  const queued = useApp((s) => s.queued);
  const queuedHere = queued.filter((item) => item.sessionId === sessionId);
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
            <TaskActivityStack />
            <PendingApproval />
          </div>
        ) : threadError ? (
          <div className="thread">
            <ErrorState message={threadError} onRetry={() => (sessionId ? void openSession(sessionId) : undefined)} />
            <TaskActivityStack />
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
            <TaskActivityStack />
            <PendingApproval />
          </div>
        ) : (
          <div className="thread">
            {messages.map((message) => {
              const isUser = message.role === "user";
              // One message per failure: the failed task card carries it.
              if (
                !isUser &&
                failedCardVisible &&
                /^(task could not complete|task failed|that did not finish|planning failed|couldn't finish)\b/i.test(
                  message.content.trim(),
                )
              ) {
                return null;
              }
              return (
                <article className={`msg ${isUser ? "msg-user" : "msg-agent"}`} key={message.localId}>
                  <div className="msg-meta">
                    <span className="msg-author">{isUser ? "You" : "SAGE"}</span>
                    <span>{formatClock(message.timestamp)}</span>
                    {message.model_name && message.model_name !== "supervisor" ? (
                      <span>{message.model_name}</span>
                    ) : null}
                  </div>
                  <div className="msg-body">{isUser ? message.content : <Markdown text={message.content} />}</div>
                  {!isUser && message.action === "connections" ? (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => useApp.getState().setView("connections")}
                    >
                      Open Connections
                    </button>
                  ) : null}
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

            {queuedHere.map((item, index) => (
              <article className="msg msg-user" key={item.id}>
                <div className="msg-meta">
                  <span className="msg-author">You</span>
                  <span role="status">Queued, #{index + 1} in line</span>
                </div>
                <div className="msg-body">{item.text}</div>
              </article>
            ))}

            {!failedCardVisible && draftError ? (
              <div className="approval" role="alert">
                <h3 style={{ color: "var(--danger)" }}>
                  <AlertTriangle size={15} aria-hidden="true" style={{ verticalAlign: "-2px", marginRight: 6 }} />
                  {draftError === "Cancelled." ? "Generation stopped" : "This turn did not complete"}
                </h3>
                <p style={{ fontSize: "var(--fs-sm)" }}>
                  {draftError === "Cancelled." || !looksTechnical(draftError)
                    ? draftError
                    : "SAGE could not finish this turn. Your message is still here, so you can try again."}
                </p>
                {draftError !== "Cancelled." && looksTechnical(draftError) ? (
                  <details style={{ marginTop: 8 }}>
                    <summary style={{ cursor: "pointer", fontSize: "var(--fs-xs)", color: "var(--muted)" }}>
                      Details
                    </summary>
                    <p className="approval-note mono-sm">{draftError}</p>
                  </details>
                ) : null}
                <div className="approval-actions">
                  <button type="button" className="btn btn-sm" onClick={dismissDraftError}>
                    <X size={13} aria-hidden="true" /> Dismiss
                  </button>
                </div>
              </div>
            ) : null}

            <TaskActivityStack />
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
