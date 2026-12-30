import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { EyeIcon, EyeOffIcon, FileTextIcon, ScanSearchIcon } from "lucide-react";
import { Fragment, useState } from "react";
import { FormattedNumber } from "react-intl";
import { useOutletContext, useParams } from "react-router";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia } from "@/components/ui/empty";
import { Field, FieldLabel } from "@/components/ui/field";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { Choose, Notice } from "../app/parts";
import { can, type Session } from "../auth/session";
import { Deliveries } from "../exports/Deliveries";
import { useLabel } from "../i18n/locale";
import { type MessageId, messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { AlignEditor } from "./AlignEditor";
import { Code, StatusBadge } from "./codes";
import { Download } from "./Download";
import { FieldValue } from "./FieldValue";
import { History } from "./History";
import { regionPoints } from "./homography";
import { PageSvg, usePageImage } from "./pageImage";
import { CONTENT_QUERY, codeOf, dataOf } from "./query";

type Doc = Schemas["DocumentOut"];
type DocField = Schemas["DocumentFieldOut"];
type PageOut = Schemas["ocricr__api__supervision_routes__DocumentPageOut"];
type RejectReason = NonNullable<Schemas["DecisionIn"]["reason"]>;

const REQUIRED_MARKED = new Set(["required_field_illegible", "required_field_empty"]);
const REJECT_REASONS: readonly RejectReason[] = [
  "unreadable",
  "incomplete",
  "wrong_form",
  "duplicate",
  "other",
];
const PRIORITIES = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9] as const;
const FINISHED = new Set(["verified", "exported"]);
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

  const failed = doc.isError ? codeOf(doc.error) : null;
  return (
    <div className="flex flex-1 flex-col lg:grid lg:h-[calc(100svh-3rem)] lg:flex-none lg:grid-rows-[minmax(0,1fr)] lg:grid-cols-[minmax(0,1fr)_minmax(24rem,32rem)]">
      <div className="relative flex flex-col gap-4 p-4 lg:order-last lg:overflow-y-auto lg:border-l">
        <div className="flex flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-heading text-base font-medium">
              {doc.data ? (
                <Text id="document.number" values={{ number: String(doc.data.number) }} />
              ) : (
                <Text id="document.title" />
              )}
            </h1>
            {doc.data ? (
              <>
                <StatusBadge prefix="status" code={doc.data.state} />
                {doc.data.review_status && doc.data.review_status !== doc.data.state ? (
                  <StatusBadge prefix="status" code={doc.data.review_status} />
                ) : null}
              </>
            ) : null}
            {doc.data && FINISHED.has(doc.data.state) ? (
              <Download doc={doc.data} className="ml-auto" />
            ) : null}
          </div>
          {doc.data?.reason ? (
            <p className="text-sm">
              <Code prefix="reason" code={doc.data.reason} />
            </p>
          ) : null}
          <code className="text-xs break-all text-muted-foreground">{documentId}</code>
        </div>
        {failed !== null ? (
          <Notice>
            <Text id={messageId(`document.error.${failed}`, "document.error.other")} />
          </Notice>
        ) : null}
        {can(session, "exception.handle") ? (
          <Decisions documentId={documentId} doc={doc.data} />
        ) : null}
        <Tabs defaultValue="values">
          <TabsList>
            <TabsTrigger value="values">
              <Text id="document.values" />
            </TabsTrigger>
            <TabsTrigger value="history">
              <Text id="document.history" />
            </TabsTrigger>
            {can(session, "exception.handle") ? (
              <TabsTrigger value="deliveries">
                <Text id="deliveries.title" />
              </TabsTrigger>
            ) : null}
          </TabsList>
          <TabsContent value="values" className="flex flex-col gap-3">
            {doc.data && FINISHED.has(doc.data.state) ? <Counts fields={doc.data.fields} /> : null}
            {doc.data ? (
              <Fields
                doc={doc.data}
                canShowPage={pages.isSuccess}
                chosen={shown?.field?.name ?? null}
                onShow={(field) => {
                  setAligning(false);
                  setShown({ page: field.page, field });
                }}
              />
            ) : doc.isPending && doc.fetchStatus !== "idle" ? (
              <Skeleton className="h-40 w-full" />
            ) : null}
            {can(session, "queue.manage") && !SETTLED.has(doc.data?.state ?? "") ? (
              <Priority documentId={documentId} />
            ) : null}
          </TabsContent>
          <TabsContent value="history">
            <History documentId={documentId} />
          </TabsContent>
          <TabsContent value="deliveries">
            <Deliveries documentId={documentId} />
          </TabsContent>
        </Tabs>
      </div>
      <div className="relative flex min-w-0 flex-col gap-3 bg-muted/60 p-4 lg:overflow-y-auto">
        {pages.data && pages.data.length > 0 ? (
          <div className="flex flex-wrap gap-2">
            {pages.data.map((p) => (
              <Fragment key={p.id}>
                <Button
                  variant={p.form_page === shown?.page && !aligning ? "outline" : "ghost"}
                  size="sm"
                  aria-pressed={p.form_page === shown?.page && !aligning}
                  onClick={() => {
                    setAligning(false);
                    setShown({ page: p.form_page ?? 0, field: null });
                  }}
                >
                  <Text id="document.page" values={{ number: p.form_page ?? 0 }} />
                  {p.status === "alignment_failed" ? (
                    <Badge variant="red">
                      <Text id="reason.alignment_failed" />
                    </Badge>
                  ) : null}
                </Button>
                {alignable(p) ? (
                  <Button
                    variant={p.form_page === shown?.page && aligning ? "outline" : "ghost"}
                    size="sm"
                    aria-pressed={p.form_page === shown?.page && aligning}
                    onClick={() => {
                      setAligned(null);
                      setAligning(true);
                      setShown({ page: p.form_page ?? 0, field: null });
                    }}
                  >
                    <Text id="document.align" values={{ number: p.form_page ?? 0 }} />
                  </Button>
                ) : null}
              </Fragment>
            ))}
          </div>
        ) : null}
        {aligned !== null ? (
          <Notice kind="status">
            <Text id="align.done" values={{ cropping: aligned }} />
          </Notice>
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
        ) : pages.data && pages.data.length > 0 ? (
          <Empty>
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <FileTextIcon />
              </EmptyMedia>
              <EmptyDescription>
                <Text id="document.choosePage" />
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        ) : null}
      </div>
    </div>
  );
}

/** How a final value came to be, in words. */
function decidedId(field: DocField): MessageId {
  if (field.decided === "agreed" || field.decided === "settled") {
    return `document.decided.${field.decided}`;
  }
  return `document.decided.${field.reading ?? "typed"}`;
}

function Counts({ fields }: { fields: DocField[] }) {
  const count = (reading: DocField["reading"]) =>
    fields.filter((f) => f.reading === reading).length;
  const counts = [
    ["document.stats.values", fields.length],
    ["document.stats.right", count("right")],
    ["document.stats.wrong", count("wrong")],
    ["document.stats.typed", count(null)],
  ] as const;
  return (
    <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border sm:grid-cols-4">
      {counts.map(([id, n]) => (
        <div key={id} className="flex flex-col-reverse justify-end gap-0.5 bg-card px-3 py-2">
          <dt className="text-xs text-muted-foreground">
            <Text id={id} />
          </dt>
          <dd className="text-lg font-semibold tabular-nums">
            <FormattedNumber value={n} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Fields({
  doc,
  canShowPage,
  chosen,
  onShow,
}: {
  doc: Doc;
  canShowPage: boolean;
  chosen: string | null;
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
        <Notice>
          <Text id={messageId(`document.error.${codeOf(reveal.error)}`, "document.error.other")} />
        </Notice>
      ) : null}
      <ul className="divide-y rounded-lg border">
        {doc.fields.map((field) => {
          const open = Object.hasOwn(revealed, field.name);
          const label = labelOf(field);
          return (
            <li
              key={field.name}
              className="flex items-center gap-2 px-3 py-2 aria-current:bg-amber-50 dark:aria-current:bg-amber-950"
              aria-current={field.name === chosen ? "true" : undefined}
            >
              <div className="min-w-0 flex-1">
                <p className="text-xs text-muted-foreground">
                  {label}
                  {field.required ? (
                    <>
                      {" "}
                      (<Text id="review.required" />)
                    </>
                  ) : null}
                </p>
                <p className="break-words">
                  <FieldValue field={field} revealed={open ? revealed[field.name] : undefined} />
                </p>
                {field.decided !== null ? (
                  <p className="text-xs text-muted-foreground">
                    <Text id={decidedId(field)} />
                  </p>
                ) : null}
                {field.warnings.map((w) => (
                  <p key={w} className="text-xs text-amber-700 dark:text-amber-300">
                    <Text id={messageId(`review.warning.${w}`, "review.warning.other")} />
                  </p>
                ))}
              </div>
              <StatusBadge prefix="fieldState" code={field.state} />
              {field.masked && field.value !== null ? (
                <Button
                  variant="ghost"
                  size="icon-sm"
                  disabled={reveal.isPending}
                  onClick={() => (open ? hide(field.name) : reveal.mutate(field.name))}
                >
                  {open ? <EyeOffIcon /> : <EyeIcon />}
                  <span className="sr-only">
                    <Text id={open ? "document.hide" : "document.reveal"} values={{ label }} />
                  </span>
                </Button>
              ) : null}
              {canShowPage ? (
                <Button variant="ghost" size="icon-sm" onClick={() => onShow(field)}>
                  <ScanSearchIcon />
                  <span className="sr-only">
                    <Text id="document.showOnPage" values={{ label }} />
                  </span>
                </Button>
              ) : null}
            </li>
          );
        })}
      </ul>
    </>
  );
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
    <figure className="flex flex-col gap-2">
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
        <figcaption className="text-center text-xs text-muted-foreground">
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
  const decide = useMutation({
    mutationFn: async (body: Schemas["DecisionIn"]) =>
      dataOf(
        await api.POST("/api/v1/supervision/documents/{document_id}/decision", {
          params: { path: { document_id: documentId } },
          body,
        }),
      ).status,
    onSettled: () => {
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
    <Card size="sm">
      <CardHeader>
        <h2>
          <CardTitle>
            <Text id="decision.title" />
          </CardTitle>
        </h2>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {result !== undefined ? (
          <Notice kind="status">
            <Text id="decision.done" /> <Code prefix="status" code={result} />
          </Notice>
        ) : null}
        {problem ? (
          <Notice>
            <Text
              id={messageId(`supervision.error.${codeOf(problem)}`, "supervision.error.other")}
            />
          </Notice>
        ) : null}
        <div className="flex flex-wrap gap-2">
          {marked ? (
            <>
              <Button
                disabled={decide.isPending}
                onClick={() => decide.mutate({ decision: "rekey" })}
              >
                <Text id="decision.rekey" />
              </Button>
              <Button
                variant="outline"
                disabled={decide.isPending}
                onClick={() => decide.mutate({ decision: "accept" })}
              >
                <Text id="decision.accept" />
              </Button>
            </>
          ) : null}
          {failed ? (
            <Button disabled={retry.isPending} onClick={() => retry.mutate()}>
              <Text id="decision.retry" />
            </Button>
          ) : null}
          <AlertDialog onOpenChange={(opening) => opening && setReason("")}>
            <AlertDialogTrigger
              render={<Button variant="destructive" disabled={decide.isPending} />}
            >
              <Text id="decision.reject" />
            </AlertDialogTrigger>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>
                  <Text id="decision.rejectConfirm" />
                </AlertDialogTitle>
                <AlertDialogDescription>
                  <Text id="decision.rejectAbout" />
                </AlertDialogDescription>
              </AlertDialogHeader>
              <Field>
                <FieldLabel htmlFor="reject-reason">
                  <Text id="decision.rejectReason" />
                </FieldLabel>
                <Choose
                  id="reject-reason"
                  value={reason}
                  placeholder={text("decision.rejectChoose")}
                  choices={REJECT_REASONS.map((r) => ({
                    value: r,
                    label: text(messageId(`rejectReason.${r}`, "code.unknown"), { code: r }),
                  }))}
                  onChange={(next) => setReason(next as RejectReason | "")}
                />
              </Field>
              <AlertDialogFooter>
                <AlertDialogCancel>
                  <Text id="align.cancel" />
                </AlertDialogCancel>
                <AlertDialogCancel
                  variant="destructive"
                  disabled={reason === ""}
                  onClick={() => {
                    if (reason !== "") {
                      decide.mutate({ decision: "reject", reason });
                    }
                  }}
                >
                  <Text id="decision.reject" />
                </AlertDialogCancel>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        </div>
      </CardContent>
    </Card>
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
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        set.mutate();
      }}
    >
      <Field>
        <FieldLabel htmlFor="priority">
          <Text id="priority.label" />
        </FieldLabel>
        <div className="flex gap-2">
          <Choose
            id="priority"
            className="w-20"
            value={String(priority)}
            choices={PRIORITIES.map((n) => ({ value: String(n), label: String(n) }))}
            onChange={(next) => setPriority(Number(next))}
          />
          <Button type="submit" variant="outline" disabled={set.isPending}>
            <Text id="priority.set" />
          </Button>
        </div>
      </Field>
      {set.isSuccess ? (
        <Notice kind="status">
          <Text id="priority.done" values={{ tasks: set.data }} />
        </Notice>
      ) : null}
      {set.isError ? (
        <Notice>
          <Text
            id={messageId(`supervision.error.${codeOf(set.error)}`, "supervision.error.other")}
          />
        </Notice>
      ) : null}
    </form>
  );
}
