import { X } from "lucide-react";
import { useApp } from "../store/appStore";
import { ApprovalCard } from "./ApprovalCard";
import { formatClock } from "../lib/useResource";

/** Contextual task inspector: live activity and pending approvals only. */
export function Inspector() {
  const activity = useApp((s) => s.activity);
  const approvals = useApp((s) => s.approvals);
  const refreshApprovals = useApp((s) => s.refreshApprovals);
  const toggleInspector = useApp((s) => s.toggleInspector);
  const streaming = useApp((s) => s.streaming);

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
          <ApprovalCard
            key={approval.request_id}
            approval={approval}
            rejectionNote="Rejected from the inspector"
            onDecided={() => void refreshApprovals()}
          />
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
