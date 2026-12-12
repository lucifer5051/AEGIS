import { useResource } from "../lib/useResource";
import { api } from "../lib/api";
import { Chip, DataTable, ErrorState, Loading, ViewHead } from "../components/ui";

export function SchedulesView() {
  const schedules = useResource(() => api.schedules(), []);
  const list = schedules.data?.schedules ?? [];

  const rows = list.map((schedule) => {
    const record = schedule as Record<string, unknown>;
    const enabled = record.enabled ?? record.is_active ?? record.status;
    const enabledText = typeof enabled === "boolean" ? (enabled ? "enabled" : "paused") : String(enabled ?? "—");
    return {
      name: String(record.name ?? record.schedule_id ?? record.job_id ?? "—"),
      when: String(record.cron ?? record.schedule ?? record.interval ?? record.next_run_at ?? "—"),
      last: String(record.last_run_at ?? record.last_run ?? "—"),
      state: <Chip tone={enabledText === "enabled" ? "ok" : "neutral"}>{enabledText.toLowerCase()}</Chip>,
    };
  });

  return (
    <div className="view-inner">
      <ViewHead eyebrow="Recurring work" title="Schedules">
        Jobs registered with the SAGE scheduler. This view reports what the scheduler store actually holds; it does
        not invent timers.
      </ViewHead>

      {schedules.loading ? <Loading /> : null}
      {schedules.error ? <ErrorState message={schedules.error} onRetry={schedules.reload} /> : null}

      {schedules.data ? (
        <>
          <div style={{ display: "flex", gap: 8 }}>
            <Chip tone={schedules.data.scheduler_running ? "ok" : "warn"}>
              scheduler {schedules.data.scheduler_running ? "running" : "stopped"}
            </Chip>
            <Chip>{list.length} jobs</Chip>
          </div>
          <DataTable
            columns={[
              { key: "name", label: "Job" },
              { key: "when", label: "Cadence" },
              { key: "last", label: "Last run" },
              { key: "state", label: "State" },
            ]}
            rows={rows}
            empty="No recurring job is registered"
          />
        </>
      ) : null}
    </div>
  );
}
