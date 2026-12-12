import { useResource } from "../lib/useResource";
import { api } from "../lib/api";
import { Chip, ErrorState, Loading, ViewHead } from "../components/ui";

const TONE: Record<string, "ok" | "warn" | "error" | "neutral"> = {
  ok: "ok",
  info: "neutral",
  warn: "warn",
  error: "error",
};

export function SetupView() {
  const setup = useResource(() => api.setup(), []);

  const checks = setup.data?.checks ?? [];
  const problems = checks.filter((check) => check.status === "error").length;

  return (
    <div className="view-inner">
      <ViewHead eyebrow="Before you rely on it" title="Setup">
        Live checks against the parts SAGE needs. A red row is a real blocker, not a decoration — the same answer
        you would get from <code>sage doctor</code>.
      </ViewHead>

      {setup.loading ? <Loading label="Running dependency checks…" /> : null}
      {setup.error ? <ErrorState message={setup.error} onRetry={setup.reload} /> : null}

      {setup.data ? (
        <>
          <div style={{ display: "flex", gap: 8 }}>
            <Chip tone={problems ? "error" : "ok"}>
              {problems ? `${problems} blocker${problems === 1 ? "" : "s"}` : "all required parts ready"}
            </Chip>
            <Chip>{setup.data.models_ready} model(s) ready</Chip>
          </div>
          <div style={{ display: "grid", gap: 8 }}>
            {checks.map((check) => (
              <article className="card" key={check.id}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                  <h3>{check.label}</h3>
                  <Chip tone={TONE[check.status] ?? "neutral"}>{check.status}</Chip>
                </div>
                <p>{check.detail}</p>
              </article>
            ))}
          </div>
          <button type="button" className="btn" onClick={setup.reload}>
            Re-run checks
          </button>
        </>
      ) : null}
    </div>
  );
}
