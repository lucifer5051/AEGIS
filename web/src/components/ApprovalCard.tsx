import { Check, ShieldQuestion, X } from "lucide-react";
import { useState } from "react";
import { api, type Approval } from "../lib/api";

interface Props {
  approval: Approval;
  onDecided: () => void | Promise<void>;
  rejectionNote?: string;
  showTask?: boolean;
}

function formatArgument(value: unknown): string {
  if (typeof value === "string") return value;
  return JSON.stringify(value, null, 2);
}

/**
 * What the user is approving, taken from the validated tool call: action,
 * tool, exact target, redacted arguments, risk and reversibility.
 */
export function ApprovalCard({ approval, onDecided, rejectionNote, showTask = false }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const decide = async (approve: boolean) => {
    setBusy(true);
    setError(null);
    try {
      if (approve) await api.approve(approval.request_id);
      else await api.reject(approval.request_id, rejectionNote || "Rejected by the user");
      await onDecided();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  const args = approval.parameters ?? {};
  const argEntries = Object.entries(args);
  const reversible = approval.reversible === true;
  const hasDetails = approval.details_available !== false;
  // Desktop control actions carry the exact window and control they touch.
  const command = (args.command ?? null) as Record<string, unknown> | null;
  const target = (command?.target ?? null) as Record<string, unknown> | null;
  const desktopWindow = typeof target?.title === "string" ? target.title : null;
  const desktopControl =
    typeof target?.name === "string" && target.name
      ? target.name
      : typeof target?.automation_id === "string" && target.automation_id
        ? `automation_id ${target.automation_id}`
        : typeof target?.control_index === "number"
          ? `control #${target.control_index}`
          : null;

  return (
    <div className="approval" data-available={hasDetails ? "true" : "false"}>
      <h3>
        <ShieldQuestion size={14} aria-hidden="true" style={{ verticalAlign: "-2px", marginRight: 6 }} />
        {approval.action || approval.action_name || "A restricted action is waiting"}
      </h3>

      <dl className="approval-facts">
        <dt>Tool</dt>
        <dd className="mono-sm">{approval.tool_name || "not recorded"}</dd>
        <dt>Target</dt>
        <dd className="mono-sm">{approval.target || approval.target_resource || "—"}</dd>
        <dt>Risk</dt>
        <dd>{approval.risk_level || "unknown"}</dd>
        {desktopWindow ? (
          <>
            <dt>Window</dt>
            <dd className="mono-sm">{desktopWindow}</dd>
          </>
        ) : null}
        {desktopControl ? (
          <>
            <dt>Control</dt>
            <dd className="mono-sm">{desktopControl}</dd>
          </>
        ) : null}
        {showTask && approval.task_id ? (
          <>
            <dt>Task</dt>
            <dd className="mono-sm">{approval.task_id}</dd>
          </>
        ) : null}
      </dl>

      {argEntries.length ? (
        <div className="approval-args">
          <span className="approval-label">Arguments (secrets redacted)</span>
          <dl className="approval-facts">
            {argEntries.map(([key, value]) => (
              <div key={key} style={{ display: "contents" }}>
                <dt className="mono-sm">{key}</dt>
                <dd className="mono-sm">{formatArgument(value)}</dd>
              </div>
            ))}
          </dl>
        </div>
      ) : (
        <p className="approval-note">This action takes no arguments.</p>
      )}

      <p className="approval-note">
        <strong>{reversible ? "Can be undone." : "Cannot be undone."}</strong> {approval.undo || ""}
      </p>

      {!hasDetails ? (
        <p className="approval-note approval-warn">
          The original step details are no longer stored. Approving runs whatever the Trust Core record holds
          ({approval.parameters_summary || approval.action_name || "no summary"}), and SAGE cannot describe it further.
        </p>
      ) : null}

      {error ? (
        <p className="approval-note approval-warn" role="alert">
          {error}
        </p>
      ) : null}

      <div className="approval-actions">
        <button
          type="button"
          className="btn btn-primary btn-sm"
          disabled={busy}
          onClick={() => void decide(true)}
        >
          <Check size={12} aria-hidden="true" /> Approve and run
        </button>
        <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void decide(false)}>
          <X size={12} aria-hidden="true" /> Reject
        </button>
      </div>
    </div>
  );
}
