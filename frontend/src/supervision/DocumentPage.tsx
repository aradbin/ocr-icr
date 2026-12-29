import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useOutletContext, useParams } from "react-router";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { can, type Session } from "../auth/session";
import { Deliveries } from "../exports/Deliveries";
import { useLabel } from "../i18n/locale";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { AlignEditor } from "./AlignEditor";
import { Code } from "./codes";
import { regionPoints } from "./homography";
import { PageSvg, usePageImage } from "./pageImage";
import { CONTENT_QUERY, codeOf, dataOf } from "./query";

type Doc = Schemas["DocumentOut"];
type DocField = Schemas["DocumentFieldOut"];
type PageOut = Schemas["ocricr__api__supervision_routes__DocumentPageOut"];
type Decision = Schemas["DecisionIn"]["decision"];
type RejectReason = NonNullable<Schemas["DecisionIn"]["reason"]>;

const REQUIRED_MARKED = new Set(["required_field_illegible", "required_field_empty"]);
const REJECT_REASONS: readonly RejectReason[] = [
  "unreadable",
  "incomplete",
  "wrong_form",
  "duplicate",
  "other",
];
const SETTLED = new Set(["verified", "exported", "rejected"]);

/**
 * Document mode for supervisors (plan §5.14, ADR 0030): every field in form order, masked by PII
 * class, one value revealed at a time (audited), the page with the field's region drawn on it,
 * and the decisions a stopped document can take (ADR 0040).
 */
export function DocumentPage() {
  const { documentId = "" } = useParams();
  const session = useOutletContext<Session>();
  const api = useApi();
  const doc = useQuery({
    queryKey: ["supervision", "document", documentId],
    queryFn: async () =>
      dataOf(
        await api.GET("/api/v1/supervision/documents/{document_id}", {
          params: { path: { document_id: documentId } },
        }),
      ),
    enabled: can(session, "document.view"),
    ...CONTENT_QUERY,
  });
  const pages = useQuery({
    queryKey: ["supervision", "document", documentId, "pages"],
    queryFn: async () =>
      dataOf(
        await api.GET("/api/v1/supervision/documents/{document_id}/pages", {
          params: { path: { document_id: documentId } },
        }),
      ),
    enabled: can(session, "exception.handle"),
    ...CONTENT_QUERY,
  });
  const queries = useQueryClient();
  const [shown, setShown] = useState<{ page: number; field: DocField | null } | null>(null);
  const [aligning, setAligning] = useState(false);
  const [aligned, setAligned] = useState<"yes" | "no" | null>(null);
  const page = pages.data?.find((p) => p.form_page === shown?.page) ?? null;
  const alignable = (p: PageOut) =>
    p.status === "alignment_failed" || doc.data?.reason === "wrong_crop";

  return (
    <section className="document">
      <h1>
        <Text id="document.title" />
      </h1>
      <p className="muted">
        <code>{documentId}</code>
        {doc.data ? (
          <>
            {" · "}
            <Code prefix="status" code={doc.data.state} />
            {doc.data.review_status && doc.data.review_status !== doc.data.state ? (
              <>
                {" · "}
                <Code prefix="status" code={doc.data.review_status} />
              </>
            ) : null}
            {doc.data.reason ? (
              <>
                {" · "}
                <Code prefix="reason" code={doc.data.reason} />
              </>
            ) : null}
          </>
        ) : null}
      </p>
      {doc.isError ? (
        <p className="notice" role="alert">
          <Text id={messageId(`document.error.${codeOf(doc.error)}`, "document.error.other")} />
        </p>
      ) : null}
      {can(session, "exception.handle") ? (
        <Decisions documentId={documentId} doc={doc.data} />
      ) : null}
      {can(session, "queue.manage") && !SETTLED.has(doc.data?.state ?? "") ? (
        <Priority documentId={documentId} />
      ) : null}
      {can(session, "exception.handle") ? <Deliveries documentId={documentId} /> : null}
      {doc.data ? (
        <Fields
          doc={doc.data}
          canShowPage={pages.isSuccess}
          onShow={(field) => setShown({ page: field.page, field })}
        />
      ) : doc.isPending && doc.fetchStatus !== "idle" ? (
        <Text id="app.loading" />
      ) : null}
      {pages.data && pages.data.length > 0 ? (
        <div className="tabs">
          {pages.data.map((p) => (
            <span key={p.id} className="tabs">
              <button
                type="button"
                className="button quiet"
                aria-pressed={p.form_page === shown?.page && !aligning}
                onClick={() => {
                  setAligning(false);
                  setShown({ page: p.form_page ?? 0, field: null });
                }}
              >
                <Text id="document.page" values={{ number: p.form_page ?? 0 }} />
                {p.status === "alignment_failed" ? (
                  <>
                    {" · "}
                    <Text id="reason.alignment_failed" />
                  </>
                ) : null}
              </button>
              {alignable(p) ? (
                <button
                  type="button"
                  className="button quiet"
                  aria-pressed={p.form_page === shown?.page && aligning}
                  onClick={() => {
                    setAligned(null);
                    setAligning(true);
                    setShown({ page: p.form_page ?? 0, field: null });
                  }}
                >
                  <Text id="document.align" values={{ number: p.form_page ?? 0 }} />
                </button>
              ) : null}
            </span>
          ))}
        </div>
      ) : null}
      {aligned !== null ? (
        <p role="status" className="notice">
          <Text id="align.done" values={{ cropping: aligned }} />
        </p>
      ) : null}
      {page !== null ? (
        <PageArea
          key={page.id}
          page={page}
          field={shown?.field ?? null}
          aligning={aligning}
          onAligned={(cropping) => {
            setAligning(false);
            setAligned(cropping ? "yes" : "no");
            setShown(null);
            void queries.invalidateQueries({ queryKey: ["supervision"] });
          }}
          onCancel={() => setAligning(false)}
        />
      ) : null}
    </section>
  );
}

function Fields({
  doc,
  canShowPage,
  onShow,
}: {
  doc: Doc;
  canShowPage: boolean;
  onShow: (field: DocField) => void;
}) {
  const api = useApi();
  const labelOf = useLabel();
  const [revealed, setRevealed] = useState<Record<string, string | boolean | null>>({});
  const reveal = useMutation({
    mutationFn: async (field: string) => {
      const out = dataOf(
        await api.POST("/api/v1/supervision/documents/{document_id}/reveal", {
          params: { path: { document_id: doc.id } },
          body: { field },
        }),
      );
      return { field, value: out.value };
    },
    onSuccess: ({ field, value }) => setRevealed((all) => ({ ...all, [field]: value })),
  });
  function hide(field: string): void {
    setRevealed(({ [field]: _, ...rest }) => rest);
  }
  return (
    <>
      {reveal.isError ? (
        <p className="notice" role="alert">
          <Text id={messageId(`document.error.${codeOf(reveal.error)}`, "document.error.other")} />
        </p>
      ) : null}
      <table className="files">
        <thead>
          <tr>
            <th>
              <Text id="document.field" />
            </th>
            <th>
              <Text id="document.value" />
            </th>
            <th>
              <Text id="document.state" />
            </th>
            <th>
              <span className="sr-only">
                <Text id="document.actions" />
              </span>
            </th>
          </tr>
        </thead>
        <tbody>
          {doc.fields.map((field) => {
            const open = Object.hasOwn(revealed, field.name);
            return (
              <tr key={field.name}>
                <td>
                  {labelOf(field)}
                  {field.required ? (
                    <span className="muted">
                      {" "}
                      (<Text id="review.required" />)
                    </span>
                  ) : null}
                </td>
                <td>
                  <Value field={field} revealed={open ? revealed[field.name] : undefined} />
                </td>
                <td>
                  <Code prefix="fieldState" code={field.state} />
                  {field.warnings.map((w) => (
                    <span key={w} className="muted">
                      {" · "}
                      <Text id={messageId(`review.warning.${w}`, "review.warning.other")} />
                    </span>
                  ))}
                </td>
                <td className="row-actions">
                  {field.masked && field.value !== null ? (
                    open ? (
                      <button
                        type="button"
                        className="button quiet"
                        onClick={() => hide(field.name)}
                      >
                        <Text id="document.hide" values={{ label: labelOf(field) }} />
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="button quiet"
                        disabled={reveal.isPending}
                        onClick={() => reveal.mutate(field.name)}
                      >
                        <Text id="document.reveal" values={{ label: labelOf(field) }} />
                      </button>
                    )
                  ) : null}
                  {canShowPage ? (
                    <button type="button" className="button quiet" onClick={() => onShow(field)}>
                      <Text id="document.showOnPage" values={{ label: labelOf(field) }} />
                    </button>
                  ) : null}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </>
  );
}

function Value({
  field,
  revealed,
}: {
  field: DocField;
  revealed: string | boolean | null | undefined;
}) {
  if (field.mark !== null) {
    return <Code prefix="mark" code={field.mark} />;
  }
  const value = revealed !== undefined ? revealed : field.value;
  if (value === null) {
    return (
      <span className="muted">
        <Text id="document.notFinal" />
      </span>
    );
  }
  if (typeof value === "boolean") {
    return <Text id={value ? "review.flag.ticked" : "review.flag.notTicked"} />;
  }
  return <span className={revealed !== undefined ? "value revealed" : "value"}>{value}</span>;
}

/** The page image (one audited view) with the chosen field's region drawn on it, or the
 * four-corner alignment editor on the same image. */
function PageArea({
  page,
  field,
  aligning,
  onAligned,
  onCancel,
}: {
  page: PageOut;
  field: DocField | null;
  aligning: boolean;
  onAligned: (cropping: boolean) => void;
  onCancel: () => void;
}) {
  const api = useApi();
  const text = useText();
  const labelOf = useLabel();
  const { url, error } = usePageImage(["page-image", page.id], () =>
    api.GET("/api/v1/supervision/pages/{page_id}/image", {
      params: { path: { page_id: page.id } },
      parseAs: "blob",
    }),
  );
  if (aligning && url !== null) {
    return <AlignEditor page={page} url={url} onAligned={onAligned} onCancel={onCancel} />;
  }
  const region =
    field !== null && page.homography !== null ? regionPoints(page.homography, field.region) : null;
  return (
    <figure className="page-view">
      <PageSvg
        url={url}
        error={error}
        width={page.width_px}
        height={page.height_px}
        label={text("document.pageAlt", { number: page.form_page ?? 0 })}
      >
        {region !== null ? <polygon className="region" points={region} /> : null}
      </PageSvg>
      {field !== null ? (
        <figcaption className="muted">
          {region !== null ? (
            <Text id="document.regionShown" values={{ label: labelOf(field) }} />
          ) : (
            <Text id="document.regionUnknown" />
          )}
        </figcaption>
      ) : null}
    </figure>
  );
}

function Decisions({ documentId, doc }: { documentId: string; doc: Doc | undefined }) {
  const api = useApi();
  const text = useText();
  const queries = useQueryClient();
  const [reason, setReason] = useState<RejectReason | "">("");
  const [confirming, setConfirming] = useState(false);
  const decide = useMutation({
    mutationFn: async (decision: Decision) =>
      dataOf(
        await api.POST("/api/v1/supervision/documents/{document_id}/decision", {
          params: { path: { document_id: documentId } },
          body: decision === "reject" && reason !== "" ? { decision, reason } : { decision },
        }),
      ).status,
    onSettled: () => {
      setConfirming(false);
      void queries.invalidateQueries({ queryKey: ["supervision"] });
    },
  });
  const retry = useMutation({
    mutationFn: async () =>
      dataOf(
        await api.POST("/api/v1/supervision/documents/{document_id}/retry", {
          params: { path: { document_id: documentId } },
        }),
      ).state,
    onSettled: () => void queries.invalidateQueries({ queryKey: ["supervision"] }),
  });
  if (doc !== undefined && SETTLED.has(doc.state)) {
    return null;
  }
  const marked = doc?.review_status === "exception" && REQUIRED_MARKED.has(doc.reason ?? "");
  const failed = doc === undefined || doc.state === "failed";
  const result = decide.data ?? retry.data;
  const problem = decide.error ?? retry.error;
  return (
    <section className="card decisions" aria-labelledby="decisions-title">
      <h2 id="decisions-title">
        <Text id="decision.title" />
      </h2>
      {result !== undefined ? (
        <p role="status">
          <Text id="decision.done" /> <Code prefix="status" code={result} />
        </p>
      ) : null}
      {problem ? (
        <p className="notice" role="alert">
          <Text id={messageId(`supervision.error.${codeOf(problem)}`, "supervision.error.other")} />
        </p>
      ) : null}
      <div className="actions">
        {marked ? (
          <>
            <button
              type="button"
              className="button"
              disabled={decide.isPending}
              onClick={() => decide.mutate("rekey")}
            >
              <Text id="decision.rekey" />
            </button>
            <button
              type="button"
              className="button quiet"
              disabled={decide.isPending}
              onClick={() => decide.mutate("accept")}
            >
              <Text id="decision.accept" />
            </button>
          </>
        ) : null}
        {failed ? (
          <button
            type="button"
            className="button"
            disabled={retry.isPending}
            onClick={() => retry.mutate()}
          >
            <Text id="decision.retry" />
          </button>
        ) : null}
      </div>
      <div className="actions">
        <label className="field-label" htmlFor="reject-reason">
          <Text id="decision.rejectReason" />
        </label>
        <select
          id="reject-reason"
          value={reason}
          onChange={(event) => {
            setReason(event.target.value as RejectReason | "");
            setConfirming(false);
          }}
        >
          <option value="">—</option>
          {REJECT_REASONS.map((r) => (
            <option key={r} value={r}>
              {text(messageId(`rejectReason.${r}`, "code.unknown"), { code: r })}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="button danger"
          disabled={reason === "" || decide.isPending}
          onClick={() => (confirming ? decide.mutate("reject") : setConfirming(true))}
        >
          <Text id={confirming ? "decision.rejectConfirm" : "decision.reject"} />
        </button>
      </div>
    </section>
  );
}

function Priority({ documentId }: { documentId: string }) {
  const api = useApi();
  const [priority, setPriority] = useState(5);
  const set = useMutation({
    mutationFn: async () =>
      dataOf(
        await api.POST("/api/v1/supervision/documents/{document_id}/priority", {
          params: { path: { document_id: documentId } },
          body: { priority },
        }),
      ).tasks,
  });
  return (
    <div className="actions">
      <label className="field-label" htmlFor="priority">
        <Text id="priority.label" />
      </label>
      <select
        id="priority"
        value={priority}
        onChange={(event) => setPriority(Number(event.target.value))}
      >
        {[0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => (
          <option key={n} value={n}>
            {n}
          </option>
        ))}
      </select>
      <button
        type="button"
        className="button quiet"
        disabled={set.isPending}
        onClick={() => set.mutate()}
      >
        <Text id="priority.set" />
      </button>
      {set.isSuccess ? (
        <span role="status">
          <Text id="priority.done" values={{ tasks: set.data }} />
        </span>
      ) : null}
      {set.isError ? (
        <span role="alert">
          <Text
            id={messageId(`supervision.error.${codeOf(set.error)}`, "supervision.error.other")}
          />
        </span>
      ) : null}
    </div>
  );
}
