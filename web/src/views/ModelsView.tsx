import { useEffect, useState } from "react";
import { useResource, formatWhen } from "../lib/useResource";
import { api } from "../lib/api";
import { Chip, DataTable, ErrorState, Loading, ViewHead } from "../components/ui";

export function ModelsView() {
  const models = useResource(() => api.models(), []);
  const routing = useResource(() => api.modelRouting(), []);
  const [mappings, setMappings] = useState<Record<string, string>>({});
  const [savingRouting, setSavingRouting] = useState(false);
  const [routingMsg, setRoutingMsg] = useState<string | null>(null);

  useEffect(() => {
    if (routing.data?.mappings) {
      setMappings(routing.data.mappings);
    }
  }, [routing.data]);

  async function saveRouting() {
    setSavingRouting(true);
    setRoutingMsg(null);
    try {
      const res = await api.saveModelRouting(mappings);
      setMappings(res.mappings);
      setRoutingMsg("Saved task routing.");
    } catch (err) {
      setRoutingMsg(err instanceof Error ? err.message : "Could not save routing.");
    } finally {
      setSavingRouting(false);
    }
  }

  const rows = (models.data?.models ?? []).map((model) => ({
    model: (
      <span style={{ display: "flex", flexDirection: "column", gap: 2 }}>
        <strong style={{ fontWeight: 500 }}>{model.display_name || model.model_id}</strong>
        <span className="mono-sm">{model.model_id}</span>
      </span>
    ),
    provider: (
      <span style={{ display: "flex", gap: 6, alignItems: "center" }}>
        {model.provider_id}
        <Chip>{model.provider_type}</Chip>
      </span>
    ),
    state: (
      <Chip tone={model.status === "READY" ? "ok" : model.status === "UNREACHABLE" ? "error" : "warn"}>
        {model.status.toLowerCase()}
      </Chip>
    ),
    context: model.context_window ? model.context_window.toLocaleString() : "—",
  }));

  return (
    <div className="view-inner">
      <ViewHead eyebrow="What answers you" title="Models">
        Availability comes from live provider discovery, not from a saved dropdown value. A model is only
        “ready” when its provider answered just now.
      </ViewHead>

      {models.loading ? <Loading /> : null}
      {models.error ? <ErrorState message={models.error} onRetry={models.reload} /> : null}

      {models.data ? (
        <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <Chip tone={models.data.ollama_reachable ? "ok" : "error"}>
              ollama {models.data.ollama_reachable ? "reachable" : "offline"}
            </Chip>
            <Chip tone="accent">answering: {models.data.active_model}</Chip>
            <Chip>{models.data.counts.local_ready} local ready</Chip>
            <Chip>{models.data.counts.cloud_ready} cloud ready</Chip>
            <Chip>checked {formatWhen(models.data.checked_at)}</Chip>
          </div>

          <DataTable
            columns={[
              { key: "model", label: "Model" },
              { key: "provider", label: "Provider" },
              { key: "state", label: "State" },
              { key: "context", label: "Context", align: "right" },
            ]}
            rows={rows}
            empty="No providers reported a model. Start Ollama or configure a cloud key in Settings."
          />

          {!models.data.ollama_reachable ? (
            <p style={{ color: "var(--muted)", fontSize: "var(--fs-sm)" }}>
              Ollama is not answering on 127.0.0.1:11434. Messages will fail until a provider is reachable — SAGE
              will not pretend otherwise.
            </p>
          ) : null}

          {Object.keys(mappings).length > 0 ? (
            <article className="card" style={{ marginTop: 16 }}>
              <h3>Task Routing</h3>
              <p style={{ color: "var(--muted)", fontSize: "var(--fs-sm)" }}>
                Map each task category to a model alias or local model ID. Persisted across restarts.
              </p>
              <div style={{ display: "grid", gap: 8, marginTop: 8 }}>
                {Object.entries(mappings).map(([category, target]) => (
                  <label key={category} style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <span className="mono-sm" style={{ minWidth: 160 }}>{category}</span>
                    <input
                      type="text"
                      value={target}
                      onChange={(e) => setMappings((prev) => ({ ...prev, [category]: e.target.value }))}
                      style={{ flex: 1 }}
                    />
                  </label>
                ))}
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 12 }}>
                <button type="button" className="btn btn-primary" onClick={() => void saveRouting()} disabled={savingRouting}>
                  {savingRouting ? "Saving…" : "Save routing"}
                </button>
                {routingMsg ? <span className="mono-sm">{routingMsg}</span> : null}
              </div>
            </article>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
