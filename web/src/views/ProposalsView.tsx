import { useState } from "react";
import { useResource } from "../lib/useResource";
import { api } from "../lib/api";
import { ApprovalCard } from "../components/ApprovalCard";
import { EmptyState, ErrorState, Loading, ViewHead } from "../components/ui";

export function ProposalsView() {
  const approvals = useResource(() => api.approvals(), []);
  const [notice, setNotice] = useState<string | null>(null);

  const list = approvals.data?.approvals ?? [];

  return (
    <div className="view-inner">
      <ViewHead eyebrow="Waiting on you" title="Proposals">
        Permission-gated actions. Trust Core created these requests; approving here is the only way the step may
        proceed, and the decision is recorded in the audit trail. Everything shown below comes from the validated
        tool call, not from the model's description of it.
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
          <ApprovalCard
            key={approval.request_id}
            approval={approval}
            showTask
            rejectionNote="Rejected from the Proposals view"
            onDecided={() => {
              setNotice("Decision recorded. An approved step resumes; a rejected one does not run.");
              approvals.reload();
            }}
          />
        ))}
      </div>
    </div>
  );
}
