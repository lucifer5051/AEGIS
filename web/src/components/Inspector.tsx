import { Check, ShieldQuestion, X } from "lucide-react";
import { useState } from "react";
import { useApp } from "../store/appStore";
import { api } from "../lib/api";
import { formatClock } from "../lib/useResource";

/** Contextual task inspector: live activity and pending approvals only. */
export function Inspector() {
  const activity = useApp((s) => s.activity);
  const approvals = useApp((s) => s.approvals);
  const refreshApprovals = useApp((s) => s.refreshApprovals);
  const toggleInspector = useApp((s) => s.toggleInspector);
  const streaming = useApp((s) => s.streaming);
  const [busy, setBusy] = useState<string | null>(null);

  const decide = async (id: string, approve: boolean) => {
    setBusy(id);
    try {
      if (approve) await api.approve(id);
      else await api.reject(id, "Rejected from the inspector");
    } finally {
      setBusy(null);
      await refreshApprovals();
    }
  };

  return (
    <aside className="inspector" aria-label="Activity inspector">
      <div className="inspector-head">
        <h2>Activity</h2>
        <button type="button" className="icon-btn" onClick={toggleInspector} aria-label="Hide inspector">
          <X size={15} aria-hidden="true" />
        </button>
      </div>
      <div className="inspector-body">
        {approvals.length === 0 && activity.length === 0 && !streaming ? (
          <p style={{ color: "var(--muted)", fontSize: "var(--fs-sm)" }}>
            Nothing is running. This panel appears with plan steps, tool calls and approvals as SAGE works — it is
            never shown empty while you read.
          </p>
        ) : null}

        {approvals.map((approval) => (
          <div className="approval" key={approval.request_id}>
            <h3>
              <ShieldQuestion size={14} aria-hidden="true" style={{ verticalAlign: "-2px", marginRight: 6 }} />
              {approval.tool_name || approval.action || "Approval needed"}
            </h3>
            <p style={{ fontSize: "var(--fs-sm)" }}>{approval.rationale || "Permission-gated step."}</p>
            <div className="approval-actions">
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={busy === approval.request_id}
                onClick={() => void decide(approval.request_id, true)}
              >
                <Check size={12} aria-hidden="true" /> Approve
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy === approval.request_id}
                onClick={() => void decide(approval.request_id, false)}
              >
                Reject
              </button>
            </div>
          </div>
        ))}

        {activity.length === 0 && (approvals.length > 0 || streaming) ? (
          <p style={{ color: "var(--muted)", fontSize: "var(--fs-sm)" }}>
            {streaming ? "Waiting for the first execution event…" : "No execution events recorded."}
          </p>
        ) : null}

        {activity.map((event, index) => (
          <div className="activity-item" key={`${event.event_type}-${index}`} data-state={event.status || "info"}>
            <span className="activity-time">
              {formatClock(event.timestamp)} · {event.component || "sage"}
            </span>
            <span>{event.message || event.event_type}</span>
            <span className="mono-sm">{event.event_type}</span>
          </div>
        ))}
      </div>
    </aside>
  );
}
