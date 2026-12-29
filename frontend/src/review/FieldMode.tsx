import {
  type KeyboardEvent,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { useLabel } from "../i18n/locale";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { ActiveTimer } from "./activeTime";
import { DocumentPanel } from "./DocumentPanel";
import { FieldInput } from "./FieldInput";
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
 * Field mode (Phase 1 plan §5.14): one field at a time, from its crop, keyboard only.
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
  function undo(): void {
    const recent = queue.undoable();
    setNothingToUndo(recent === null);
    setCorrecting(recent);
  }

  if (correcting !== null) {
    return (
      <Field
        key={`correct:${correcting.task.id}`}
        item={correcting}
        queue={queue}
        mode="correct"
        onDone={() => setCorrecting(null)}
      />
    );
  }
  const current = queue.current();
  if (current !== null) {
    return (
      <>
        {nothingToUndo ? (
          <p className="notice" role="status">
            <Text id="review.undo.none" />
          </p>
        ) : null}
        <Field key={current.task.id} item={current} queue={queue} onUndo={undo} />
      </>
    );
  }
  if (status === "empty" || status === "error") {
    return (
      <section className="card">
        <p>
          <Text id={status === "empty" ? "review.empty" : "review.error.other"} />
        </p>
        <button type="button" className="button" onClick={() => void queue.refill()}>
          <Text id="review.checkAgain" />
        </button>
      </section>
    );
  }
  return (
    <p aria-busy="true">
      <Text id="review.loading" />
    </p>
  );
}

interface FieldProps {
  item: Prepared;
  queue: ReviewQueue;
  /** ``correct``: replace the key just submitted (undo, 30 s; plan §5.11). */
  mode?: "submit" | "correct";
  onUndo?: () => void;
  onDone?: () => void;
}

function Field({ item, queue, mode = "submit", onUndo, onDone }: FieldProps) {
  const api = useApi();
  const text = useText();
  const { detail } = item;
  const label = useLabel()(detail);
  const rules = detail.rules;
  const [value, setValue] = useState<Value>(
    mode === "submit" ? written(detail, detail.proposal) : null,
  );
  const [warnings, setWarnings] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [zoom, setZoom] = useState(false);
  const [flagging, setFlagging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [showDocument, setShowDocument] = useState(false);
  const timer = useRef(new ActiveTimer());
  const input = useRef<HTMLInputElement>(null);
  const surface = useRef<HTMLElement>(null);

  useEffect(() => {
    // Keys must reach this surface: the text input if there is one, else the surface itself.
    (input.current ?? surface.current)?.focus();
    input.current?.select(); // typing replaces a wrong reading; the arrow keys edit it
  }, []);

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
        queue.advance(item.task.id, path === "submit");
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

  function submit(mark: Mark | null = null): void {
    if (busy) {
      return;
    }
    if (mark === null && !complete(rules, value)) {
      setError("value_missing");
      return;
    }
    setError(null);
    void send(
      {
        value: mark === null ? value : null,
        mark,
        confirmed_warnings: warnings,
        duration_ms: timer.current.elapsed(),
      },
      "submit",
    );
  }

  function choose(next: Value): void {
    setValue(next);
    setWarnings([]); // a changed value must be confirmed again
    setError(null);
  }

  function onKeyDown(event: KeyboardEvent<HTMLElement>): void {
    timer.current.touch();
    const key = event.key.toLowerCase();
    if (event.altKey) {
      const actions: Record<string, () => void> = {
        i: () => submit("illegible"),
        e: () => submit("empty"),
        s: () => void send({}, "skip"),
        z: () => setZoom((z) => !z),
        w: () => (flagging ? void send({}, "wrong-crop") : setFlagging(true)),
        "1": () => choose(keyedValue(detail, 0)),
        "2": () => choose(keyedValue(detail, 1)),
        u: () => onUndo?.(),
        d: () => setShowDocument((shown) => !shown),
      };
      if (queue.kind !== "adjudicate") {
        delete actions.d; // document mode is for adjudicators (ADR 0030)
      }
      if (mode === "correct") {
        for (const only of ["s", "w", "u"]) {
          delete actions[only]; // a correction is only a new value or mark
        }
      }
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
      event.preventDefault();
      submit();
    } else if (rules.kind === "choice" && /^[1-9]$/.test(key)) {
      const option = rules.options[Number(key) - 1];
      if (option) {
        choose(option.value);
      }
    } else if (rules.kind === "flag" && (key === "y" || key === "n")) {
      choose(key === "y");
    }
  }

  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: keyboard-first work surface (plan §5.14)
    <section
      ref={surface}
      tabIndex={-1}
      className="field-mode"
      data-field={detail.field_name /* form metadata, never a value: for end-to-end tests */}
      onKeyDown={onKeyDown}
      onPointerDown={() => timer.current.touch()}
    >
      <h1>
        <Text id={queue.kind === "adjudicate" ? "adjudicate.title" : "review.title"} />
      </h1>
      {mode === "correct" ? (
        <p className="notice" role="status">
          <Text id="review.correcting" />
        </p>
      ) : null}
      <img
        className={zoom ? "crop zoomed" : "crop"}
        src={item.cropUrl}
        alt={text("review.cropAlt", { label })}
      />
      {item.cardUrl !== null ? (
        <figure className="card-strip">
          <figcaption className="muted">
            <Text id="review.card.caption" />
          </figcaption>
          <img
            className={zoom ? "crop zoomed" : "crop"}
            src={item.cardUrl}
            alt={text("review.card.alt", { label })}
          />
        </figure>
      ) : null}
      <label className="field-label" htmlFor="field-value">
        {label}
        {detail.required ? (
          <span className="muted">
            {" "}
            (<Text id="review.required" />)
          </span>
        ) : null}
      </label>
      {detail.keyed.length > 0 ? (
        <ul className="keyed">
          {detail.keyed.map((keyed, index) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: the two blind keys, in slot order
            <li key={index}>
              {keyed.mark === null ? (
                <Text id="review.keyed" values={{ number: index + 1, value: show(keyed.value) }} />
              ) : (
                <Text id="review.keyedMark" values={{ number: index + 1, mark: keyed.mark }} />
              )}
            </li>
          ))}
        </ul>
      ) : null}
      {mode === "submit" && detail.proposal !== null ? (
        <p className="notice" role="note">
          <Text id={detail.card?.offered ? "review.card.offered" : "review.proposal"} />
        </p>
      ) : null}
      {mode === "submit" && detail.card !== null && !detail.card.offered ? (
        <p className="notice" role="note">
          <Text id={messageId(`review.card.${detail.card.state}`, "review.card.unreadable")} />
        </p>
      ) : null}
      <div id="field-value">
        <FieldInput
          rules={rules}
          fieldType={detail.field_type}
          label={label}
          value={value}
          onChange={choose}
          inputRef={input}
        />
      </div>
      {warnings.length > 0 ? (
        <div className="notice" role="alert">
          {warnings.map((code) => (
            <p key={code}>
              <Text id={messageId(`review.warning.${code}`, "review.warning.other")} />
            </p>
          ))}
          <p>
            <Text id="review.warning.confirm" />
          </p>
        </div>
      ) : null}
      {error !== null ? (
        <p className="notice" role="alert">
          <Text id={messageId(`review.error.${error}`, "review.error.other")} />
        </p>
      ) : null}
      {flagging ? (
        <p className="notice" role="alert">
          <Text id="review.wrongCrop.confirm" />
        </p>
      ) : null}
      <div className="actions">
        <button type="button" className="button" onClick={() => submit()} disabled={busy}>
          <Text id="review.submit" />
        </button>
        <button type="button" className="button quiet" onClick={() => submit("illegible")}>
          <Text id="review.markIllegible" />
        </button>
        <button type="button" className="button quiet" onClick={() => submit("empty")}>
          <Text id="review.markEmpty" />
        </button>
      </div>
      {showDocument ? <DocumentPanel taskId={item.task.id} fieldName={detail.field_name} /> : null}
      <p className="muted keys">
        {mode === "correct" ? null : <Text id="review.keys" />}
        {rules.kind === "choice" ? (
          <>
            {" · "}
            <Text id="review.keys.choice" />
          </>
        ) : null}
        {rules.kind === "flag" ? (
          <>
            {" · "}
            <Text id="review.keys.flag" />
          </>
        ) : null}
        {detail.keyed.length > 0 ? (
          <>
            {" · "}
            <Text id="review.keys.adjudicate" />
          </>
        ) : null}
        {queue.kind === "adjudicate" ? (
          <>
            {" · "}
            <Text id="review.keys.document" />
          </>
        ) : null}
        {onUndo !== undefined && queue.kind === "key" ? (
          <>
            {" · "}
            <Text id="review.keys.undo" />
          </>
        ) : null}
      </p>
    </section>
  );
}

function keyedValue(detail: Prepared["detail"], index: number): Value {
  const keyed = detail.keyed[index];
  if (!keyed || keyed.mark !== null) {
    return null;
  }
  return written(detail, keyed.value);
}

/** A value as the input holds it: the API sends dates as written, ddmmyyyy. */
function written(detail: Prepared["detail"], value: Value): Value {
  if (detail.rules.kind === "date" && typeof value === "string" && /^\d{8}$/.test(value)) {
    return `${value.slice(0, 2)}/${value.slice(2, 4)}/${value.slice(4)}`;
  }
  return value;
}

function show(value: Value): string {
  if (typeof value === "boolean") {
    return value ? "✓" : "✗";
  }
  return value ?? "—";
}
