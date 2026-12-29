import { useQuery } from "@tanstack/react-query";
import { useApi } from "../api/context";
import { useLabel } from "../i18n/locale";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { Code } from "../supervision/codes";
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
      <p className="notice" role="alert">
        <Text id={messageId(`document.error.${codeOf(doc.error)}`, "document.error.other")} />
      </p>
    );
  }
  if (!doc.data) {
    return <Text id="app.loading" />;
  }
  const field = doc.data.fields.find((f) => f.name === fieldName) ?? null;
  const page = doc.data.pages.find((p) => p.form_page === field?.page) ?? null;
  const region =
    field !== null && page?.homography ? regionPoints(page.homography, field.region) : null;
  return (
    <section className="document-panel" aria-labelledby="document-panel-title">
      <h2 id="document-panel-title">
        <Text id="review.document.title" />
      </h2>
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
          </tr>
        </thead>
        <tbody>
          {doc.data.fields.map((f) => (
            <tr
              key={f.name}
              className={f.name === fieldName ? "current" : undefined}
              aria-current={f.name === fieldName ? "true" : undefined}
            >
              <td>{labelOf(f)}</td>
              <td>
                {f.mark !== null ? (
                  <Code prefix="mark" code={f.mark} />
                ) : f.value === null ? (
                  <span className="muted">
                    <Text id="document.notFinal" />
                  </span>
                ) : typeof f.value === "boolean" ? (
                  <Text id={f.value ? "review.flag.ticked" : "review.flag.notTicked"} />
                ) : (
                  f.value
                )}
              </td>
              <td>
                <Code prefix="fieldState" code={f.state} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {page !== null ? (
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
      ) : null}
    </section>
  );
}
