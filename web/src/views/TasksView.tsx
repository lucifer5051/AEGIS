import { useState } from "react";
import { useResource, formatWhen } from "../lib/useResource";
import { api } from "../lib/api";
import { Chip, DataTable, ErrorState, Loading, ViewHead } from "../components/ui";

export function TasksView() {
  const tasks = useResource(() => api.tasks(), []);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const cancel = async (id: string) => {
    setBusy(id);
    setNotice(null);
    try {
      await api.cancelTask(id);
      setNotice(`Cancellation requested for ${id}.`);
      tasks.reload();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(null);
    }
  };

  const rows = (tasks.data?.tasks ?? []).map((task) => {
    const state = (task.state || "unknown").toLowerCase();
    const cancellable = ["running", "executing", "in_progress", "pending", "awaiting_approval"].includes(state);
    return {
      task: (
        <span style={{ display: "flex", flexDirection: "column", gap: 2 }}>
          <span>{task.goal || "(no goal recorded)"}</span>
          <span className="mono-sm">{task.task_id}</span>
        </span>
      ),
      state: (
        <Chip tone={state.includes("complet") ? "ok" : state.includes("fail") ? "error" : state.includes("await") ? "warn" : "neutral"}>
          {state}
        </Chip>
      ),
      when: formatWhen(task.updated_at || task.created_at),
      actions: (
        <div className="row-actions">
          <button
            type="button"
            className="btn btn-sm"
            disabled={!cancellable || busy === task.task_id}
            onClick={() => void cancel(task.task_id)}
          >
            Cancel
          </button>
        </div>
      ),
    };
  });

  return (
    <div className="view-inner">
      <ViewHead eyebrow="Execution history" title="Tasks">
        Every goal the supervisor executed, straight from the durable state store. Cancel only works while a task
        is still running.
      </ViewHead>

      {notice ? (
        <p role="status" style={{ fontSize: "var(--fs-sm)", color: "var(--muted)" }}>
          {notice}
        </p>
      ) : null}

      {tasks.loading ? <Loading /> : null}
      {tasks.error ? <ErrorState message={tasks.error} onRetry={tasks.reload} /> : null}

      {tasks.data ? (
        <DataTable
          columns={[
            { key: "task", label: "Goal" },
            { key: "state", label: "State" },
            { key: "when", label: "Updated" },
            { key: "actions", label: "", align: "right" },
          ]}
          rows={rows}
          empty="No task has been executed yet. Ask SAGE to do something in the conversation."
        />
      ) : null}
    </div>
  );
}
