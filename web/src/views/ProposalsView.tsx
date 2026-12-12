import { useState } from "react";
import { Check, ShieldQuestion, X } from "lucide-react";
import { useResource, formatWhen } from "../lib/useResource";
import { api } from "../lib/api";
import { Chip, EmptyState, ErrorState, Loading, ViewHead } from "../components/ui";

export function ProposalsView() {
  const approvals = useResource(() => api.approvals(), []);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const decide = async (id: string, approve: boolean) => {
    setBusy(id);
    setNotice(null);
    try {
      if (approve) await api.approve(id);
      else await api.reject(id, "Rejected from the Proposals view");
      setNotice(approve ? "Approved — SAGE may resume the step." : "Rejected — the step will not run.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(null);
      approvals.reload();
    }
  };

  const list = approvals.data?.approvals ?? [];

  return (
    <div className="view-inner">
      <ViewHead eyebrow="Waiting on you" title="Proposals">
        Permission-gated actions. Trust Core created these requests; approving here is the only way the step may
        proceed, and the decision is recorded in the audit trail.
      </ViewHead>

      {notice ? (
        <p role="status" style={{ fontSize: "var(--fs-sm)", color: "var(--muted)" }}>
          {notice}
        </p>
      ) : null}

      {approvals.loading ? <Loading label="Reading the approval store…" /> : null}
      {approvals.error ? <ErrorState message={approvals.error} onRetry={approvals.reload} /> : null}

      {!approvals.loading && !approvals.error && list.length === 0 ? (
        <EmptyState title="Nothing is waiting for approval">
          When a plan needs a restricted tool, the step stops here until you decide. Nothing runs silently in the
          background.
        </EmptyState>
      ) : null}

      <div style={{ display: "grid", gap: 8 }}>
        {list.map((approval) => (
          <div className="approval" key={approval.request_id}>
            <h3>
              <ShieldQuestion size={15} aria-hidden="true" style={{ verticalAlign: "-2px", marginRight: 6 }} />
              {approval.tool_name || approval.action || "Restricted action"}
            </h3>
            <p style={{ fontSize: "var(--fs-sm)" }}>{approval.rationale || "No rationale supplied by the planner."}</p>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <Chip tone="warn">risk {approval.risk_level || "unknown"}</Chip>
              {approval.task_id ? <Chip>task {approval.task_id}</Chip> : null}
              {approval.step_id ? <Chip>step {approval.step_id}</Chip> : null}
              {approval.created_at ? <Chip>{formatWhen(approval.created_at)}</Chip> : null}
            </div>
            {approval.parameters ? (
              <pre
                style={{
                  margin: 0,
                  fontSize: "var(--fs-xs)",
                  background: "var(--bg-sunken)",
                  borderRadius: "var(--r-sm)",
                  padding: "var(--s-2)",
                  maxHeight: 160,
                  overflow: "auto",
                }}
              >
                {JSON.stringify(approval.parameters, null, 2)}
              </pre>
            ) : null}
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
                <X size={12} aria-hidden="true" /> Reject
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
