import { useEffect, useRef, useState } from "react";
import { ArrowUp, Paperclip, Square } from "lucide-react";
import { useApp } from "../store/appStore";

interface Props {
  models: { model_id: string; display_name?: string; status: string }[];
  activeModel: string;
}

export function Composer({ models, activeModel }: Props) {
  const send = useApp((s) => s.send);
  const stop = useApp((s) => s.stop);
  const streaming = useApp((s) => s.streaming);
  const [text, setText] = useState("");
  const [model, setModel] = useState<string>("");
  const [attachment, setAttachment] = useState<string | null>(null);
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (activeModel && activeModel !== "unavailable" && !model) setModel(activeModel);
  }, [activeModel, model]);

  useEffect(() => {
    const element = areaRef.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 220)}px`;
  }, [text]);

  const submit = () => {
    if (!text.trim() || streaming) return;
    const payload = attachment ? `${text}\n\n[Attached file: ${attachment}]` : text;
    setText("");
    setAttachment(null);
    if (areaRef.current) areaRef.current.style.height = "auto";
    void send(payload, model || null);
  };

  const pickFile = () => fileRef.current?.click();

  return (
    <div className="composer-wrap">
      <form
        className="composer"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        <label className="sr-only" htmlFor="sage-composer">
          Message SAGE
        </label>
        <textarea
          id="sage-composer"
          ref={areaRef}
          value={text}
          rows={1}
          placeholder="Ask SAGE to explain, plan or run something on this machine…"
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              submit();
            }
          }}
          disabled={streaming}
        />
        {attachment ? (
          <div style={{ padding: "0 16px 6px" }}>
            <span className="chip" data-tone="accent">
              {attachment}
              <button
                type="button"
                className="icon-btn"
                style={{ width: 18, height: 18 }}
                onClick={() => setAttachment(null)}
                aria-label="Remove attachment"
              >
                ×
              </button>
            </span>
          </div>
        ) : null}
        <div className="composer-bar">
          <input
            ref={fileRef}
            type="file"
            hidden
            onChange={(event) => setAttachment(event.target.files?.[0]?.name ?? null)}
          />
          <button
            type="button"
            className="icon-btn"
            onClick={pickFile}
            aria-label="Attach a file name to the message"
            title="Attach a file"
          >
            <Paperclip size={15} aria-hidden="true" />
          </button>
          <label className="sr-only" htmlFor="sage-model">
            Model
          </label>
          <select
            id="sage-model"
            className="select-plain"
            value={model}
            onChange={(event) => setModel(event.target.value)}
          >
            {models.length === 0 ? <option value="">no models detected</option> : null}
            {models.map((entry) => (
              <option key={entry.model_id} value={entry.model_id}>
                {entry.display_name || entry.model_id}
                {entry.status !== "READY" ? " (unavailable)" : ""}
              </option>
            ))}
          </select>
          <span className="composer-hint" aria-hidden="true">
            <kbd>Enter</kbd> send
            <kbd>Shift</kbd>+<kbd>Enter</kbd> newline
          </span>
          {streaming ? (
            <button type="button" className="icon-btn" onClick={() => void stop()} aria-label="Stop generating">
              <Square size={14} aria-hidden="true" />
            </button>
          ) : null}
          <button
            type="submit"
            className="send-btn"
            disabled={!text.trim() || streaming}
            aria-label="Send message"
          >
            <ArrowUp size={17} aria-hidden="true" />
          </button>
        </div>
      </form>
    </div>
  );
}
