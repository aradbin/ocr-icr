import { useQuery, useQueryClient } from "@tanstack/react-query";
import { UploadIcon } from "lucide-react";
import {
  type ChangeEvent,
  type DragEvent,
  type ReactNode,
  useEffect,
  useRef,
  useState,
} from "react";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FieldLabel } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ApiError, type Schemas } from "../api/client";
import { useApi } from "../api/context";
import { ErrorPanel } from "../app/pages";
import { Choose, Notice, PageBody, PageTitle, When } from "../app/parts";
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
  const [over, setOver] = useState(false);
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
    setOver(false);
    add(event.dataTransfer.files);
  }

  const busy = items.some((i) => i.state === "waiting" || i.state === "sending");
  const failed = rows.filter((r) => r.item?.state === "failed").length;
  const unnamed = [...rows, ...earlier.flatMap((b) => currentRows(b, [], names))].some(
    (r) => r.name === undefined,
  );
  return (
    <PageBody>
      <PageTitle title={<Text id="upload.title" />}>
        <Text id="upload.submit.why" />
      </PageTitle>
      <Card>
        <CardContent className="flex flex-col gap-4">
          <Field className="max-w-md">
            <FieldLabel htmlFor="form-hint">
              <Text id="upload.hint" />
            </FieldLabel>
            <Choose
              id="form-hint"
              value={batch?.form_hint ?? hint}
              placeholder={text("upload.hint.none")}
              disabled={current !== null}
              choices={[
                { value: "", label: text("upload.hint.none") },
                ...hints.map((h) => ({ value: h.form_id, label: h.title })),
              ]}
              onChange={setHint}
            />
          </Field>
          {/* biome-ignore lint/a11y/noStaticElementInteractions: drop target; the file button is the keyboard path */}
          <div
            className={`flex flex-col items-center gap-3 rounded-xl border border-dashed p-8 text-center transition-colors ${over ? "border-ring bg-muted" : "bg-muted/30"}`}
            onDragOver={(event) => {
              event.preventDefault();
              setOver(!submitted);
            }}
            onDragLeave={() => setOver(false)}
            onDrop={onDrop}
          >
            <span className="flex size-9 items-center justify-center rounded-lg bg-muted">
              <UploadIcon className="size-4" />
            </span>
            <p className="text-sm text-muted-foreground">
              <Text id={submitted ? "upload.closed" : "upload.drop"} />
            </p>
            {submitted ? (
              <Button onClick={startAnother}>
                <Text id="upload.another" />
              </Button>
            ) : (
              <label
                className={buttonVariants({
                  className:
                    "cursor-pointer has-focus-visible:border-ring has-focus-visible:ring-3 has-focus-visible:ring-ring/50",
                })}
              >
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
            <Notice>
              <Text id={messageId(`upload.problem.${problem}`, "upload.problem.other")} />
            </Notice>
          ) : null}
          {recent.isError && recent.data === undefined ? (
            <ErrorPanel error={recent.error} retry={() => void recent.refetch()} />
          ) : null}
          {rows.length > 0 ? <Files rows={rows} /> : null}
          {rows.length > 0 && !busy ? (
            <p className="flex items-center gap-2 text-sm text-muted-foreground" aria-live="polite">
              {pending ? <Spinner aria-hidden="true" /> : null}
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
            <Button className="w-fit" disabled={busy} onClick={() => void submit()}>
              <Text id="upload.submit" values={{ count: rows.length - failed }} />
            </Button>
          ) : null}
        </CardContent>
      </Card>
      {earlier.length > 0 ? (
        <Card>
          <CardHeader>
            <h2>
              <CardTitle>
                <Text id="upload.earlier" />
              </CardTitle>
            </h2>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {earlier.map((b) => (
              <div key={b.id}>
                <h3 className="text-xs font-medium text-muted-foreground">
                  <When at={b.created_at} />
                </h3>
                <Files rows={currentRows(b, [], names)} />
              </div>
            ))}
          </CardContent>
        </Card>
      ) : null}
      {unnamed ? (
        <p className="text-xs text-muted-foreground">
          <Text id="upload.unnamed.why" />
        </p>
      ) : null}
    </PageBody>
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
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead className="w-2/5">
            <Text id="upload.file" />
          </TableHead>
          <TableHead>
            <Text id="upload.status" />
          </TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((row) => (
          <TableRow key={row.key}>
            <TableCell className="align-top font-medium break-words whitespace-normal">
              {row.name ?? (
                <Text
                  id="upload.unnamed"
                  values={{
                    number: row.number,
                    size: Math.max(0.1, (row.upload?.size ?? 0) / 1_048_576),
                  }}
                />
              )}
            </TableCell>
            <TableCell className="whitespace-normal">
              <Status row={row} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

type Tone = "blue" | "green" | "amber" | "red" | "gray";
const DOTS: Readonly<Record<Tone, string>> = {
  blue: "bg-blue-500",
  green: "bg-green-600",
  amber: "bg-amber-500",
  red: "bg-red-600",
  gray: "bg-muted-foreground",
};

/** An outcome and its reason: a coloured dot, and words that wrap on a phone. */
function Outcome({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <div className="flex items-start gap-2">
      <span className={`mt-1.5 size-2 shrink-0 rounded-full ${DOTS[tone]}`} aria-hidden="true" />
      <span className={tone === "red" ? "text-destructive" : undefined}>{children}</span>
    </div>
  );
}

function Status({ row: { item, upload } }: { row: Row }) {
  if (upload === undefined) {
    if (item?.state === "failed") {
      return (
        <Outcome tone="red">
          <Text
            id={messageId(`upload.problem.${item.problem ?? "other"}`, "upload.problem.other")}
          />
        </Outcome>
      );
    }
    return (
      <Outcome tone="gray">
        <Text id={item?.state === "sending" ? "upload.state.sending" : "upload.state.waiting"} />
      </Outcome>
    );
  }
  if (upload.status === "rejected" || upload.status === "failed") {
    return (
      <Outcome tone="red">
        <Text
          id={messageId(`upload.refused.${upload.reason ?? "other"}`, "upload.refused.other")}
        />
      </Outcome>
    );
  }
  if (upload.pages.length === 0) {
    return (
      <Outcome tone="blue">
        <Text id="upload.state.received" />
      </Outcome>
    );
  }
  return (
    <ul className="flex flex-col gap-1">
      {upload.pages.map((pages) => (
        <li key={`${pages.outcome}:${pages.reason}`}>
          <Outcome tone={TONES[pages.outcome]}>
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
          </Outcome>
        </li>
      ))}
    </ul>
  );
}

const TONES: Readonly<Record<Pages["outcome"], Tone>> = {
  processing: "blue",
  accepted: "green",
  supervisor: "amber",
  refused: "red",
  blank: "gray",
};

const PAGES = {
  processing: "upload.pages.processing",
  accepted: "upload.state.decoded",
  supervisor: "upload.pages.supervisor",
  refused: "upload.pages.refused",
  blank: "upload.pages.blank",
} as const satisfies Record<Pages["outcome"], string>;
