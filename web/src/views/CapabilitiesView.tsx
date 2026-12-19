import { useResource } from "../lib/useResource";
import { api } from "../lib/api";
import { Chip, DataTable, ErrorState, Loading, ViewHead } from "../components/ui";

type ToolEntry = Record<string, unknown>;

const RISK_TONES: Record<string, "error" | "warn" | "ok" | "neutral"> = {
  critical: "error",
  high: "error",
  medium: "warn",
  low: "ok",
};

/** The broker reports tools as a name-keyed map; accept a list too, for older payloads. */
function toolList(payload: unknown): ToolEntry[] {
  if (Array.isArray(payload)) return payload as ToolEntry[];
  if (payload && typeof payload === "object") return Object.values(payload as Record<string, ToolEntry>);
  return [];
}

export function CapabilitiesView() {
  const capabilities = useResource(() => api.capabilities(), []);
  const tools = toolList(capabilities.data?.tools);
  const mcpServers = toolList(capabilities.data?.mcp);

  const rows = tools.map((tool) => {
    const name = String(tool.name ?? tool.tool_name ?? "—");
    const risk = String(tool.risk ?? tool.risk_level ?? "standard");
    return {
      name: (
        <span style={{ display: "flex", flexDirection: "column", gap: 2 }}>
          <strong style={{ fontWeight: 500 }}>{name}</strong>
          <span className="mono-sm">{String(tool.description ?? tool.summary ?? "")}</span>
        </span>
      ),
      action: <span className="mono-sm">{String(tool.action_name ?? tool.category ?? "—")}</span>,
      risk: <Chip tone={RISK_TONES[risk.toLowerCase()] ?? "neutral"}>{risk.toLowerCase()}</Chip>,
    };
  });

  return (
    <div className="view-inner">
      <ViewHead eyebrow="Tools and integrations" title="Capabilities">
        The live tool registry. Every entry is a callable the ToolBroker exposes to a plan; whether a call is
        allowed is still decided by Trust Core at execution time.
      </ViewHead>

      {capabilities.loading ? <Loading /> : null}
      {capabilities.error ? <ErrorState message={capabilities.error} onRetry={capabilities.reload} /> : null}

      {capabilities.data ? (
        <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <Chip tone="accent">{capabilities.data.tool_count ?? tools.length} tools registered</Chip>
            <Chip>{toolList(capabilities.data.mcp).length} MCP servers</Chip>
          </div>
          <DataTable
            columns={[
              { key: "name", label: "Tool" },
              { key: "action", label: "Action" },
              { key: "risk", label: "Risk" },
            ]}
            rows={rows}
            empty="The tool broker reported no tools"
          />

          <article className="card">
            <h3>MCP servers</h3>
            {mcpServers.length === 0 ? (
              <p>
                No MCP server is configured. Desktop control uses SAGE's built-in Windows tools; external MCP
                integrations show up here once registered.
              </p>
            ) : (
              <ul>
                {mcpServers.map((server) => {
                  const name = String(server.name ?? "server");
                  const isDemo = /demo/i.test(name);
                  const readOnly = Boolean(server.read_only);
                  const toolCount = Number(server.tool_count ?? 0);
                  return (
                    <li key={name}>
                      <strong>{name}</strong>{" "}
                      <Chip tone={server.state === "UP" ? "ok" : "error"}>
                        {String(server.state ?? "unknown")}
                      </Chip>{" "}
                      {readOnly ? <Chip tone="ok">read-only</Chip> : null}{" "}
                      <Chip>{toolCount} tools</Chip>{" "}
                      {isDemo ? <Chip tone="warn">demo server — sample tools, not a real integration</Chip> : null}
                      {server.reason ? <span className="mono-sm"> {String(server.reason)}</span> : null}
                    </li>
                  );
                })}
              </ul>
            )}
          </article>
        </>
      ) : null}
    </div>
  );
}
