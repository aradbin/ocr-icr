import { useQuery } from "@tanstack/react-query";
import {
  ChevronRightIcon,
  CircleCheckIcon,
  CircleIcon,
  RedoDotIcon,
  XIcon,
  ZoomInIcon,
  ZoomOutIcon,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { Button, buttonVariants } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { Notice } from "../app/parts";
import { useLabel } from "../i18n/locale";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { regionPoints } from "../supervision/homography";
import { PageSvg, usePageImage } from "../supervision/pageImage";
import { CONTENT_QUERY, codeOf, dataOf } from "../supervision/query";

type Form = Schemas["KeyingFormOut"];
type Field = Form["fields"][number];
type FormPage = Form["pages"][number];
export type Outcome = "done" | "skipped";

/**
 * The form around the field being keyed (ADR 0048): what there is to key, how far it is, and the
 * page with the field outlined. No values: not the reading, nor what anyone typed. The form and
 * each page are audited views, loaded once per form.
 */
export function FormPanel({
  documentId,
  taskId,
  fieldName,
  outcomeOf,
  onUsed,
}: {
  documentId: string;
  /** A task held on this document: it opens the form and its pages. */
  taskId: string;
  fieldName: string;
  /** What this person has done with a field since the form was loaded. */
  outcomeOf: (field: string) => Outcome | undefined;
  /** After a click here: the entry box takes the keyboard back. */
  onUsed: () => void;
}) {
  const api = useApi();
  const form = useQuery({
    queryKey: ["review", "form", documentId],
    queryFn: async () =>
      dataOf(
        await api.GET("/api/v1/review/tasks/{task_id}/form", {
          params: { path: { task_id: taskId } },
        }),
      ),
    ...CONTENT_QUERY,
    gcTime: 0, // the panel is mounted per form
  });
  if (form.isError) {
    return (
      <div className="p-4 lg:col-span-2">
        <Notice>
          <Text id={messageId(`document.error.${codeOf(form.error)}`, "document.error.other")} />
        </Notice>
      </div>
    );
  }
  if (!form.data) {
    return (
      <div className="hidden p-4 lg:col-span-2 lg:block">
        <Skeleton className="h-full w-full" />
      </div>
    );
  }
  const fields = form.data.fields.map((f) => ({ ...f, state: outcomeOf(f.name) ?? f.state }));
  return (
    <>
      <FieldList form={form.data} fields={fields} fieldName={fieldName} />
      <Scan form={form.data} taskId={taskId} fieldName={fieldName} onUsed={onUsed} />
    </>
  );
}

function FieldList({
  form,
  fields,
  fieldName,
}: {
  form: Form;
  fields: readonly Field[];
  fieldName: string;
}) {
  const labelOf = useLabel();
  const list = useRef<HTMLUListElement>(null);
  // biome-ignore lint/correctness/useExhaustiveDependencies: follows the current field
  useEffect(() => {
    const item = list.current?.querySelector<HTMLElement>("[aria-current]");
    bringIntoView(list.current, item);
  }, [fieldName]);
  const done = fields.filter((f) => f.state === "done").length;
  return (
    <section
      aria-labelledby="form-panel-title"
      className="order-first flex min-h-0 flex-col border-b bg-sidebar lg:order-none lg:border-r lg:border-b-0"
    >
      <div className="flex flex-col gap-2 px-4 py-3 lg:border-b">
        <div className="flex items-baseline justify-between gap-2 text-sm">
          <h2 id="form-panel-title" className="font-medium">
            <Text id="document.number" values={{ number: String(form.number) }} />
          </h2>
          <span className="text-muted-foreground tabular-nums">
            <Text id="review.form.progress" values={{ done, total: fields.length }} />
          </span>
        </div>
        <Progress aria-labelledby="form-panel-title" value={done} max={fields.length} />
        {form.second ? (
          <p className="text-xs text-muted-foreground">
            <Text id="review.form.second" />
          </p>
        ) : null}
      </div>
      <ul ref={list} className="relative hidden min-h-0 flex-1 overflow-y-auto p-2 lg:block">
        {fields.map((field) => {
          const current = field.name === fieldName;
          return (
            <li
              key={field.name}
              aria-current={current ? "true" : undefined}
              className={`flex items-center gap-2 rounded-md px-2 py-1 text-sm transition-colors aria-current:bg-sidebar-accent aria-current:font-medium ${
                current || field.state === "done" ? "" : "text-muted-foreground"
              }`}
            >
              {current ? (
                <ChevronRightIcon className="size-3.5 shrink-0" />
              ) : field.state === "done" ? (
                <CircleCheckIcon className="size-3.5 shrink-0 text-blue-600 dark:text-blue-400" />
              ) : field.state === "skipped" ? (
                <RedoDotIcon className="size-3.5 shrink-0" />
              ) : (
                <CircleIcon className="size-3.5 shrink-0 opacity-50" />
              )}
              <span className="truncate">{labelOf(field)}</span>
              <span className="sr-only">
                <Text id={messageId(`review.form.state.${field.state}`, "code.unknown")} />
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function Scan({
  form,
  taskId,
  fieldName,
  onUsed,
}: {
  form: Form;
  taskId: string;
  fieldName: string;
  onUsed: () => void;
}) {
  const field = form.fields.find((f) => f.name === fieldName) ?? null;
  const own = field?.page ?? form.pages[0]?.number ?? 1;
  /** Another page the person turned to, until the next field. */
  const [turned, setTurned] = useState<{ field: string; page: number } | null>(null);
  const shown = turned?.field === fieldName ? turned.page : own;
  const [zoom, setZoom] = useState(false);
  const [opened, setOpened] = useState<readonly number[]>([]);
  if (!opened.includes(shown)) {
    setOpened([...opened, shown]); // pages stay loaded: each load is an audited view
  }
  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: gives the keyboard back to the entry box
    // biome-ignore lint/a11y/useKeyWithClickEvents: only after a click
    <div className="flex min-h-0 min-w-0 flex-col bg-muted/60" onClick={onUsed}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-y bg-background px-3 py-1.5 lg:border-t-0">
        <Tabs
          value={shown}
          onValueChange={(page) => setTurned({ field: fieldName, page: Number(page) })}
        >
          <TabsList>
            {form.pages.map((page) => (
              <TabsTrigger key={page.number} value={page.number}>
                <Text id="review.form.page" values={{ number: page.number }} />
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <div className="flex gap-1">
          <Button variant="ghost" size="sm" aria-pressed={zoom} onClick={() => setZoom(!zoom)}>
            {zoom ? <ZoomOutIcon /> : <ZoomInIcon />}
            <Text id="review.form.zoom" />
          </Button>
          <Link to="/" className={buttonVariants({ variant: "ghost", size: "sm" })}>
            <XIcon />
            <Text id="review.form.leave" />
          </Link>
        </div>
      </div>
      {form.pages
        .filter((page) => opened.includes(page.number))
        .map((page) => (
          <ScannedPage
            key={page.number}
            documentId={form.document_id}
            page={page}
            taskId={taskId}
            field={field?.page === page.number ? field : null}
            hidden={page.number !== shown}
            zoom={zoom}
          />
        ))}
    </div>
  );
}

function ScannedPage({
  documentId,
  page,
  taskId,
  field,
  hidden,
  zoom,
}: {
  documentId: string;
  page: FormPage;
  taskId: string;
  field: Field | null;
  hidden: boolean;
  zoom: boolean;
}) {
  const api = useApi();
  const text = useText();
  const { url, error } = usePageImage(["page-image", "form", documentId, page.number], () =>
    api.GET("/api/v1/review/tasks/{task_id}/form/pages/{number}", {
      params: { path: { task_id: taskId, number: page.number } },
      parseAs: "blob",
    }),
  );
  const pane = useRef<HTMLDivElement>(null);
  const region = field && page.homography ? regionPoints(page.homography, field.region) : null;
  // biome-ignore lint/correctness/useExhaustiveDependencies: follows the outlined field
  useEffect(() => {
    bringIntoView(pane.current, pane.current?.querySelector(".region"));
  }, [region, url, hidden, zoom]);
  return (
    <div
      ref={pane}
      hidden={hidden}
      className="relative min-h-0 flex-1 overflow-auto p-4 [&[hidden]]:hidden"
    >
      <div className={zoom ? "w-[180%] [&>svg]:max-w-none" : ""}>
        <PageSvg
          url={url}
          error={error}
          width={page.width_px}
          height={page.height_px}
          label={text("document.pageAlt", { number: page.number })}
        >
          {region !== null ? <polygon className="region" points={region} /> : null}
        </PageSvg>
      </div>
    </div>
  );
}

/** Scrolls ``pane``, and nothing around it, so that ``target`` is in its middle. */
function bringIntoView(pane: HTMLElement | null, target: Element | null | undefined): void {
  if (!pane || !target || typeof pane.scrollBy !== "function") {
    return;
  }
  const [outer, inner] = [pane.getBoundingClientRect(), target.getBoundingClientRect()];
  pane.scrollBy({
    top: inner.top + inner.height / 2 - (outer.top + outer.height / 2),
    left: inner.left + inner.width / 2 - (outer.left + outer.width / 2),
    behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
  });
}
