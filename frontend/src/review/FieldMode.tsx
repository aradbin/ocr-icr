import { ArrowLeftIcon, EllipsisIcon, FileTextIcon, ZoomInIcon, ZoomOutIcon } from "lucide-react";
import {
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuShortcut,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty";
import { Kbd } from "@/components/ui/kbd";
import { Separator } from "@/components/ui/separator";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { Loading } from "../app/pages";
import { Notice } from "../app/parts";
import { useLabel } from "../i18n/locale";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { ActiveTimer } from "./activeTime";
import { DocumentPanel } from "./DocumentPanel";
import { differences } from "./differences";
import { FieldInput } from "./FieldInput";
import { FormPanel } from "./FormPanel";
import { complete, type Value } from "./input";
import { type Prepared, ReviewQueue, type TaskKind } from "./queue";

type Problem = Schemas["Problem"];
type Mark = "illegible" | "empty";

const PATHS = {
  key: "/api/v1/review/tasks/{task_id}",
  adjudicate: "/api/v1/review/adjudications/{task_id}",
} as const;
const RETRY_MS = 20_000;
const LOST = new Set(["task_not_held", "lease_expired", "not_found"]);

/**
 * Field mode (Phase 1 plan §5.14): one field at a time, from its crop, keyboard only. Keyers work
 * through one form at a time and see it beside the entry box (ADR 0048).
 * Enter submits; the next field is already loaded. Shortcuts are listed on screen.
 */
export function FieldMode({ kind }: { kind: TaskKind }) {
  const api = useApi();
  const queue = useMemo(() => new ReviewQueue(api, kind), [api, kind]);
  const status = useSyncExternalStore(queue.subscribe, () => queue.status);
  useSyncExternalStore(queue.subscribe, () => queue.length); // re-render as tasks come and go
  useEffect(() => {
    void queue.refill();
    return () => queue.dispose();
  }, [queue]);
  useEffect(() => {
    if (status !== "empty" && status !== "error") {
      return;
    }
    const timer = window.setTimeout(() => void queue.refill(), RETRY_MS);
    return () => window.clearTimeout(timer);
  }, [queue, status]);

  const [correcting, setCorrecting] = useState<Prepared | null>(null);
  const [nothingToUndo, setNothingToUndo] = useState(false);
  const [shownFor, setShownFor] = useState<string | null>(null); // asked for per field: an audited view
  function undo(): void {
    const recent = queue.undoable();
    setNothingToUndo(recent === null);
    setCorrecting(recent);
  }

  const giveFocus = useRef<() => void>(() => {});
  const current = queue.current();
  const item = correcting ?? current;
  if (item !== null) {
    const entry =
      correcting !== null ? (
        <Entry
          key={`correct:${correcting.task.id}`}
          item={correcting}
          queue={queue}
          mode="correct"
          giveFocus={giveFocus}
          onDone={() => setCorrecting(null)}
        />
      ) : (
        <Entry
          key={item.task.id}
          item={item}
          queue={queue}
          giveFocus={giveFocus}
          onUndo={kind === "key" ? undo : undefined}
          nothingToUndo={nothingToUndo}
          showDocument={kind === "adjudicate" && shownFor === item.task.id}
          // document mode is for adjudicators (ADR 0030)
          onDocument={
            kind === "adjudicate"
              ? () => setShownFor((id) => (id === item.task.id ? null : item.task.id))
              : undefined
          }
        />
      );
    // The form is open while a task on it is held; a correction may be on the form before.
    const { document_id: open } = current?.task ?? {};
    if (kind !== "key" || current === null || open !== item.task.document_id) {
      return entry;
    }
    return (
      <div className="flex flex-1 flex-col lg:grid lg:h-[calc(100svh-3rem)] lg:flex-none lg:grid-cols-[13rem_minmax(0,1fr)_25rem] lg:grid-rows-[minmax(0,1fr)]">
        <FormPanel
          key={open}
          documentId={open}
          taskId={current.task.id}
          fieldName={item.detail.field_name}
          outcomeOf={(field) => queue.outcomeOf(item.task.document_id, field)}
          onUsed={() => giveFocus.current()}
        />
        <div className="order-first flex min-w-0 flex-col max-lg:order-0 lg:order-last lg:overflow-y-auto lg:border-l">
          {entry}
        </div>
      </div>
    );
  }
  if (status === "empty" || status === "error") {
    return (
      <Empty className="min-h-80">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <FileTextIcon />
          </EmptyMedia>
          <EmptyTitle>
            <Text id={status === "empty" ? "review.empty" : "review.error.other"} />
          </EmptyTitle>
          <EmptyDescription>
            <Text id="review.empty.why" />
          </EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button variant="outline" onClick={() => void queue.refill()}>
            <Text id="review.checkAgain" />
          </Button>
        </EmptyContent>
      </Empty>
    );
  }
  return <Loading />;
}

interface EntryProps {
  item: Prepared;
  queue: ReviewQueue;
  /** ``correct``: replace the key just submitted (undo, 30 s; plan §5.11). */
  mode?: "submit" | "correct";
  /** Set to what puts the keyboard back in this entry box. */
  giveFocus: RefObject<() => void>;
  onUndo?: () => void;
  nothingToUndo?: boolean;
  onDone?: () => void;
  showDocument?: boolean;
  onDocument?: () => void;
}

function Entry({
  item,
  queue,
  mode = "submit",
  giveFocus,
  onUndo,
  nothingToUndo = false,
  onDone,
  showDocument = false,
  onDocument,
}: EntryProps) {
  const api = useApi();
  const text = useText();
  const { detail } = item;
  const label = useLabel()(detail);
  const rules = detail.rules;
  const settling = mode === "submit" && detail.keyed.length > 0;
  const [value, setValue] = useState<Value>(
    mode === "submit" && !settling ? written(detail, detail.proposal) : null,
  );
  /** Settling starts with the two values to choose from; the input opens on request. */
  const [typing, setTyping] = useState(!settling);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [zoom, setZoom] = useState(false);
  const [flagging, setFlagging] = useState(false);
  const [busy, setBusy] = useState(false);
  const timer = useRef(new ActiveTimer());
  const input = useRef<HTMLInputElement & HTMLTextAreaElement>(null);
  const surface = useRef<HTMLElement>(null);

  /** Keys must reach this surface: the text input if there is one, else the surface itself. */
  function focus(): void {
    (input.current ?? surface.current)?.focus();
  }

  useEffect(() => {
    giveFocus.current = focus;
  });

  // biome-ignore lint/correctness/useExhaustiveDependencies: when the input appears, not each render
  useEffect(() => {
    focus();
    input.current?.select(); // typing replaces a wrong reading; the arrow keys edit it
  }, [typing]);

  async function send(body: Schemas["SubmitIn"], path: string): Promise<void> {
    setBusy(true);
    const request = { params: { path: { task_id: item.task.id } } };
    const { response, error: problem } =
      path === "skip"
        ? await api.POST("/api/v1/review/tasks/{task_id}/skip", request)
        : path === "wrong-crop"
          ? await api.POST("/api/v1/review/tasks/{task_id}/wrong-crop", request)
          : mode === "correct"
            ? await api.POST("/api/v1/review/tasks/{task_id}/correct", { ...request, body })
            : await api.POST(PATHS[queue.kind], { ...request, body });
    setBusy(false);
    if (response.ok) {
      if (mode === "correct") {
        onDone?.();
      } else {
        queue.advance(
          item.task.id,
          path === "submit" ? "done" : path === "skip" ? "skipped" : undefined,
        );
      }
      return;
    }
    const body422 = (problem ?? {}) as Partial<Problem>;
    const code = typeof body422.code === "string" ? body422.code : "other";
    if (code === "warnings_unconfirmed") {
      setWarnings((body422.errors ?? []).map((e) => e.type));
      return;
    }
    if (LOST.has(code) && mode === "submit") {
      queue.advance(item.task.id); // given to someone else meanwhile
      return;
    }
    setError(code);
  }

  function submit(mark: Mark | null = null, chosen: Value = value, confirmed = warnings): void {
    if (busy) {
      return;
    }
    if (mark === null && !complete(rules, chosen)) {
      setError("value_missing");
      return;
    }
    setError(null);
    void send(
      {
        value: mark === null ? chosen : null,
        mark,
        confirmed_warnings: confirmed,
        duration_ms: timer.current.elapsed(),
      },
      "submit",
    );
  }

  /** Settles the field with what person ``index`` typed, or with their mark. */
  function take(index: number): void {
    const keyed = detail.keyed[index];
    if (!keyed || busy) {
      return;
    }
    if (keyed.mark !== null) {
      submit(keyed.mark);
      return;
    }
    const chosen = written(detail, keyed.value);
    setValue(chosen); // shown and confirmed with Enter if it has warnings
    const confirmed = chosen === value ? warnings : [];
    setWarnings(confirmed);
    submit(null, chosen, confirmed);
  }

  function choose(next: Value): void {
    setValue(next);
    setWarnings([]); // a changed value must be confirmed again
    setError(null);
  }

  function flagCrop(): void {
    if (flagging) {
      void send({}, "wrong-crop");
    } else {
      setFlagging(true);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLElement>): void {
    const target = event.target as HTMLElement;
    if (!event.currentTarget.contains(target)) {
      return; // a menu opened from here, which React nests in this surface
    }
    timer.current.touch();
    const key = event.key.toLowerCase();
    if (event.altKey) {
      const actions: Record<string, (() => void) | undefined> = {
        i: () => submit("illegible"),
        e: () => submit("empty"),
        z: () => setZoom((z) => !z),
        d: onDocument,
        ...(mode === "submit" // a correction is only a new value or mark
          ? { s: () => void send({}, "skip"), w: flagCrop, u: onUndo }
          : {}),
        ...(settling ? { "1": () => take(0), "2": () => take(1) } : {}),
      };
      const action = actions[key];
      if (action) {
        event.preventDefault();
        action();
      }
      return;
    }
    if (key === "escape" && mode === "correct") {
      event.preventDefault();
      onDone?.();
    } else if (key === "enter") {
      if (target.closest("button")) {
        return; // the button does what it says
      }
      event.preventDefault();
      if (typing || value !== null) {
        submit(); // or again: a value taken above that needs confirming or was not saved
      }
    } else if (!typing) {
      if (key === "1" || key === "2") {
        take(Number(key) - 1);
      }
    } else if (rules.kind === "choice" && /^[1-9]$/.test(key)) {
      const option = rules.options[Number(key) - 1];
      if (option) {
        choose(option.value);
      }
    } else if (rules.kind === "flag" && (key === "y" || key === "n")) {
      choose(key === "y");
    }
  }

  const offered = mode === "submit" && detail.proposal !== null;
  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: keyboard-first work surface (plan §5.14)
    <section
      ref={surface}
      tabIndex={-1}
      className={
        showDocument
          ? "flex min-h-0 flex-1 flex-col-reverse outline-none lg:grid lg:h-[calc(100svh-3rem)] lg:flex-none lg:grid-rows-[minmax(0,1fr)] lg:grid-cols-[minmax(0,1fr)_26rem]"
          : "flex flex-1 flex-col outline-none"
      }
      data-field={detail.field_name /* form metadata, never a value: for end-to-end tests */}
      onKeyDown={onKeyDown}
      onPointerDown={() => timer.current.touch()}
    >
      {showDocument ? <DocumentPanel taskId={item.task.id} fieldName={detail.field_name} /> : null}
      <div
        className={
          showDocument
            ? "relative flex flex-col gap-4 p-4 lg:overflow-y-auto lg:border-l"
            : "mx-auto flex w-full max-w-2xl flex-col gap-4 p-4 md:py-8"
        }
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h1 className="font-heading text-base font-medium">{label}</h1>
          <div className="flex items-center gap-1">
            {settling ? (
              <Badge variant="amber">
                <Text id="adjudicate.badge" />
              </Badge>
            ) : detail.required ? (
              <Badge variant="gray">
                <Text id="review.required" />
              </Badge>
            ) : null}
            <Button
              variant="ghost"
              size="sm"
              aria-pressed={zoom}
              onClick={() => {
                setZoom(!zoom);
                focus();
              }}
            >
              {zoom ? <ZoomOutIcon /> : <ZoomInIcon />}
              <Text id="review.zoom" />
            </Button>
            {onDocument ? (
              <Button
                variant={showDocument ? "secondary" : "ghost"}
                size="sm"
                aria-pressed={showDocument}
                onClick={() => {
                  onDocument();
                  focus();
                }}
              >
                <FileTextIcon />
                <Text id="review.document.show" />
              </Button>
            ) : null}
            {mode === "submit" ? (
              <DropdownMenu>
                <DropdownMenuTrigger render={<Button variant="ghost" size="icon-sm" />}>
                  <EllipsisIcon />
                  <span className="sr-only">
                    <Text id="review.more" />
                  </span>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-64">
                  <DropdownMenuItem onClick={() => void send({}, "skip")}>
                    <Text id="review.skip" />
                    <DropdownMenuShortcut>Alt+S</DropdownMenuShortcut>
                  </DropdownMenuItem>
                  <DropdownMenuItem onClick={flagCrop}>
                    <Text id="review.wrongCrop" />
                    <DropdownMenuShortcut>Alt+W</DropdownMenuShortcut>
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            ) : null}
          </div>
        </div>
        {mode === "correct" ? (
          <Notice kind="status">
            <Text id="review.correcting" />
          </Notice>
        ) : null}
        {nothingToUndo ? (
          <Notice kind="status">
            <Text id="review.undo.none" />
          </Notice>
        ) : null}
        <Picture src={item.cropUrl} alt={text("review.cropAlt", { label })} zoom={zoom} />
        {item.cardUrl !== null ? (
          <figure className="flex flex-col gap-1.5">
            <figcaption className="text-xs text-muted-foreground">
              <Text id="review.card.caption" />
            </figcaption>
            <Picture src={item.cardUrl} alt={text("review.card.alt", { label })} zoom={zoom} />
          </figure>
        ) : null}
        {settling ? (
          <>
            <p className="text-sm">
              <Text id="adjudicate.differ" />
            </p>
            <Keyed detail={detail} busy={busy} onTake={take} />
          </>
        ) : null}
        {typing ? (
          <div className="flex flex-col gap-2">
            {offered ? (
              <p className="text-sm font-medium">
                <Text id={detail.card?.offered ? "review.card.title" : "review.read"} />
              </p>
            ) : null}
            <FieldInput
              rules={rules}
              fieldType={detail.field_type}
              label={label}
              value={value}
              onChange={choose}
              inputRef={input}
            />
            {offered ? (
              <p className="text-sm text-muted-foreground" role="note">
                <Text id={detail.card?.offered ? "review.card.offered" : "review.proposal"} />
              </p>
            ) : null}
            {mode === "submit" && detail.card !== null && !detail.card.offered ? (
              <p className="text-sm text-muted-foreground" role="note">
                <Text
                  id={messageId(`review.card.${detail.card.state}`, "review.card.unreadable")}
                />
              </p>
            ) : null}
          </div>
        ) : null}
        {warnings.length > 0 ? (
          <Notice kind="warning">
            {warnings.map((code) => (
              <p key={code}>
                <Text id={messageId(`review.warning.${code}`, "review.warning.other")} />
              </p>
            ))}
            <p>
              <Text id="review.warning.confirm" />
            </p>
          </Notice>
        ) : null}
        {error !== null ? (
          <Notice>
            <Text id={messageId(`review.error.${error}`, "review.error.other")} />
          </Notice>
        ) : null}
        {flagging ? (
          <Notice kind="warning">
            <Text id="review.wrongCrop.confirm" />
          </Notice>
        ) : null}
        {typing || warnings.length > 0 ? (
          <div className="flex gap-2">
            {onUndo ? (
              <Button variant="outline" size="icon-lg" onClick={onUndo}>
                <ArrowLeftIcon />
                <span className="sr-only">
                  <Text id="review.previous" />
                </span>
              </Button>
            ) : null}
            <Button size="lg" className="flex-1" onClick={() => submit()} disabled={busy}>
              <Text id="review.submit" />
              <Kbd className="bg-background/20 text-primary-foreground">Enter</Kbd>
            </Button>
          </div>
        ) : null}
        <div className="grid grid-cols-2 gap-2">
          {typing ? null : (
            <Button
              variant="outline"
              className="col-span-2"
              onClick={() => {
                setValue(null);
                setWarnings([]);
                setTyping(true);
              }}
            >
              <Text id="adjudicate.type" />
            </Button>
          )}
          <Button variant="outline" disabled={busy} onClick={() => submit("illegible")}>
            <Text id="review.markIllegible" />
          </Button>
          <Button variant="outline" disabled={busy} onClick={() => submit("empty")}>
            <Text id="review.markEmpty" />
          </Button>
        </div>
        <Separator />
        <ul className="flex flex-wrap gap-x-4 gap-y-2 text-xs text-muted-foreground">
          <Key keys="Alt I">
            <Text id="review.markIllegible" />
          </Key>
          <Key keys="Alt E">
            <Text id="review.markEmpty" />
          </Key>
          <Key keys="Alt Z">
            <Text id="review.zoom" />
          </Key>
          {onUndo ? (
            <Key keys="Alt U">
              <Text id="review.keys.undo" />
            </Key>
          ) : null}
          {onDocument ? (
            <Key keys="Alt D">
              <Text id="review.document.show" />
            </Key>
          ) : null}
          {mode === "correct" ? (
            <Key keys="Esc">
              <Text id="review.keys.leave" />
            </Key>
          ) : null}
        </ul>
      </div>
    </section>
  );
}

function Key({ keys, children }: { keys: string; children: ReactNode }) {
  return (
    <li className="flex items-center gap-1.5">
      <Kbd>{keys}</Kbd>
      {children}
    </li>
  );
}

/** The field as scanned, on white in both themes. Zoomed, it fills the width and scrolls. */
function Picture({ src, alt, zoom }: { src: string; alt: string; zoom: boolean }) {
  return (
    <div className="overflow-auto rounded-lg border bg-white">
      <img
        className={
          zoom
            ? "w-[200%] max-w-none transition-[width]"
            : "mx-auto max-h-56 max-w-full object-contain"
        }
        src={src}
        alt={alt}
      />
    </div>
  );
}

/** What each person typed, blind to the other, with the characters that differ marked. */
function Keyed({
  detail,
  busy,
  onTake,
}: {
  detail: Prepared["detail"];
  busy: boolean;
  onTake: (index: number) => void;
}) {
  const labelOf = useLabel();
  const values = detail.keyed.map((k) => shown(written(detail, k.value), detail, labelOf));
  return (
    <ul className="flex flex-col gap-2">
      {detail.keyed.map((keyed, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: the two blind keys, in slot order
        <li key={index} className="flex flex-col gap-2 rounded-lg border bg-card p-3">
          <p className="text-sm text-muted-foreground">
            <Text id="adjudicate.person" values={{ number: index + 1 }} />
          </p>
          <p className="text-lg tracking-wide break-words tabular-nums" data-keyed={index + 1}>
            {keyed.mark !== null ? (
              <Text id="review.keyedMark" values={{ mark: keyed.mark }} />
            ) : typeof keyed.value === "boolean" ? (
              <Text id={keyed.value ? "review.flag.ticked" : "review.flag.notTicked"} />
            ) : (
              differences(values[index] ?? "", values[1 - index] ?? "").map((piece, i) =>
                piece.differs ? (
                  <mark
                    // biome-ignore lint/suspicious/noArrayIndexKey: pieces of one fixed text
                    key={i}
                    className="rounded-sm bg-amber-200 font-semibold text-foreground dark:bg-amber-800"
                  >
                    {piece.text}
                  </mark>
                ) : (
                  piece.text
                ),
              )
            )}
          </p>
          <Button variant="outline" disabled={busy} onClick={() => onTake(index)}>
            <Text id="adjudicate.take" />
            <Kbd>{index + 1}</Kbd>
          </Button>
        </li>
      ))}
    </ul>
  );
}

/** A value as the input holds it: the API sends dates as written, ddmmyyyy. */
function written(detail: Prepared["detail"], value: Value): Value {
  if (detail.rules.kind === "date" && typeof value === "string" && /^\d{8}$/.test(value)) {
    return `${value.slice(0, 2)}/${value.slice(2, 4)}/${value.slice(4)}`;
  }
  return value;
}

/** A typed value as people read it: an option by its label. */
function shown(
  value: Value,
  detail: Prepared["detail"],
  labelOf: ReturnType<typeof useLabel>,
): string {
  const option = detail.rules.options.find((o) => o.value === value);
  return option ? labelOf(option) : typeof value === "string" ? value : "—";
}
