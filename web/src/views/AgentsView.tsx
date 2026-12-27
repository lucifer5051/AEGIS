import { useResource } from "../lib/useResource";
import { api } from "../lib/api";
import { Card, Chip, ErrorState, Loading, ViewHead } from "../components/ui";

const MODEL_ALIAS_LABEL: Record<string, string> = {
  balanced: "Standard model (balanced speed and depth)",
  fast: "Fast model",
  reasoning: "Deep reasoning model",
  coding: "Coding model",
  local: "Local model",
};

export function AgentsView() {
  const agents = useResource(() => api.agents(), []);

  return (
    <div className="view-inner">
      <ViewHead eyebrow="Who is answering" title="Agents">
        Every agent is a profile in SAGE's registry with its own skills, tool permissions and model alias. The
        conversation uses the first agent in this list.
      </ViewHead>

      {agents.loading ? <Loading /> : null}
      {agents.error ? <ErrorState message={agents.error} onRetry={agents.reload} /> : null}

      {agents.data ? (
        <div className="grid-cards">
          {agents.data.agents.map((agent) => (
            <Card key={agent.agent_id}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <h3>{agent.name || agent.agent_id}</h3>
                <Chip tone={agent.status === "active" ? "ok" : "neutral"}>{agent.status || "registered"}</Chip>
              </div>
              <p>{agent.description || agent.persona || "No description recorded for this agent."}</p>
              <div className="card-foot">
                <Chip title="Model profile this agent uses">
                  {MODEL_ALIAS_LABEL[agent.model_alias ?? ""] ?? agent.model_alias ?? "Default model"}
                </Chip>
                <Chip>{(agent.skills || []).length} skills</Chip>
                <Chip>{(agent.tool_permissions || []).length} permissions</Chip>
              </div>
            </Card>
          ))}
          {agents.data.agents.length === 0 ? <p>No agents are registered.</p> : null}
        </div>
      ) : null}
    </div>
  );
}
