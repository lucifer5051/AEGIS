import { useEffect, useState } from "react";
import { Shield } from "lucide-react";
import { api } from "../lib/api";
import type { PermissionLevelInfo, PermissionsPayload } from "../lib/api";
import { Chip, ErrorState, Loading } from "../components/ui";

function LevelCard({
  level,
  current,
  busy,
  onChoose,
}: {
  level: PermissionLevelInfo;
  current: number;
  busy: number | null;
  onChoose: (level: PermissionLevelInfo) => void;
}) {
  const active = level.level === current;
  const isMax = level.level === 4;
  return (
    <div className={`settings-section permission-level${active ? " permission-level-active" : ""}`}>
      <h3>
        L{level.level} — {level.name}
        {active ? <Chip>current</Chip> : null}
      </h3>
      <p>{level.summary}</p>
      <p>
        <strong>Runs without asking:</strong> {level.autonomous_risks || "nothing"}
      </p>
      {!active ? (
        <button
          type="button"
          className="btn"
          disabled={busy !== null}
          onClick={() => onChoose(level)}
        >
          {busy === level.level ? "Saving…" : isMax ? "Switch to L4 (type its name)" : `Switch to L${level.level}`}
        </button>
      ) : null}
    </div>
  );
}

export function Permissions() {
  const [resource, setResource] = useState<{ payload?: PermissionsPayload; error?: string; loading: boolean }>({
    loading: true,
  });
  const [busy, setBusy] = useState<number | null>(null);
  const [confirmName, setConfirmName] = useState("");
  const [confirmFor, setConfirmFor] = useState<number | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function load() {
    setResource({ loading: true });
    api
      .permissions()
      .then((payload) => setResource({ payload, loading: false }))
      .catch((err: unknown) =>
        setResource({ loading: false, error: err instanceof Error ? err.message : String(err) }),
      );
  }

  if (resource.loading) return <Loading label="Reading permission levels…" />;
  if (resource.error) return <ErrorState message={resource.error} onRetry={load} />;
  const payload = resource.payload;
  if (!payload) return null;

  async function choose(level: PermissionLevelInfo) {
    setBusy(level.level);
    setSaveError(null);
    try {
      await api.setPermissionLevel(level.level, level.level === 4 ? confirmName || undefined : undefined);
      setConfirmFor(null);
      setConfirmName("");
      load();
    } catch (err) {
      if (level.level === 4 && String(err).includes("typing")) {
        setConfirmFor(4);
      } else {
        setSaveError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="settings-section">
      <h3>
        <Shield size={16} aria-hidden="true" /> Permission level
      </h3>
      <p className="settings-hint">
        L{payload.current.level} — {payload.current.name} is active. The backend enforces it on
        every tool call; changes take effect immediately.
      </p>
      {confirmFor === 4 ? (
        <div className="settings-section">
          <p>
            L4 runs MEDIUM and HIGH actions without asking. Type{" "}
            <code>full_automation</code> to confirm:
          </p>
          <input
            aria-label="Type full_automation to confirm L4"
            value={confirmName}
            onChange={(event) => setConfirmName(event.target.value)}
          />
          <button type="button" className="btn" disabled={busy !== null} onClick={() => choose(payload!.levels.find((l) => l.level === 4)!)} >
            {busy === 4 ? "Saving…" : "Confirm L4"}
          </button>
        </div>
      ) : null}
      {saveError ? <ErrorState message={saveError} onRetry={() => setSaveError(null)} /> : null}
      {payload.levels.map((level) => (
        <LevelCard key={level.level} level={level} current={payload.current.level} busy={busy} onChoose={choose} />
      ))}
      <div className="settings-row" aria-label="Desktop control permissions">
        <div>
          <strong>Desktop control</strong>
          <p className="settings-hint">
            Typed computer tasks run one action at a time through the current level above. Actions that
            delete, send, pay or run code always ask first or are refused, password fields are never read
            or filled, and browsers always mean BrowserOS neo.
          </p>
        </div>
        <span className="badge">{payload.current.name}</span>
      </div>
    </div>
  );
}
