import { useEffect, useState } from "react";
import type { ReactElement } from "react";
import {
  Info,
  Monitor,
  Palette,
  Plug,
  Save,
  Server,
  SlidersHorizontal,
  Sparkles,
  Cpu,
  ShieldCheck,
} from "lucide-react";
import { useResource } from "../lib/useResource";
import { api, TOKEN } from "../lib/api";
import { Chip, ErrorState, Loading } from "../components/ui";
import { useApp } from "../store/appStore";
import { ModelsView } from "./ModelsView";
import { ConnectionsView } from "./ConnectionsView";
import { SkillsView } from "./SkillsView";
import { Permissions } from "./PermissionsView";

type Section =
  | "general"
  | "appearance"
  | "permissions"
  | "models"
  | "connections"
  | "plugins"
  | "skills"
  | "advanced"
  | "about";

const SECTIONS: { id: Section; label: string; icon: typeof Info }[] = [
  { id: "general", label: "General", icon: SlidersHorizontal },
  { id: "appearance", label: "Appearance", icon: Palette },
  { id: "permissions", label: "Permissions", icon: ShieldCheck },
  { id: "models", label: "Models", icon: Cpu },
  { id: "connections", label: "Connections", icon: Plug },
  { id: "plugins", label: "Plugins", icon: Server },
  { id: "skills", label: "Skills", icon: Sparkles },
  { id: "advanced", label: "Advanced", icon: Monitor },
  { id: "about", label: "About", icon: Info },
];

function General() {
  const status = useResource(() => api.statusDetail(), []);
  return (
    <div className="settings-section">
      <h3>This machine</h3>
      {status.loading ? <Loading label="Reading status…" /> : null}
      {status.error ? <ErrorState message={status.error} onRetry={status.reload} /> : null}
      {status.data ? (
        <dl className="settings-facts">
          <dt>Runtime</dt>
          <dd>{status.data.runtime}</dd>
          <dt>Backend</dt>
          <dd>{status.data.backend}</dd>
          <dt>Ollama</dt>
          <dd>{status.data.ollama}</dd>
          <dt>Active model</dt>
          <dd>{status.data.active_model || "none"}</dd>
          <dt>Models ready</dt>
          <dd>{status.data.models_ready}</dd>
          <dt>Agents</dt>
          <dd>{status.data.agent_count}</dd>
          <dt>Pending approvals</dt>
          <dd>{status.data.pending_approvals}</dd>
        </dl>
      ) : null}
    </div>
  );
}

function Appearance() {
  const theme = useApp((s) => s.theme);
  const toggleTheme = useApp((s) => s.toggleTheme);
  const collapsed = useApp((s) => s.collapsed);
  const toggleSidebar = useApp((s) => s.toggleSidebar);
  return (
    <div className="settings-section">
      <h3>Look</h3>
      <div className="settings-row">
        <span>Theme — {theme === "dark" ? "dark" : "light"}</span>
        <button type="button" className="btn" onClick={toggleTheme}>
          Switch to {theme === "dark" ? "light" : "dark"}
        </button>
      </div>
      <div className="settings-row">
        <span>Sidebar — {collapsed ? "icons only" : "labels shown"}</span>
        <button type="button" className="btn" onClick={toggleSidebar}>
          {collapsed ? "Show labels" : "Collapse to icons"}
        </button>
      </div>
    </div>
  );
}

function Plugins() {
  const caps = useResource(() => api.capabilities(), []);
  return (
    <div className="settings-section">
      <h3>Connected plugins</h3>
      <p>MCP servers and tools SAGE can call. Tools still run only through the tool broker, with approvals.</p>
      {caps.loading ? <Loading label="Reading capabilities…" /> : null}
      {caps.error ? <ErrorState message={caps.error} onRetry={caps.reload} /> : null}
      {caps.data ? (
        caps.data.mcp.length ? (
          <ul className="settings-list">
            {caps.data.mcp.map((entry, index) => (
              <li key={index}>
                <strong>{String((entry as { name?: string }).name ?? "server")}</strong>{" "}
                <span className="muted">{JSON.stringify(entry)}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">No MCP server is connected. Local tools: {caps.data.tool_count}.</p>
        )
      ) : null}
    </div>
  );
}

function Advanced() {
  const settings = useResource(() => api.settings(), []);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  useEffect(() => {
    if (settings.data) setDraft(JSON.stringify(settings.data.config, null, 2));
  }, [settings.data]);

  const save = async () => {
    setNotice(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(draft);
    } catch (error) {
      setNotice({ tone: "error", text: `Not valid JSON: ${(error as Error).message}` });
      return;
    }
    if (typeof parsed !== "object" || parsed === null) {
      setNotice({ tone: "error", text: "Configuration must be a JSON object." });
      return;
    }
    setSaving(true);
    try {
      const response = await fetch("/api/settings", {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-SAGE-Token": TOKEN,
        },
        body: JSON.stringify({ updates: parsed, layer: "GLOBAL", reason: "Edited in the SAGE web UI" }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.detail || `${response.status} ${response.statusText}`);
      }
      setNotice({ tone: "ok", text: "Saved to the configuration layer." });
      settings.reload();
    } catch (error) {
      setNotice({ tone: "error", text: error instanceof Error ? error.message : String(error) });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="settings-section">
      <h3>Effective configuration</h3>
      <p>
        The configuration after every layer has been resolved. Saving writes to the global layer through the
        configuration manager — the same path the CLI uses.
      </p>
      {settings.loading ? <Loading label="Reading configuration…" /> : null}
      {settings.error ? <ErrorState message={settings.error} onRetry={settings.reload} /> : null}
      {settings.data ? (
        <>
          <Chip>{Object.keys(settings.data.config ?? {}).length} top-level keys</Chip>
          <div className="field">
            <label htmlFor="settings-json">Configuration JSON</label>
            <textarea
              id="settings-json"
              rows={16}
              spellCheck={false}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              className="settings-json"
            />
          </div>
          {notice ? (
            <p role="status" className={notice.tone === "ok" ? "notice-ok" : "notice-error"}>
              {notice.text}
            </p>
          ) : null}
          <div className="settings-actions">
            <button type="button" className="btn btn-primary" onClick={() => void save()} disabled={saving}>
              <Save size={14} aria-hidden="true" /> {saving ? "Saving…" : "Save configuration"}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => settings.data && setDraft(JSON.stringify(settings.data.config, null, 2))}
            >
              Revert edits
            </button>
          </div>
        </>
      ) : null}
    </div>
  );
}

function About() {
  return (
    <div className="settings-section">
      <h3>About SAGE</h3>
      <p>
        SAGE — System for Autonomous Guidance &amp; Execution. A local-first assistant that plans, calls tools and
        shows every step.
      </p>
      <p>
        Built by <strong>Digvijay Dhepe (lucifer5051)</strong>.
      </p>
      <ul className="settings-list">
        <li>
          Licence: <a href="https://github.com/lucifer5051/AEGIS/blob/main/LICENSE">MIT</a>
        </li>
        <li>
          Third-party notices: <code>THIRD_PARTY_NOTICES.md</code>
        </li>
        <li>
          Source: <a href="https://github.com/lucifer5051/AEGIS">github.com/lucifer5051/AEGIS</a>
        </li>
      </ul>
    </div>
  );
}

const CONTENT: Record<Section, () => ReactElement | null> = {
  general: General,
  appearance: Appearance,
  permissions: Permissions,
  models: ModelsView,
  connections: ConnectionsView,
  plugins: Plugins,
  skills: SkillsView,
  advanced: Advanced,
  about: About,
};

export function SettingsView() {
  const [section, setSection] = useState<Section>("general");
  const SectionView = CONTENT[section];

  return (
    <div className="settings-layout">
      <nav className="settings-nav" aria-label="Settings sections">
        {SECTIONS.map((entry) => {
          const Icon = entry.icon;
          return (
            <button
              key={entry.id}
              type="button"
              className="settings-nav-item"
              aria-current={section === entry.id ? "page" : undefined}
              onClick={() => setSection(entry.id)}
            >
              <Icon size={16} aria-hidden="true" />
              <span>{entry.label}</span>
            </button>
          );
        })}
      </nav>
      <div className="settings-content">
        <SectionView />
      </div>
    </div>
  );
}
