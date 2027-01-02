import { useCallback, useEffect, useState } from "react";
import { QrCode, RefreshCw, ShieldAlert, Unplug, Wifi } from "lucide-react";
import { api, type BrowserOSStatus, type GoogleWorkspaceStatus, type WhatsAppStatus } from "../lib/api";
import { Chip, ErrorState, Loading, ViewHead } from "../components/ui";

const STATE_LABEL: Record<WhatsAppStatus["state"], string> = {
  not_connected: "Not connected",
  waiting_for_qr: "Waiting for QR",
  connecting: "Connecting",
  connected: "Connected",
  error: "Error",
  simulation: "Simulation",
};

const STATE_TONE: Record<WhatsAppStatus["state"], "ok" | "warn" | "error" | "neutral"> = {
  not_connected: "neutral",
  waiting_for_qr: "warn",
  connecting: "warn",
  connected: "ok",
  error: "error",
  simulation: "warn",
};

export function ConnectionsView() {
  const [status, setStatus] = useState<WhatsAppStatus | null>(null);
  const [browseros, setBrowseros] = useState<BrowserOSStatus | null>(null);
  const [google, setGoogle] = useState<GoogleWorkspaceStatus | null>(null);
  const [googleBusy, setGoogleBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"connect" | "disconnect" | "sim" | "logout" | "owner" | null>(null);
  const [ownerInput, setOwnerInput] = useState("");

  const saveOwner = async () => {
    setBusy("owner");
    try {
      const next = await api.whatsappSetOwner(ownerInput.trim());
      setStatus(next);
      setOwnerInput("");
      setError(next.owner_saved ? null : next.detail);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(null);
    }
  };

  const load = useCallback(async () => {
    try {
      const [wa, bo, gw] = await Promise.all([
        api.whatsappStatus(),
        api.browserosStatus().catch(() => null),
        api.googleWorkspaceStatus().catch(() => null),
      ]);
      setStatus(wa);
      if (bo) setBrowseros(bo);
      if (gw) setGoogle(gw);
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  }, []);

  useEffect(() => {
    void load();
    const fast = status?.process_running || google?.state === "waiting_for_sign_in";
    const timer = window.setInterval(() => void load(), fast ? 2500 : 15000);
    return () => window.clearInterval(timer);
  }, [load, status?.process_running, google?.state]);

  const run = async (kind: "connect" | "disconnect" | "sim" | "logout") => {
    setBusy(kind);
    try {
      const next =
        kind === "connect"
          ? await api.whatsappConnect()
          : kind === "disconnect"
            ? await api.whatsappDisconnect()
            : kind === "logout"
              ? await api.whatsappLogout()
              : await api.whatsappSimulation(!(status?.simulation ?? false));
      setStatus(next);
      setError(next.state === "error" ? next.detail : null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="view-inner">
      <ViewHead eyebrow="Channels" title="Connections">
        WhatsApp runs through the existing Baileys bridge. This page reports what the bridge and runtime actually
        report — it never shows a connected state that is not real.
      </ViewHead>

      {error ? (
        <ErrorState
          title={status ? "WhatsApp reported a problem" : "The backend did not answer"}
          message={error}
          onRetry={() => void load()}
        />
      ) : null}
      {!status && !error ? <Loading label="Reading bridge state…" /> : null}

      <article className="card">
        <div className="card-head">
          <h3>Google Workspace (read only)</h3>
          <Chip
            tone={
              google?.state === "connected"
                ? "ok"
                : google?.state === "error" || google?.state === "expired"
                  ? "error"
                  : google && google.state !== "not_set_up"
                    ? "warn"
                    : "neutral"
            }
          >
            {google?.label ?? "Not set up"}
          </Chip>
        </div>
        <p>
          {google?.detail ||
            "Gmail, Calendar, Drive, Docs and Sheets through workspace-mcp --read-only. Cannot send, delete, share or edit."}
        </p>
        {google?.email ? (
          <p>
            Connected account: <strong>{google.email}</strong>
          </p>
        ) : null}
        {google?.services?.length ? (
          <p>
            Working services: {google.services.join(", ")}
          </p>
        ) : null}
        {google?.last_checked ? (
          <p className="mono-sm">Last check: {new Date(google.last_checked).toLocaleString()}</p>
        ) : null}
        <div style={{ display: "flex", gap: 8, marginTop: 12, flexWrap: "wrap" }}>
          <button
            type="button"
            className="btn"
            disabled={googleBusy || google?.state === "connected" || google?.state === "waiting_for_sign_in"}
            onClick={async () => {
              setGoogleBusy(true);
              try {
                setGoogle(await api.googleWorkspaceConnect());
              } catch (caught) {
                setError(caught instanceof Error ? caught.message : String(caught));
              } finally {
                setGoogleBusy(false);
              }
            }}
          >
            <Wifi size={16} /> {googleBusy ? "Working…" : "Connect"}
          </button>
          <button
            type="button"
            className="btn"
            disabled={googleBusy || !google || google.state === "not_set_up"}
            onClick={async () => {
              setGoogleBusy(true);
              try {
                setGoogle(await api.googleWorkspaceDisconnect());
              } catch (caught) {
                setError(caught instanceof Error ? caught.message : String(caught));
              } finally {
                setGoogleBusy(false);
              }
            }}
          >
            <Unplug size={16} /> Disconnect
          </button>
          <button
            type="button"
            className="btn"
            disabled={
              googleBusy ||
              !google ||
              google.state === "not_set_up" ||
              google.state === "waiting_for_sign_in"
            }
            onClick={async () => {
              setGoogleBusy(true);
              try {
                setGoogle(await api.googleWorkspaceTest());
              } catch (caught) {
                setError(caught instanceof Error ? caught.message : String(caught));
              } finally {
                setGoogleBusy(false);
              }
            }}
          >
            <RefreshCw size={16} /> Test connection
          </button>
        </div>
        <details style={{ marginTop: 14 }}>
          <summary>Setup help</summary>
          <ul>
            <li>Enable these five APIs in Google Cloud: Gmail API, Google Calendar API, Google Drive API, Google Docs API, Google Sheets API.</li>
            <li>Create an OAuth client of type Desktop app, then add your Google account as a test user on the OAuth consent screen.</li>
            <li>
              Set Windows environment variables <code>GOOGLE_OAUTH_CLIENT_ID</code>, <code>GOOGLE_OAUTH_CLIENT_SECRET</code> and{" "}
              <code>USER_GOOGLE_EMAIL</code>. Values stay in Windows and are never shown in SAGE.
            </li>
            <li>Testing sign-in expires after 7 days; press Connect again to renew it.</li>
            <li>Read-only access for Gmail, Calendar, Drive, Docs and Sheets. Cannot send, delete, share or edit.</li>
          </ul>
        </details>
      </article>

      {status ? (
        <>
          <article className="card">
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <h3>
                <Wifi size={16} /> WhatsApp
              </h3>
              <Chip tone={STATE_TONE[status.state]}>{STATE_LABEL[status.state]}</Chip>
            </div>
            <p>{status.detail}</p>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 8 }}>
              <Chip tone={status.node_available ? "ok" : "error"}>
                {status.node_available ? "Node.js found" : "Node.js missing"}
              </Chip>
              <Chip tone={status.bridge_ready ? "ok" : "warn"}>
                {status.bridge_ready ? "bridge installed" : "bridge deps missing"}
              </Chip>
              <Chip tone={status.paired ? "ok" : "neutral"}>
                {status.paired ? "session saved" : "no saved session"}
              </Chip>
              <Chip tone={status.process_running ? "ok" : "neutral"}>
                {status.process_running ? "runtime running" : "runtime stopped"}
              </Chip>
            </div>
            <div style={{ display: "flex", gap: 8, marginTop: 12, flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn"
                disabled={busy !== null || status.process_running}
                onClick={() => void run("connect")}
              >
                <QrCode size={16} /> {busy === "connect" ? "Starting…" : "Connect / show QR"}
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy !== null || !status.process_running}
                onClick={() => void run("disconnect")}
              >
                <Unplug size={16} /> {busy === "disconnect" ? "Stopping…" : "Disconnect"}
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy !== null || !status.paired}
                onClick={() => void run("logout")}
                title="Stop the bridge and delete this device's saved session"
              >
                <ShieldAlert size={16} /> {busy === "logout" ? "Forgetting…" : "Forget this device"}
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy !== null}
                onClick={() => void run("sim")}
              >
                <RefreshCw size={16} />{" "}
                {busy === "sim" ? "Saving…" : status.simulation ? "Turn simulation off" : "Turn simulation on"}
              </button>
            </div>
          </article>

          {status.state === "waiting_for_qr" ? (
            <article className="card">
              <h3>Scan to pair</h3>
              <p>
                Open WhatsApp → Linked devices → Link a device, then scan this code. The code refreshes while the
                runtime runs; press Connect again if it expires.
              </p>
              {status.qr_png ? (
                <img
                  className="qr-image"
                  src={status.qr_png}
                  alt="WhatsApp pairing QR code — scan with Linked devices"
                  style={{ width: 260, height: 260, imageRendering: "pixelated", background: "#fff", padding: 8, borderRadius: 8 }}
                />
              ) : status.qr ? (
                <pre className="qr" aria-label="WhatsApp pairing code">
                  {status.qr}
                </pre>
              ) : (
                <p>No pairing code yet — the runtime is still starting. Watch the log below.</p>
              )}
            </article>
          ) : null}

          {status.state === "simulation" ? (
            <article className="card">
              <h3>Simulation mode is ON</h3>
              <p>
                Incoming and outgoing messages are simulated for demos and tests. Nothing is sent to WhatsApp and no
                real contact sees anything. Turn it off before connecting a real session.
              </p>
            </article>
          ) : null}

          <article className="card">
            <h3>
              <Wifi size={16} /> Owner number
            </h3>
            <p>
              Your own WhatsApp number, with country code. Pairing works without it; owner commands in chat stay off
              until it is saved. Saved masked: {status.owner_set ? status.owner_jid : "not set"}.
            </p>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <input
                type="tel"
                value={ownerInput}
                onChange={(event) => setOwnerInput(event.target.value)}
                placeholder="919876543210"
                aria-label="Owner WhatsApp number"
                style={{ minWidth: 220 }}
              />
              <button
                type="button"
                className="btn"
                disabled={busy !== null || ownerInput.trim().length === 0}
                onClick={() => void saveOwner()}
              >
                {busy === "owner" ? "Saving…" : "Save owner number"}
              </button>
            </div>
          </article>

          <article className="card">
            <h3>
              <ShieldAlert size={16} /> Account risk
            </h3>
            <p>
              Unofficial bridges such as this one can get a WhatsApp account banned. Use a spare number, keep the
              approved-contact list short, and never send bulk or unsolicited messages.
            </p>
          </article>

          <article className="card">
            <h3>
              Approved contacts ({status.contacts.length}/{status.max_contacts})
            </h3>
            {status.contacts.length === 0 ? (
              <p>
                No contacts are approved yet. Add one with{" "}
                <code>python -m src whatsapp add --jid &lt;number&gt;</code>; only approved contacts can receive
                drafts.
              </p>
            ) : (
              <ul>
                {status.contacts.map((contact) => (
                  <li key={contact.jid}>
                    <strong>{contact.label || contact.jid}</strong> <code>{contact.jid}</code>{" "}
                    <Chip>{contact.style_mode}</Chip>
                  </li>
                ))}
              </ul>
            )}
          </article>

          <article className="card">
            <h3>Bridge log</h3>
            {status.log_tail.length === 0 ? (
              <p>No output yet. The log shows exactly what the bridge prints, secrets redacted by the bridge.</p>
            ) : (
              <pre className="log">{status.log_tail.join("\n")}</pre>
            )}
          </article>

          <article className="card">
            <div className="card-head">
              <h3>BrowserOS neo (MCP)</h3>
              <Chip tone={browseros?.state === "connected" ? "ok" : "neutral"}>
                {browseros?.state === "connected" ? "Connected" : "Disconnected"}
              </Chip>
            </div>
            <p>{browseros?.detail || "BrowserOS neo MCP status not checked yet."}</p>
            {browseros?.url ? <p className="mono-sm">Endpoint: {browseros.url}</p> : null}
            {browseros?.allowed_tools?.length ? (
              <p className="mono-sm">Allowed tools (open/read only): {browseros.allowed_tools.join(", ")}</p>
            ) : null}
          </article>
        </>
      ) : null}
    </div>
  );
}
