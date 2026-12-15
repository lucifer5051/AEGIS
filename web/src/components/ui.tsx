import type { ReactNode } from "react";
import { AlertTriangle, Inbox, Loader2, RefreshCw } from "lucide-react";

export function Chip({
  children,
  tone = "neutral",
  title,
}: {
  children: ReactNode;
  tone?: "neutral" | "ok" | "warn" | "error" | "accent";
  title?: string;
}) {
  return (
    <span className="chip" data-tone={tone === "neutral" ? undefined : tone} title={title}>
      {children}
    </span>
  );
}

export function Card({ children }: { children: ReactNode }) {
  return <article className="card">{children}</article>;
}

export function ViewHead({
  eyebrow,
  title,
  children,
}: {
  eyebrow: string;
  title: string;
  children?: ReactNode;
}) {
  return (
    <header className="view-head">
      <span className="view-eyebrow">{eyebrow}</span>
      <h2>{title}</h2>
      {children ? <p>{children}</p> : null}
    </header>
  );
}

export function Loading({ label = "Loading from the SAGE backend…" }: { label?: string }) {
  return (
    <div className="state" role="status" aria-live="polite">
      <span className="thinking">
        <Loader2 size={14} className="spin" aria-hidden="true" />
        {label}
      </span>
      <div style={{ width: "100%" }}>
        <div className="skeleton skeleton-row" />
        <div className="skeleton skeleton-row" />
        <div className="skeleton skeleton-row" />
      </div>
    </div>
  );
}

export function SkeletonCards({ count = 3 }: { count?: number }) {
  return (
    <div className="grid-cards" aria-hidden="true">
      {Array.from({ length: count }).map((_, index) => (
        <div key={index} className="skeleton skeleton-card" />
      ))}
    </div>
  );
}

export function EmptyState({
  title,
  children,
  action,
}: {
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="state">
      <Inbox size={18} aria-hidden="true" />
      <h3>{title}</h3>
      {children ? <p>{children}</p> : null}
      {action ? <div className="state-actions">{action}</div> : null}
    </div>
  );
}

export function ErrorState({
  message,
  onRetry,
  title,
}: {
  message: string;
  onRetry?: () => void;
  title?: string;
}) {
  return (
    <div className="state" data-tone="error" role="alert">
      <AlertTriangle size={18} aria-hidden="true" />
      <h3>{title || "The backend did not answer"}</h3>
      <p>{message}</p>
      {onRetry ? (
        <div className="state-actions">
          <button type="button" className="btn btn-sm" onClick={onRetry}>
            <RefreshCw size={13} aria-hidden="true" /> Try again
          </button>
        </div>
      ) : null}
    </div>
  );
}

export function DataTable({
  columns,
  rows,
  empty,
}: {
  columns: { key: string; label: string; align?: "right" }[];
  rows: Record<string, ReactNode>[];
  empty?: string;
}) {
  if (!rows.length) {
    return <EmptyState title={empty || "Nothing recorded yet"} />;
  }
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          <tr>
            {columns.map((column) => (
              <th key={column.key} style={column.align === "right" ? { textAlign: "right" } : undefined}>
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index}>
              {columns.map((column) => (
                <td key={column.key} style={column.align === "right" ? { textAlign: "right" } : undefined}>
                  {row[column.key] ?? "—"}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
