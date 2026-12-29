import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, useParams } from "react-router";
import { Button, buttonVariants } from "@/components/ui/button";
import { Field, FieldLabel, FieldLegend, FieldSet } from "@/components/ui/field";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { ErrorPanel, Loading } from "../app/pages";
import { Choose, Notice } from "../app/parts";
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
    <div className="flex flex-1 flex-col lg:grid lg:h-[calc(100svh-3rem)] lg:flex-none lg:grid-rows-[minmax(0,1fr)] lg:grid-cols-[minmax(0,1fr)_24rem]">
      <div className="relative bg-muted/60 p-4 lg:overflow-y-auto">
        {error !== null ? <ErrorPanel error={error} /> : null}
        {url !== null ? (
          <img
            className="mx-auto block w-full max-w-3xl rounded-sm bg-white shadow-sm ring-1 ring-foreground/10"
            src={url}
            alt={text("classify.pageAlt")}
          />
        ) : error === null ? (
          <Loading />
        ) : null}
      </div>
      <div className="relative flex flex-col gap-4 border-t p-4 lg:overflow-y-auto lg:border-t-0 lg:border-l">
        <h1 className="font-heading text-base font-medium">
          <Text id="classify.title" />
        </h1>
        {classify.isSuccess ? (
          <>
            <Notice kind="status">
              <Text id={classify.data ? "classify.done.assembled" : "classify.done.waiting"} />
            </Notice>
            <Link className={buttonVariants({ className: "w-fit" })} to="/supervision">
              <Text id="classify.back" />
            </Link>
          </>
        ) : (
          <form className="flex flex-col gap-4" onSubmit={submit}>
            <FieldSet>
              <FieldLegend variant="label" id="classify-kind">
                <Text id="classify.kind" />
              </FieldLegend>
              <RadioGroup
                aria-labelledby="classify-kind"
                value={kind}
                onValueChange={(next) => setKind(next as Kind)}
              >
                {KINDS.map((k) => (
                  <Field key={k} orientation="horizontal">
                    <RadioGroupItem id={`kind-${k}`} value={k} />
                    <FieldLabel htmlFor={`kind-${k}`} className="font-normal">
                      <Text
                        id={messageId(`classify.kind.${k}`, "code.unknown")}
                        values={{ code: k }}
                      />
                    </FieldLabel>
                  </Field>
                ))}
              </RadioGroup>
            </FieldSet>
            {kind === "form_page" ? (
              <>
                <Field>
                  <FieldLabel htmlFor="classify-form">
                    <Text id="classify.form" />
                  </FieldLabel>
                  <Choose
                    id="classify-form"
                    value={form}
                    placeholder={text("classify.form.choose")}
                    choices={(forms.data ?? []).map((f) => ({
                      value: `${f.form_id}@${f.version}`,
                      label: text("classify.formOption", { title: f.title, version: f.version }),
                    }))}
                    onChange={(next) => {
                      setForm(next);
                      setNumber(1);
                    }}
                  />
                </Field>
                <Field data-disabled={chosen === null}>
                  <FieldLabel htmlFor="classify-page">
                    <Text id="classify.formPage" />
                  </FieldLabel>
                  <Choose
                    id="classify-page"
                    value={chosen === null ? "" : String(number)}
                    disabled={chosen === null}
                    choices={(chosen?.pages ?? []).map((p) => ({
                      value: String(p.number),
                      label: text("document.page", { number: p.number }),
                    }))}
                    onChange={(next) => setNumber(Number(next))}
                  />
                </Field>
              </>
            ) : null}
            {classify.isError ? (
              <Notice>
                <Text
                  id={messageId(`classify.error.${codeOf(classify.error)}`, "classify.error.other")}
                />
              </Notice>
            ) : null}
            <div className="flex gap-2">
              <Button
                type="submit"
                disabled={classify.isPending || (kind === "form_page" && chosen === null)}
              >
                <Text id="classify.submit" />
              </Button>
              <Link className={buttonVariants({ variant: "outline" })} to="/supervision">
                <Text id="align.cancel" />
              </Link>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
