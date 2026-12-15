import { useState } from "react";
import { Download, FolderOpen } from "lucide-react";
import { useResource, formatBytes, formatWhen } from "../lib/useResource";
import { api, TOKEN } from "../lib/api";
import { DataTable, ErrorState, Loading, ViewHead } from "../components/ui";

export function ArtifactsView() {
  const artifacts = useResource(() => api.artifacts(), []);
  const [notice, setNotice] = useState<string | null>(null);

  const reveal = async (name: string) => {
    setNotice(null);
    try {
      await api.revealArtifact(name);
      setNotice(`Opened ${name} on the desktop.`);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : String(error));
    }
  };

  const rows = (artifacts.data?.artifacts ?? []).map((item) => ({
    name: (
      <span style={{ display: "flex", flexDirection: "column", gap: 2 }}>
        <strong style={{ fontWeight: 500 }}>{item.name}</strong>
        <span className="mono-sm">{item.relative_path}</span>
      </span>
    ),
    type: item.type.toUpperCase(),
    size: formatBytes(item.size_bytes),
    when: formatWhen(item.modified_at),
    actions: (
      <div className="row-actions">
        <a
          className="btn btn-sm"
          href={`/api/artifacts/download?name=${encodeURIComponent(item.relative_path)}&token=${encodeURIComponent(TOKEN)}`}
          download={item.name}
        >
          <Download size={12} aria-hidden="true" /> Download
        </a>
        <button type="button" className="btn btn-sm" onClick={() => void reveal(item.relative_path)}>
          <FolderOpen size={12} aria-hidden="true" /> Open
        </button>
      </div>
    ),
  }));

  return (
    <div className="view-inner">
      <ViewHead eyebrow="What SAGE produced" title="Artifacts">
        Real files in the SAGE artifacts folder. Anything a task writes lands here, so this list is evidence, not a
        placeholder.
      </ViewHead>

      {notice ? (
        <p role="status" style={{ fontSize: "var(--fs-sm)", color: "var(--muted)" }}>
          {notice}
        </p>
      ) : null}

      {artifacts.loading ? <Loading /> : null}
      {artifacts.error ? <ErrorState message={artifacts.error} onRetry={artifacts.reload} /> : null}

      {artifacts.data ? (
        <>
          <p className="mono-sm">{artifacts.data.root}</p>
          <DataTable
            columns={[
              { key: "name", label: "File" },
              { key: "type", label: "Type" },
              { key: "size", label: "Size", align: "right" },
              { key: "when", label: "Created" },
              { key: "actions", label: "", align: "right" },
            ]}
            rows={rows}
            empty="No artifacts yet. Ask SAGE to create a document and it will appear here."
          />
        </>
      ) : null}
    </div>
  );
}
