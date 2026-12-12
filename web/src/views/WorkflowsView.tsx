import { useResource } from "../lib/useResource";
import { api } from "../lib/api";
import { Chip, DataTable, ErrorState, Loading, ViewHead } from "../components/ui";

export function WorkflowsView() {
  const workflows = useResource(() => api.workflows(), []);
  const list = workflows.data?.workflows ?? [];

  const rows = list.map((workflow) => {
    const record = workflow as Record<string, unknown>;
    return {
      id: <span className="mono-sm">{String(record.delegation_id ?? record.workflow_id ?? record.id ?? "—")}</span>,
      goal: String(record.goal ?? record.objective ?? record.name ?? "—"),
      agents: Array.isArray(record.assigned_agents)
        ? (record.assigned_agents as unknown[]).length
        : Array.isArray(record.agents)
          ? (record.agents as unknown[]).length
          : "—",
      state: <Chip tone={String(record.status ?? record.state ?? "").toUpperCase().includes("COMPLET") ? "ok" : "neutral"}>
        {String(record.status ?? record.state ?? "unknown").toLowerCase()}
      </Chip>,
    };
  });

  return (
    <div className="view-inner">
      <ViewHead eyebrow="Multi-agent execution" title="Workflows">
        Delegation chains the central brain has created for multi-agent work. Each row is a live record from the
        delegation engine.
      </ViewHead>

      {workflows.loading ? <Loading /> : null}
      {workflows.error ? <ErrorState message={workflows.error} onRetry={workflows.reload} /> : null}

      {workflows.data ? (
        <DataTable
          columns={[
            { key: "id", label: "Workflow" },
            { key: "goal", label: "Goal" },
            { key: "agents", label: "Agents", align: "right" },
            { key: "state", label: "State" },
          ]}
          rows={rows}
          empty="No multi-agent workflow has been started yet"
        />
      ) : null}
    </div>
  );
}
