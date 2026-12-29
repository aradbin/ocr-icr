import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ChangeEvent, type DragEvent, useEffect, useRef, useState } from "react";
import { ApiError, type Schemas } from "../api/client";
import { useApi } from "../api/context";
import { ErrorPanel } from "../app/pages";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { codeOf, dataOf } from "../supervision/query";

type Upload = Schemas["UploadOut"];
type Batch = Schemas["BatchDetail"];
type Pages = Schemas["PagesOut"];
type Hint = Schemas["FormHintOut"];

interface Item {
  key: number;
  file: File;
  state: "waiting" | "sending" | "sent" | "failed";
  upload?: Upload;
  problem?: string;
}

interface Row {
  key: string;
  name: string | undefined;
  /** Its place in the batch and its size, for a file whose name this page no longer knows. */
  number: number;
  upload?: Upload;
  item?: Item;
}

const POLL_MS = 3_000;
const RECENT_BATCHES = 10;
const RECENT = ["batches", "recent"] as const;
/** File names by upload, in memory only: the server never returns them (T06, ADR 0038), and the
 * browser stores no content (V14.3.3). They outlive a visit to another screen, not a refresh. */
const NAMES = ["batches", "names"] as const;

/** Nothing more will happen to the file or its pages without a person. */
function settled(upload: Upload): boolean {
  if (upload.status === "decoded") {
    return upload.pages.length > 0 && upload.pages.every((p) => p.outcome !== "processing");
  }
  return upload.status === "rejected" || upload.status === "failed";
}

function refused(row: Row): boolean {
  return (
    row.item?.state === "failed" ||
    row.upload?.status === "rejected" ||
    row.upload?.status === "failed" ||
    row.upload?.pages.some((p) => p.outcome === "refused") === true
  );
}

/**
 * Upload screen (Phase 1 plan §5.14): files into one batch, an optional form hint, and what became
 * of every file and page, from the moment it arrives. The server keeps the list, so a refresh loses
 * nothing but the names. File names travel in a header (ADR 0038), never the URL.
 */
export function UploadPage() {
  const api = useApi();
  const text = useText();
  const queries = useQueryClient();
  const [hints, setHints] = useState<Hint[]>([]);
  const [hint, setHint] = useState("");
  const [batchId, setBatchId] = useState<string | null>(null);
  const [closedId, setClosedId] = useState<string | null>(null);
  const [items, setItems] = useState<Item[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const counter = useRef(0);
  const queue = useRef<Item[]>([]);
  const sending = useRef(false);

  useEffect(() => {
    void api.GET("/api/v1/batches/forms").then(({ data }) => setHints(data ?? []));
  }, [api]);

  const recent = useQuery({
    queryKey: RECENT,
    queryFn: async () =>
      dataOf(await api.GET("/api/v1/batches", { params: { query: { limit: RECENT_BATCHES } } }))
        .items,
    refetchInterval: ({ state }) => {
      const known = new Map((state.data ?? []).flatMap((b) => b.uploads).map((u) => [u.id, u]));
      for (const { upload } of items) {
        if (upload && !known.has(upload.id)) {
          known.set(upload.id, upload);
        }
      }
      return [...known.values()].every(settled) ? false : POLL_MS;
    },
  });
  const names = useQuery<Record<string, string>>({
    queryKey: NAMES,
    queryFn: () => ({}),
    initialData: {},
    staleTime: Number.POSITIVE_INFINITY,
    gcTime: Number.POSITIVE_INFINITY,
  }).data;

  const batches = recent.data ?? [];
  // After a refresh, the newest batch goes on if it was not submitted yet.
  const [newest] = batches;
  const open =
    newest?.status === "open" && newest.uploads.length > 0 && newest.id !== closedId
      ? newest.id
      : null;
  const current = batchId ?? open;
  const submitted = current !== null && current === closedId;
  const batch = batches.find((b) => b.id === current);

  function update(key: number, change: Partial<Item>): void {
    setItems((all) => all.map((i) => (i.key === key ? { ...i, ...change } : i)));
  }

  async function create(): Promise<string> {
    const { id } = dataOf(
      await api.POST("/api/v1/batches", { body: { form_hint: hint === "" ? null : hint } }),
    );
    setBatchId(id);
    return id;
  }

  async function send(): Promise<void> {
    if (sending.current) {
      return; // the loop below takes the new files too
    }
    sending.current = true;
    let id = current;
    for (let item = queue.current.shift(); item !== undefined; item = queue.current.shift()) {
      const { key, file } = item;
      update(key, { state: "sending" });
      try {
        id ??= await create();
        const upload = dataOf(
          await api.POST("/api/v1/batches/{batch_id}/files", {
            params: {
              path: { batch_id: id },
              header: { "X-File-Name": encodeURIComponent(file.name) },
            },
            body: file,
            bodySerializer: (body) => body,
            headers: { "Content-Type": "application/octet-stream" },
          }),
        );
        queries.setQueryData<Record<string, string>>(NAMES, (all) => ({
          ...all,
          [upload.id]: file.name,
        }));
        update(key, { state: "sent", upload });
      } catch (caught) {
        update(key, { state: "failed", problem: codeOf(caught) });
      }
    }
    sending.current = false;
    void queries.invalidateQueries({ queryKey: RECENT });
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
    queue.current.push(...added);
    void send();
  }

  async function submit(): Promise<void> {
    if (current === null) {
      return;
    }
    const { error, response } = await api.POST("/api/v1/batches/{batch_id}/submit", {
      params: { path: { batch_id: current } },
    });
    if (!response.ok) {
      setProblem(ApiError.from(response, error).code);
      return;
    }
    setProblem(null);
    setBatchId(current);
    setClosedId(current);
    void queries.invalidateQueries({ queryKey: RECENT });
  }

  /** Leaves the submitted batch to the list of earlier uploads. */
  function startAnother(): void {
    setBatchId(null);
    setItems([]);
    setHint("");
  }

  const rows = currentRows(batch, items, names);
  const pending = rows.some((r) => r.upload && !settled(r.upload));
  const earlier = batches.filter((b) => b.id !== current && b.uploads.length > 0);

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
        value={batch?.form_hint ?? hint}
        disabled={current !== null}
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
        {submitted ? (
          <button type="button" className="button" onClick={startAnother}>
            <Text id="upload.another" />
          </button>
        ) : (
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
      {recent.isError && recent.data === undefined ? (
        <ErrorPanel error={recent.error} retry={() => void recent.refetch()} />
      ) : null}
      {rows.length > 0 ? <Files rows={rows} /> : null}
      {rows.length > 0 && !busy ? (
        <p className="muted" aria-live="polite">
          <Text
            id={
              pending
                ? "upload.processing"
                : rows.some(refused)
                  ? "upload.done.refused"
                  : "upload.done"
            }
          />
        </p>
      ) : null}
      {current !== null && !submitted ? (
        <>
          <p>
            <Text id="upload.submit.why" />
          </p>
          <button type="button" className="button" disabled={busy} onClick={() => void submit()}>
            <Text
              id="upload.submit"
              values={{ count: rows.filter((r) => r.item?.state !== "failed").length }}
            />
          </button>
        </>
      ) : null}
      {earlier.length > 0 ? (
        <section aria-labelledby="earlier-title">
          <h2 id="earlier-title">
            <Text id="upload.earlier" />
          </h2>
          {earlier.map((b) => (
            <div key={b.id}>
              <h3>
                <Text id="supervision.when" values={{ at: new Date(b.created_at) }} />
              </h3>
              <Files rows={currentRows(b, [], names)} />
            </div>
          ))}
        </section>
      ) : null}
      {[...rows, ...earlier.flatMap((b) => currentRows(b, [], names))].some(
        (r) => r.name === undefined,
      ) ? (
        <p className="muted">
          <Text id="upload.unnamed.why" />
        </p>
      ) : null}
    </section>
  );
}

/** The batch's files as the server lists them, then those it does not list yet (or never got). */
function currentRows(
  batch: Batch | undefined,
  items: Item[],
  names: Record<string, string>,
): Row[] {
  const listed = batch?.uploads ?? [];
  const known = new Set(listed.map((u) => u.id));
  return [
    ...listed.map((upload, index) => ({
      key: upload.id,
      name: names[upload.id],
      number: index + 1,
      upload,
    })),
    ...items
      .filter((i) => i.upload === undefined || !known.has(i.upload.id))
      .map((item) => ({
        key: item.upload?.id ?? `item-${item.key}`,
        name: item.file.name,
        number: 0,
        upload: item.upload,
        item,
      })),
  ];
}

function Files({ rows }: { rows: Row[] }) {
  return (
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
        {rows.map((row) => (
          <tr key={row.key}>
            <td>
              {row.name ?? (
                <Text
                  id="upload.unnamed"
                  values={{
                    number: row.number,
                    size: Math.max(0.1, (row.upload?.size ?? 0) / 1_048_576),
                  }}
                />
              )}
            </td>
            <td>
              <Status row={row} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Status({ row: { item, upload } }: { row: Row }) {
  if (upload === undefined) {
    if (item?.state === "failed") {
      return (
        <span className="refused">
          <Text
            id={messageId(`upload.problem.${item.problem ?? "other"}`, "upload.problem.other")}
          />
        </span>
      );
    }
    return (
      <Text id={item?.state === "sending" ? "upload.state.sending" : "upload.state.waiting"} />
    );
  }
  if (upload.status === "rejected" || upload.status === "failed") {
    return (
      <span className="refused">
        <Text
          id={messageId(`upload.refused.${upload.reason ?? "other"}`, "upload.refused.other")}
        />
      </span>
    );
  }
  if (upload.pages.length === 0) {
    return <Text id="upload.state.received" />;
  }
  return (
    <ul className="outcomes">
      {upload.pages.map((pages) => (
        <li key={`${pages.outcome}:${pages.reason}`} className={pages.outcome}>
          <Text id={PAGES[pages.outcome]} values={{ pages: pages.count }} />
          {pages.reason === null ? null : (
            <>
              {" "}
              <Text
                id={
                  pages.outcome === "accepted"
                    ? "upload.pages.bitonal"
                    : messageId(`reason.${pages.reason}`, "reason.page_failed")
                }
              />
            </>
          )}
        </li>
      ))}
    </ul>
  );
}

const PAGES = {
  processing: "upload.pages.processing",
  accepted: "upload.state.decoded",
  supervisor: "upload.pages.supervisor",
  refused: "upload.pages.refused",
  blank: "upload.pages.blank",
} as const satisfies Record<Pages["outcome"], string>;
