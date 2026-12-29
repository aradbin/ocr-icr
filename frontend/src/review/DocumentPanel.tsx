import { useQuery } from "@tanstack/react-query";
import { useApi } from "../api/context";
import { Loading } from "../app/pages";
import { Notice } from "../app/parts";
import { useLabel } from "../i18n/locale";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { FieldValue } from "../supervision/FieldValue";
import { regionPoints } from "../supervision/homography";
import { PageSvg, usePageImage } from "../supervision/pageImage";
import { CONTENT_QUERY, codeOf, dataOf } from "../supervision/query";

/**
 * Document mode for an adjudicator (plan §5.14, ADR 0030): the other fields of the document being
 * adjudicated, masked by class, and the field's page with the field outlined, to judge it in
 * context. Both are audited views, loaded once, only when asked for (Alt+D).
 */
export function DocumentPanel({ taskId, fieldName }: { taskId: string; fieldName: string }) {
  const api = useApi();
  const text = useText();
  const labelOf = useLabel();
  const path = { params: { path: { task_id: taskId } } };
  const doc = useQuery({
    queryKey: ["review", "document", taskId],
    queryFn: async () => dataOf(await api.GET("/api/v1/review/tasks/{task_id}/document", path)),
    ...CONTENT_QUERY,
  });
  const { url, error } = usePageImage(["page-image", "task", taskId], () =>
    api.GET("/api/v1/review/tasks/{task_id}/page", { ...path, parseAs: "blob" }),
  );
  if (doc.isError) {
    return (
      <div className="p-4">
        <Notice>
          <Text id={messageId(`document.error.${codeOf(doc.error)}`, "document.error.other")} />
        </Notice>
      </div>
    );
  }
  if (!doc.data) {
    return <Loading />;
  }
  const field = doc.data.fields.find((f) => f.name === fieldName) ?? null;
  const page = doc.data.pages.find((p) => p.form_page === field?.page) ?? null;
  const region =
    field !== null && page?.homography ? regionPoints(page.homography, field.region) : null;
  return (
    <section
      className="flex min-h-0 flex-col-reverse lg:grid lg:grid-cols-[14rem_minmax(0,1fr)]"
      aria-labelledby="document-panel-title"
    >
      <div className="relative border-t bg-sidebar p-2 lg:overflow-y-auto lg:border-t-0 lg:border-r">
        <h2
          id="document-panel-title"
          className="px-2 py-1 text-xs font-medium text-muted-foreground"
        >
          <Text id="review.document.title" />
        </h2>
        <ul>
          {doc.data.fields.map((f) => (
            <li
              key={f.name}
              className="rounded-md px-2 py-1.5 text-sm aria-current:bg-amber-100 dark:aria-current:bg-amber-950"
              aria-current={f.name === fieldName ? "true" : undefined}
            >
              <p>{labelOf(f)}</p>
              <p className="text-xs break-words text-muted-foreground">
                <FieldValue field={f} />
              </p>
            </li>
          ))}
        </ul>
      </div>
      {page !== null ? (
        <figure className="relative flex flex-col gap-2 bg-muted/60 p-4 lg:overflow-y-auto">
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
      ) : null}
    </section>
  );
}
