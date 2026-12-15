import { useMemo, useState, useEffect } from "react";
import {
  Activity,
  Bot,
  Boxes,
  CalendarClock,
  Cpu,
  Link2,
  FolderOpen,
  Gauge,
  LayoutGrid,
  ListChecks,
  MessageSquarePlus,
  PanelLeftClose,
  PanelLeftOpen,
  Plug,
  Settings,
  ShieldQuestion,
  Sparkles,
  Users,
  Workflow,
} from "lucide-react";
import type { ReactNode } from "react";
import { useApp, type ViewId } from "../store/appStore";
import { formatWhen } from "../lib/useResource";
import { api, UnattendedStatus } from "../lib/api";

interface NavEntry {
  id: ViewId;
  label: string;
  icon: ReactNode;
}

const PRIMARY_ITEMS: NavEntry[] = [
  { id: "chat", label: "Chat", icon: <LayoutGrid size={16} /> },
];

const MORE_ITEMS: NavEntry[] = [
  { id: "proposals", label: "Proposals", icon: <ShieldQuestion size={16} /> },
  { id: "tasks", label: "Tasks", icon: <ListChecks size={16} /> },
  { id: "connections", label: "Connections", icon: <Link2 size={16} /> },
  { id: "capabilities", label: "Capabilities", icon: <Plug size={16} /> },
  { id: "models", label: "Models", icon: <Cpu size={16} /> },
  { id: "skills", label: "Skills", icon: <Sparkles size={16} /> },
  { id: "workflows", label: "Workflows", icon: <Workflow size={16} /> },
  { id: "artifacts", label: "Artifacts", icon: <FolderOpen size={16} /> },
  { id: "schedules", label: "Schedules", icon: <CalendarClock size={16} /> },
  { id: "memory", label: "Memory", icon: <Boxes size={16} /> },
  { id: "agents", label: "Agents", icon: <Users size={16} /> },
  { id: "setup", label: "Setup", icon: <Gauge size={16} /> },
];

export function Sidebar({ onOpenSettings }: { onOpenSettings: () => void }) {
  const view = useApp((s) => s.view);
  const setView = useApp((s) => s.setView);
  const collapsed = useApp((s) => s.collapsed);
  const toggleSidebar = useApp((s) => s.toggleSidebar);
  const sessions = useApp((s) => s.sessions);
  const sessionsLoading = useApp((s) => s.sessionsLoading);
  const activeSessionId = useApp((s) => s.activeSessionId);
  const newSession = useApp((s) => s.newSession);
  const openSession = useApp((s) => s.openSession);
  const approvals = useApp((s) => s.approvals);
  const status = useApp((s) => s.status);
  // History search: filters the saved conversations without touching the server.
  const [query, setQuery] = useState("");
  // 24h unattended mode: status polled on mount, toggled from the pinned bottom zone.
  const [unattended, setUnattended] = useState<UnattendedStatus | null>(null);
  const [unattendedBusy, setUnattendedBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api.unattendedStatus().then((s) => {
      if (!cancelled) setUnattended(s);
    }).catch(() => {
      /* the endpoint reports 503 when automation is unavailable */
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const toggleUnattended = async () => {
    if (unattendedBusy) return;
    setUnattendedBusy(true);
    try {
      const next = unattended?.running ? await api.unattendedStop() : await api.unattendedStart();
      setUnattended(next);
    } catch {
      /* keep the previous status; the foot text still shows it */
    } finally {
      setUnattendedBusy(false);
    }
  };

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter(
      (s) =>
        (s.title || "").toLowerCase().includes(q) ||
        String(s.last_activity || "").toLowerCase().includes(q),
    );
  }, [sessions, query]);

  const badgeFor = (id: ViewId) => {
    if (id === "proposals" && approvals.length) return approvals.length;
    return null;
  };

  return (
    <aside className="sidebar" aria-label="Sidebar">
      <div className="sidebar-brand">
        <span className="brand-mark" aria-hidden="true">
          S
        </span>
        <span className="brand-text">
          <span className="brand-name">SAGE</span>
          <span className="brand-sub">Guidance &amp; Execution</span>
        </span>
      </div>

      <div className="sidebar-section">
        <button type="button" className="btn-new" onClick={newSession}>
          <MessageSquarePlus size={15} aria-hidden="true" />
          <span className="nav-label">New chat</span>
        </button>
      </div>

      <div className="sidebar-scroll">
        <div className="sidebar-section">
          <span className="nav-group-label">History</span>
          {!collapsed ? (
            <input
              type="search"
              className="sidebar-search"
              placeholder="Search chats…"
              aria-label="Search chat history"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          ) : null}
          <div className="session-list">
            {sessionsLoading && sessions.length === 0 ? (
              <div className="skeleton skeleton-row" style={{ margin: "8px 12px" }} />
            ) : null}
            {!sessionsLoading && filtered.length === 0 ? (
              <span style={{ fontSize: "var(--fs-2xs)", color: "var(--faint)", padding: "0 12px" }}>
                {query ? "No chats match that search." : "No saved conversations yet."}
              </span>
            ) : null}
            {filtered.slice(0, 12).map((session) => (
              <button
                type="button"
                key={session.session_id}
                className="session-item"
                data-active={session.session_id === activeSessionId}
                onClick={() => void openSession(session.session_id)}
                title={session.title}
              >
                <span>{session.title || "Untitled"}</span>
                <span className="session-meta">{formatWhen(session.last_activity)}</span>
              </button>
            ))}
            {!query && sessions.length > 12 ? (
              <span style={{ fontSize: "var(--fs-2xs)", color: "var(--faint)", padding: "0 12px" }}>
                {sessions.length - 12} older chats not shown.
              </span>
            ) : null}
          </div>
        </div>

        <nav className="sidebar-nav" aria-label="Main navigation">
          {PRIMARY_ITEMS.map((item) => (
            <button
              type="button"
              key={item.id}
              className="nav-item"
              aria-current={view === item.id ? "page" : undefined}
              onClick={() => setView(item.id)}
              title={item.label}
            >
              <span className="nav-icon" aria-hidden="true">
                {item.icon}
              </span>
              <span className="nav-label">{item.label}</span>
            </button>
          ))}
          <details open={MORE_ITEMS.some((m) => m.id === view)}>
            <summary className="nav-group-label" style={{ cursor: "pointer", listStyle: "none" }}>
              More {approvals.length ? `(${approvals.length})` : ""}
            </summary>
            {MORE_ITEMS.map((item) => (
              <button
                type="button"
                key={item.id}
                className="nav-item"
                aria-current={view === item.id ? "page" : undefined}
                onClick={() => setView(item.id)}
                title={item.label}
              >
                <span className="nav-icon" aria-hidden="true">
                  {item.icon}
                </span>
                <span className="nav-label">{item.label}</span>
                {badgeFor(item.id) ? <span className="nav-badge">{badgeFor(item.id)}</span> : null}
              </button>
            ))}
          </details>
        </nav>
      </div>

      {/* Pinned bottom zone: identity, settings, collapse. Always visible. */}
      <div className="sidebar-foot">
        <button
          type="button"
          className="nav-item"
          onClick={toggleUnattended}
          disabled={unattendedBusy}
          aria-pressed={Boolean(unattended?.running)}
          title={unattended?.running ? "Stop 24h unattended mode" : "Start 24h unattended mode"}
        >
          <span className="nav-icon" aria-hidden="true">
            <Bot size={16} />
          </span>
          <span className="nav-label">
            Unattended {unattended?.running ? "on" : "off"}
            {unattended?.kill_switch ? " (kill switch)" : ""}
          </span>
        </button>
        <button
          type="button"
          className="nav-item"
          onClick={onOpenSettings}
          aria-haspopup="dialog"
          title="Settings"
        >
          <span className="nav-icon" aria-hidden="true">
            <Settings size={16} />
          </span>
          <span className="nav-label">Settings</span>
        </button>
        <div className="sidebar-foot-text">
          <span>{status?.active_model && status.active_model !== "unavailable" ? status.active_model : "no model"}</span>
          <span style={{ display: "flex", alignItems: "center", gap: 4 }}>
            <Activity size={10} aria-hidden="true" /> {status?.runtime || "starting"}
          </span>
        </div>
        <button type="button" className="nav-item" onClick={toggleSidebar} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}>
          <span className="nav-icon" aria-hidden="true">
            {collapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
          </span>
          <span className="nav-label">Collapse</span>
        </button>
      </div>
    </aside>
  );
}
