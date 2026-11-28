import { type ChangeEvent, type DragEvent, useEffect, useRef, useState } from "react";
import { ApiError, type Schemas } from "../api/client";
import { useApi } from "../api/context";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";

type Upload = Schemas["UploadOut"];
type Hint = Schemas["FormHintOut"];

interface Item {
  key: number;
  file: File;
  state: "waiting" | "sending" | "sent" | "failed";
  upload?: Upload;
  problem?: string;
}

const POLL_MS = 3_000;
const SETTLED = new Set(["decoded", "rejected", "failed"]);

/**
 * Upload screen (Phase 1 plan §5.14): files into one batch, an optional form hint, per-file status
 * until every page is accounted for. File names travel in a header (ADR 0038), never the URL.
 */
export function UploadPage() {
  const api = useApi();
  const text = useText();
  const [hints, setHints] = useState<Hint[]>([]);
  const [hint, setHint] = useState("");
  const [batchId, setBatchId] = useState<string | null>(null);
  const [items, setItems] = useState<Item[]>([]);
  const [submitted, setSubmitted] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const counter = useRef(0);
  const sending = useRef(false);

  useEffect(() => {
    void api.GET("/api/v1/batches/forms").then(({ data }) => setHints(data ?? []));
  }, [api]);

  function update(key: number, change: Partial<Item>): void {
    setItems((all) => all.map((i) => (i.key === key ? { ...i, ...change } : i)));
  }

  async function batch(): Promise<string> {
    if (batchId !== null) {
      return batchId;
    }
    const { data, error, response } = await api.POST("/api/v1/batches", {
      body: { form_hint: hint === "" ? null : hint },
    });
    if (data === undefined) {
      throw ApiError.from(response, error);
    }
    setBatchId(data.id);
    return data.id;
  }

  async function send(queue: Item[]): Promise<void> {
    if (sending.current) {
      return;
    }
    sending.current = true;
    try {
      const id = await batch();
      for (const item of queue) {
        update(item.key, { state: "sending" });
        const { data, error, response } = await api.POST("/api/v1/batches/{batch_id}/files", {
          params: {
            path: { batch_id: id },
            header: { "X-File-Name": encodeURIComponent(item.file.name) },
          },
          body: item.file,
          bodySerializer: (body) => body,
          headers: { "Content-Type": "application/octet-stream" },
        });
        if (data === undefined) {
          update(item.key, { state: "failed", problem: ApiError.from(response, error).code });
        } else {
          update(item.key, { state: "sent", upload: data });
        }
      }
    } catch (caught) {
      setProblem(caught instanceof ApiError ? caught.code : "other");
    } finally {
      sending.current = false;
    }
  }

  function add(files: FileList | null): void {
    if (files === null || files.length === 0 || submitted) {
      return;
    }
    const added = [...files].map((file) => ({
      key: counter.current++,
      file,
      state: "waiting" as const,
    }));
    setItems((all) => [...all, ...added]);
    void send(added);
  }

  async function submit(): Promise<void> {
    if (batchId === null) {
      return;
    }
    const { error, response } = await api.POST("/api/v1/batches/{batch_id}/submit", {
      params: { path: { batch_id: batchId } },
    });
    if (!response.ok) {
      setProblem(ApiError.from(response, error).code);
      return;
    }
    setSubmitted(true);
  }

  const pending = items.some((i) => i.upload && !SETTLED.has(i.upload.status));
  useEffect(() => {
    if (!submitted || batchId === null || !pending) {
      return;
    }
    const timer = window.setInterval(async () => {
      const { data } = await api.GET("/api/v1/batches/{batch_id}", {
        params: { path: { batch_id: batchId } },
      });
      if (data === undefined) {
        return;
      }
      const byId = new Map(data.uploads.map((u) => [u.id, u]));
      setItems((all) =>
        all.map((i) =>
          i.upload && byId.has(i.upload.id) ? { ...i, upload: byId.get(i.upload.id) } : i,
        ),
      );
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [api, batchId, submitted, pending]);

  function onDrop(event: DragEvent<HTMLElement>): void {
    event.preventDefault();
    add(event.dataTransfer.files);
  }

  const busy = items.some((i) => i.state === "waiting" || i.state === "sending");
  return (
    <section className="upload">
      <h1>
        <Text id="upload.title" />
      </h1>
      <label className="field-label" htmlFor="form-hint">
        <Text id="upload.hint" />
      </label>
      <select
        id="form-hint"
        value={hint}
        disabled={batchId !== null}
        onChange={(event) => setHint(event.target.value)}
      >
        <option value="">{text("upload.hint.none")}</option>
        {hints.map((h) => (
          <option key={`${h.form_id}@${h.version}`} value={h.form_id}>
            {h.title}
          </option>
        ))}
      </select>
      {/* biome-ignore lint/a11y/noStaticElementInteractions: drop target; the file button is the keyboard path */}
      <div
        className={submitted ? "dropzone closed" : "dropzone"}
        onDragOver={(event) => event.preventDefault()}
        onDrop={onDrop}
      >
        <p>
          <Text id={submitted ? "upload.closed" : "upload.drop"} />
        </p>
        {submitted ? null : (
          <label className="button">
            <Text id="upload.choose" />
            <input
              className="sr-only"
              type="file"
              multiple
              accept="application/pdf,image/png,image/jpeg,image/tiff"
              onChange={(event: ChangeEvent<HTMLInputElement>) => {
                add(event.target.files);
                event.target.value = "";
              }}
            />
          </label>
        )}
      </div>
      {problem !== null ? (
        <p className="notice" role="alert">
          <Text id={messageId(`upload.problem.${problem}`, "upload.problem.other")} />
        </p>
      ) : null}
      {items.length > 0 ? (
        <table className="files">
          <thead>
            <tr>
              <th>
                <Text id="upload.file" />
              </th>
              <th>
                <Text id="upload.status" />
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.key}>
                <td>{item.file.name}</td>
                <td>
                  <ItemStatus item={item} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {batchId !== null && !submitted ? (
        <button type="button" className="button" disabled={busy} onClick={() => void submit()}>
          <Text id="upload.submit" values={{ count: items.length }} />
        </button>
      ) : null}
      {submitted ? (
        <p className="muted" aria-live="polite">
          <Text id={pending ? "upload.processing" : "upload.done"} />
        </p>
      ) : null}
    </section>
  );
}

function ItemStatus({ item }: { item: Item }) {
  if (item.state === "waiting" || item.state === "sending") {
    return <Text id={item.state === "waiting" ? "upload.state.waiting" : "upload.state.sending"} />;
  }
  if (item.state === "failed" || item.upload === undefined) {
    return (
      <Text id={messageId(`upload.problem.${item.problem ?? "other"}`, "upload.problem.other")} />
    );
  }
  const upload = item.upload;
  if (upload.status === "rejected" || upload.status === "failed") {
    return (
      <Text id={messageId(`upload.refused.${upload.reason ?? "other"}`, "upload.refused.other")} />
    );
  }
  if (upload.status === "decoded") {
    return <Text id="upload.state.decoded" values={{ pages: upload.page_count ?? 0 }} />;
  }
  return <Text id="upload.state.received" />;
}
