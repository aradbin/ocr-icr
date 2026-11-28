import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, useParams } from "react-router";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { ErrorPanel } from "../app/pages";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { usePageImage } from "./pageImage";
import { codeOf, dataOf } from "./query";

type Kind = Schemas["PageKind"];
const KINDS: readonly Kind[] = ["form_page", "attachment", "blank", "reject"];

/**
 * Classifying a page by hand (plan §5.14, ADR 0040): identification could not tell which form
 * and page this is. The supervisor looks at the page and says what it is; once every page of the
 * upload is classified, the upload is put together into documents.
 */
export function ClassifyPage() {
  const { pageId = "" } = useParams();
  const api = useApi();
  const text = useText();
  const queries = useQueryClient();
  const forms = useQuery({
    queryKey: ["supervision", "forms"],
    queryFn: async () => dataOf(await api.GET("/api/v1/supervision/forms")),
  });
  const { url, error } = usePageImage(["page-image", pageId], () =>
    api.GET("/api/v1/supervision/pages/{page_id}/image", {
      params: { path: { page_id: pageId } },
      parseAs: "blob",
    }),
  );
  const [kind, setKind] = useState<Kind>("form_page");
  const [form, setForm] = useState("");
  const [number, setNumber] = useState(1);
  const chosen = forms.data?.find((f) => `${f.form_id}@${f.version}` === form) ?? null;

  const classify = useMutation({
    mutationFn: async () =>
      dataOf(
        await api.POST("/api/v1/supervision/pages/{page_id}/classification", {
          params: { path: { page_id: pageId } },
          body:
            kind === "form_page" && chosen !== null
              ? { kind, form_id: chosen.form_id, version: chosen.version, page: number }
              : { kind },
        }),
      ).assembly_queued,
    onSuccess: () => void queries.invalidateQueries({ queryKey: ["supervision"] }),
  });

  function submit(event: FormEvent): void {
    event.preventDefault();
    classify.mutate();
  }

  return (
    <section className="classify">
      <h1>
        <Text id="classify.title" />
      </h1>
      <p className="muted">
        <code>{pageId}</code>
      </p>
      <div className="split">
        <div>
          {error !== null ? <ErrorPanel error={error} /> : null}
          {url !== null ? (
            <img className="page" src={url} alt={text("classify.pageAlt")} />
          ) : error === null ? (
            <Text id="app.loading" />
          ) : null}
        </div>
        {classify.isSuccess ? (
          <div role="status" className="notice">
            <p>
              <Text id={classify.data ? "classify.done.assembled" : "classify.done.waiting"} />
            </p>
            <Link to="/supervision">
              <Text id="classify.back" />
            </Link>
          </div>
        ) : (
          <form className="card" onSubmit={submit}>
            <fieldset className="choices">
              <legend className="field-label">
                <Text id="classify.kind" />
              </legend>
              {KINDS.map((k) => (
                <label key={k}>
                  <input
                    type="radio"
                    name="kind"
                    value={k}
                    checked={kind === k}
                    onChange={() => setKind(k)}
                  />{" "}
                  <Text id={messageId(`classify.kind.${k}`, "code.unknown")} values={{ code: k }} />
                </label>
              ))}
            </fieldset>
            {kind === "form_page" ? (
              <>
                <label className="field-label" htmlFor="classify-form">
                  <Text id="classify.form" />
                </label>
                <select
                  id="classify-form"
                  value={form}
                  required
                  onChange={(event) => {
                    setForm(event.target.value);
                    setNumber(1);
                  }}
                >
                  <option value="">—</option>
                  {(forms.data ?? []).map((f) => (
                    <option key={`${f.form_id}@${f.version}`} value={`${f.form_id}@${f.version}`}>
                      {text("classify.formOption", { title: f.title, version: f.version })}
                    </option>
                  ))}
                </select>
                <label className="field-label" htmlFor="classify-page">
                  <Text id="classify.formPage" />
                </label>
                <select
                  id="classify-page"
                  value={number}
                  disabled={chosen === null}
                  onChange={(event) => setNumber(Number(event.target.value))}
                >
                  {(chosen?.pages ?? []).map((p) => (
                    <option key={p.number} value={p.number}>
                      {text("document.page", { number: p.number })}
                    </option>
                  ))}
                </select>
              </>
            ) : null}
            {classify.isError ? (
              <p className="notice" role="alert">
                <Text
                  id={messageId(`classify.error.${codeOf(classify.error)}`, "classify.error.other")}
                />
              </p>
            ) : null}
            <div className="actions">
              <button
                type="submit"
                className="button"
                disabled={classify.isPending || (kind === "form_page" && chosen === null)}
              >
                <Text id="classify.submit" />
              </button>
              <Link className="button quiet" to="/supervision">
                <Text id="align.cancel" />
              </Link>
            </div>
          </form>
        )}
      </div>
    </section>
  );
}
