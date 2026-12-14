import { memo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import { Check, Copy } from "lucide-react";
import { api } from "../lib/api";

function CodeBlock({ children, className }: { children?: React.ReactNode; className?: string }) {
  const [copied, setCopied] = useState(false);
  const language = /language-(\w+)/.exec(className || "")?.[1] ?? "text";
  const text = extractText(children);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="code-block">
      <div className="code-head">
        <span>{language}</span>
        <button type="button" className="btn btn-sm btn-ghost" onClick={copy} aria-label="Copy code">
          {copied ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre>
        <code className={className}>{children}</code>
      </pre>
    </div>
  );
}

function extractText(node: React.ReactNode): string {
  if (node == null) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractText).join("");
  if (typeof node === "object" && "props" in (node as object)) {
    return extractText((node as { props?: { children?: React.ReactNode } }).props?.children);
  }
  return "";
}

export interface GeneratedFile {
  status?: string;
  name: string;
  path?: string;
  type?: string;
  size_bytes?: number;
  verified?: boolean;
  download_url?: string;
  error?: string;
}

/** Chat card for a file SAGE generated: name, type, Download and Open. */
export function FileCard({ file }: { file: GeneratedFile }) {
  const reveal = () => {
    void api.revealArtifact(file.name).catch(() => {
      window.alert(`Could not open ${file.name}. The backend may be stopped.`);
    });
  };
  const href = file.download_url || `/api/artifacts/download?name=${encodeURIComponent(file.name)}`;
  return (
    <div className="file-card" data-tone={file.error ? "error" : "ok"}>
      <div className="file-card-main">
        <strong>{file.name}</strong>
        <span className="file-card-meta">
          {file.type ? `${file.type.toUpperCase()} · ` : ""}
          {typeof file.size_bytes === "number" ? `${(file.size_bytes / 1024).toFixed(1)} KB · ` : ""}
          {file.error ? file.error : "Saved and verified"}
        </span>
      </div>
      <div className="file-card-actions">
        <a className="btn btn-sm btn-primary" href={href} download={file.name}>
          Download
        </a>
        <button type="button" className="btn btn-sm" onClick={reveal}>
          Open
        </button>
      </div>
    </div>
  );
}

const FILE_CARD_RE = /```generate-file\s*\n([\s\S]*?)```/g;

/** Renders ```generate-file json fences as cards; other fences stay code. */
function withFileCards(text: string): { before: string; cards: GeneratedFile[] } {
  const cards: GeneratedFile[] = [];
  const before = text.replace(FILE_CARD_RE, (_m, body: string) => {
    try {
      const parsed = JSON.parse(body) as GeneratedFile & { files?: GeneratedFile[] };
      const list = Array.isArray(parsed.files) ? parsed.files : [parsed];
      for (const f of list) if (f && f.name) cards.push(f);
      return "";
    } catch {
      return _m;
    }
  });
  return { before, cards };
}

/** Assistant output: markdown, GFM tables, highlighted code, copy buttons,
 * plus ```generate-file cards with Download / Open. */
export const Markdown = memo(function Markdown({ text }: { text: string }) {
  const { before, cards } = withFileCards(text);
  return (
    <>
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      rehypePlugins={[[rehypeHighlight, { detect: true, ignoreMissing: true }]]}
      components={{
        pre: ({ children }) => <>{children}</>,
        code: (props) => {
          const { className, children, ...rest } = props as {
            className?: string;
            children?: React.ReactNode;
          };
          const isBlock = Boolean(className && className.includes("language-"));
          if (!isBlock) {
            return (
              <code className={className} {...rest}>
                {children}
              </code>
            );
          }
          return <CodeBlock className={className}>{children}</CodeBlock>;
        },
        a: ({ href, children }) => (
          <a href={href} target="_blank" rel="noreferrer noopener">
            {children}
          </a>
        ),
      }}
    >
      {before}
    </ReactMarkdown>
    {cards.map((f) => (
      <FileCard key={`${f.name}-${f.path ?? ""}`} file={f} />
    ))}
    </>
  );
});
