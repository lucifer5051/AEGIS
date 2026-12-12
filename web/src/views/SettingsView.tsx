import { useEffect, useState } from "react";
import { Save } from "lucide-react";
import { useResource } from "../lib/useResource";
import { api, TOKEN } from "../lib/api";
import { Chip, ErrorState, Loading, ViewHead } from "../components/ui";

export function SettingsView() {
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
    <div className="view-inner">
      <ViewHead eyebrow="How SAGE behaves" title="Settings">
        The effective configuration after every layer has been resolved. Saving writes to the global layer through
        the configuration manager — the same path the CLI uses.
      </ViewHead>

      {settings.loading ? <Loading label="Reading configuration…" /> : null}
      {settings.error ? <ErrorState message={settings.error} onRetry={settings.reload} /> : null}

      {settings.data ? (
        <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <Chip tone="accent">effective configuration</Chip>
            <Chip>{Object.keys(settings.data.config ?? {}).length} top-level keys</Chip>
          </div>
          <div className="field">
            <label htmlFor="settings-json">Configuration JSON</label>
            <textarea
              id="settings-json"
              rows={20}
              spellCheck={false}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              style={{ fontFamily: "var(--font-mono)", fontSize: "var(--fs-xs)", lineHeight: 1.5 }}
            />
          </div>
          {notice ? (
            <p role="status" style={{ color: notice.tone === "ok" ? "var(--ok)" : "var(--danger)", fontSize: "var(--fs-sm)" }}>
              {notice.text}
            </p>
          ) : null}
          <div style={{ display: "flex", gap: 8 }}>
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
