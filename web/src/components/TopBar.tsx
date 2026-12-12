import { Menu, Moon, PanelRight, RefreshCw, Sun } from "lucide-react";
import { useApp, type ViewId } from "../store/appStore";

const TITLES: Record<ViewId, string> = {
  chat: "Conversation",
  agents: "Agents",
  skills: "Skills",
  models: "Models",
  workflows: "Workflows",
  tasks: "Tasks",
  artifacts: "Artifacts",
  schedules: "Schedules",
  memory: "Memory",
  capabilities: "Capabilities",
  connections: "Connections",
  proposals: "Proposals",
  setup: "Setup",
  settings: "Settings",
};

function Dot({ state }: { state: "ok" | "warn" | "error" }) {
  return <span className="status-dot" data-state={state} aria-hidden="true" />;
}

export function TopBar() {
  const view = useApp((s) => s.view);
  const status = useApp((s) => s.status);
  const statusError = useApp((s) => s.statusError);
  const refreshStatus = useApp((s) => s.refreshStatus);
  const theme = useApp((s) => s.theme);
  const toggleTheme = useApp((s) => s.toggleTheme);
  const setDrawer = useApp((s) => s.setDrawer);
  const inspectorOpen = useApp((s) => s.inspectorOpen);
  const toggleInspector = useApp((s) => s.toggleInspector);
  const sessions = useApp((s) => s.sessions);
  const activeSessionId = useApp((s) => s.activeSessionId);
  const agents = status?.agents ?? [];
  const approvals = useApp((s) => s.approvals);

  const session = sessions.find((entry) => entry.session_id === activeSessionId);
  const title = view === "chat" ? session?.title || "New conversation" : TITLES[view];

  const backendState: "ok" | "warn" | "error" = statusError ? "error" : status ? "ok" : "warn";
  const ollamaState: "ok" | "warn" | "error" = !status ? "warn" : status.ollama === "ok" ? "ok" : "error";
  const modelLabel = status?.active_model && status.active_model !== "unavailable" ? status.active_model : "no model ready";
  const agentLabel = agents[0]?.name || agents[0]?.agent_id || "no agent";

  return (
    <header className="topbar">
      <button
        type="button"
        className="icon-btn mobile-only"
        onClick={() => setDrawer(true)}
        aria-label="Open navigation"
      >
        <Menu size={18} aria-hidden="true" />
      </button>

      <div className="topbar-title">
        <span className="topbar-eyebrow">
          {view === "chat" ? `SAGE · ${agentLabel}` : "SAGE workstation"}
        </span>
        <h1>{title}</h1>
      </div>

      <div className="topbar-spacer" />

      <div className="status-rail" role="status" aria-label="Runtime status">
        <span className="status-pill" title={statusError || "Local FastAPI backend"}>
          <Dot state={backendState} />
          <span className="status-label">backend{status?.runtime ? ` · ${status.runtime}` : ""}</span>
        </span>
        <span className="status-pill" title={ollamaState === "ok" ? "Ollama is answering" : "Ollama is not reachable"}>
          <Dot state={ollamaState} />
          <span className="status-label">ollama</span>
        </span>
        <span className="status-pill" data-optional="true" data-model="true" title="Model that will answer the next message">
          <Dot state={modelLabel === "no model ready" ? "warn" : "ok"} />
          <span className="status-label">{modelLabel}</span>
        </span>
        {approvals.length ? (
          <span className="status-pill" title="Pending approvals">
            <Dot state="warn" />
            <span className="status-label">{approvals.length} waiting</span>
          </span>
        ) : null}
      </div>

      <button type="button" className="icon-btn" onClick={() => void refreshStatus()} aria-label="Refresh runtime status">
        <RefreshCw size={15} aria-hidden="true" />
      </button>
      <button
        type="button"
        className="icon-btn"
        onClick={toggleTheme}
        aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
      >
        {theme === "dark" ? <Sun size={16} aria-hidden="true" /> : <Moon size={16} aria-hidden="true" />}
      </button>
      <button
        type="button"
        className="icon-btn"
        aria-pressed={inspectorOpen}
        onClick={toggleInspector}
        aria-label="Toggle activity inspector"
      >
        <PanelRight size={16} aria-hidden="true" />
      </button>
    </header>
  );
}
