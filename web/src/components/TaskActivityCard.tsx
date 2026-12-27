import { Check, ChevronDown, ChevronUp, Square, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useApp } from "../store/appStore";
import type { TaskActivity } from "../lib/api";

function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  return `${Math.floor(s / 60)}m ${s % 60}s`;
}

const GENERIC_OUTCOME = /^(?:finished|stopped|failed)\.?$/i;

export function TaskActivityCard({ task }: { task: TaskActivity }) {
  const stopTask = useApp((s) => s.stopTask);
  const live = task.state === "running" || task.state === "waiting";
  const [now, setNow] = useState(() => Date.now());
  const [collapsed, setCollapsed] = useState(false);
  const [stopping, setStopping] = useState(false);

  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [live]);

  useEffect(() => {
    if (live) {
      setCollapsed(false);
      setStopping(false);
      return;
    }
    const timer = window.setTimeout(() => setCollapsed(true), 2600);
    return () => window.clearTimeout(timer);
  }, [live, task.state]);

  const elapsed = formatElapsed(((live ? now : task.updatedAt) - task.startedAt) / 1000);
  const finishedSteps = task.steps.filter((s) => s.state === "COMPLETED");
  const title = task.title?.trim() || "";
  const outcome = task.outcome && !GENERIC_OUTCOME.test(task.outcome.trim()) ? task.outcome.trim() : "";
  const failureText = task.state === "failed" ? outcome || task.step : "";
  const statusText = live
    ? `${task.state === "waiting" ? "Waiting for approval: " : ""}${task.step}`
    : title || outcome || task.step;
  const stateIcon = (size: number) =>
    task.state === "done" ? (
      <Check size={size} aria-hidden="true" />
    ) : task.state === "cancelled" ? (
      <Square size={size} aria-hidden="true" />
    ) : (
      <X size={size} aria-hidden="true" />
    );

  const onStop = async () => {
    if (stopping) return;
    setStopping(true);
    await stopTask(task.taskId);
  };

  if (!live && collapsed) {
    return (
      <button
        type="button"
        className={`task-activity task-activity-collapsed task-activity-${task.state}`}
        onClick={() => setCollapsed(false)}
        aria-label={`Show details: ${statusText}`}
      >
        {stateIcon(15)}
        <span className="task-activity-summary">{statusText}</span>
        <span className="task-activity-elapsed" aria-hidden="true">{elapsed}</span>
        <ChevronDown size={14} aria-hidden="true" />
      </button>
    );
  }

  return (
    <section
      className={`task-activity task-activity-${task.state}`}
      aria-live="polite"
      aria-label={`Task ${task.taskId}`}
    >
      <div className="task-activity-head">
        <span className="task-activity-icon" aria-hidden="true">
          {live ? <span className="task-activity-pulse" /> : stateIcon(16)}
        </span>
        <div className="task-activity-body">
          <p className="task-activity-step">{statusText}</p>
          {task.steps.length > 0 && live ? (
            <ol className="task-activity-steps">
              {task.steps.map((step) => (
                <li key={step.index} className={`task-activity-stepitem is-${step.state.toLowerCase()}`}>
                  {step.state === "COMPLETED" ? (
                    <Check size={12} aria-hidden="true" />
                  ) : (
                    <span className="task-activity-dot" aria-hidden="true" />
                  )}
                  <span>{step.tool || `Step ${step.index}`}</span>
                </li>
              ))}
            </ol>
          ) : null}
        </div>
        <span className="task-activity-elapsed" aria-label={`Elapsed ${elapsed}`}>{elapsed}</span>
        {live ? (
          <button
            type="button"
            className="btn btn-sm task-activity-stop"
            onClick={() => void onStop()}
            disabled={stopping || task.state === "waiting"}
            title={task.state === "waiting" ? "Reject the approval card to stop here" : "Stop this task"}
          >
            <Square size={12} aria-hidden="true" />
            {stopping ? "Stopping" : "Stop"}
          </button>
        ) : (
          <button
            type="button"
            className="task-activity-toggle"
            onClick={() => setCollapsed(true)}
            aria-label="Hide task details"
          >
            <ChevronUp size={14} aria-hidden="true" />
          </button>
        )}
      </div>
      {live ? (
        <div className="task-activity-sweep" aria-hidden="true">
          <span className="task-activity-sweep-bar" />
        </div>
      ) : (
        <p className="task-activity-note">
          {task.state === "done"
            ? `${finishedSteps.length} step${finishedSteps.length === 1 ? "" : "s"} finished`
            : task.state === "cancelled"
              ? "Stopped before finishing."
              : failureText || "Did not finish."}
        </p>
      )}
    </section>
  );
}
