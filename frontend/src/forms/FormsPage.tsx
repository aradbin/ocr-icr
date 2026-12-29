import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { FilesIcon, SearchIcon, UploadIcon } from "lucide-react";
import { useState } from "react";
import { FormattedNumber } from "react-intl";
import { Link, useOutletContext } from "react-router";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { ErrorPanel } from "../app/pages";
import { PageBody, PageTitle, When } from "../app/parts";
import { can, type Session } from "../auth/session";
import { useLabel } from "../i18n/locale";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { Code, StatusBadge } from "../supervision/codes";
import { dataOf } from "../supervision/query";

type FormRow = Schemas["FormRowOut"];
type Stage = FormRow["stage"];
type Tab = Stage | "all";
const TABS: readonly Tab[] = [
  "all",
  "reading",
  "first_check",
  "second_check",
  "settle",
  "stopped",
  "finished",
  "rejected",
];
const REFRESH_MS = 30_000;

/** The digits typed, Bangla ones as Latin: form numbers are written in Latin digits. */
function digits(typed: string): string {
  return typed
    .replace(/[০-৯]/g, (digit) => String(digit.charCodeAt(0) - 0x09e6))
    .replace(/\D/g, "");
}

/**
 * The Forms list (ADR 0047): where every form is, and how far. Supervisors follow every form;
 * people who upload follow their own. It shows numbers and counts, never a value or a name.
 */
export function FormsPage() {
  const session = useOutletContext<Session>();
  const every = can(session, "queue.manage");
  const api = useApi();
  const text = useText();
  const [tab, setTab] = useState<Tab>("all");
  const [wanted, setWanted] = useState("");
  const number = Number.parseInt(wanted, 10) || null;
  const query = {
    ...(tab === "all" ? {} : { stage: tab }),
    ...(number === null ? {} : { number }),
  };
  const list = useInfiniteQuery({
    queryKey: ["forms", every, tab, number],
    queryFn: async ({ pageParam }) => {
      const params = { query: { ...query, ...(pageParam ? { cursor: pageParam } : {}) } };
      return dataOf(
        every
          ? await api.GET("/api/v1/documents", { params })
          : await api.GET("/api/v1/documents/mine", { params }),
      );
    },
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    refetchInterval: REFRESH_MS,
  });
  const stages = useQuery({
    queryKey: ["forms", every, "stages"],
    queryFn: async () =>
      dataOf(
        every
          ? await api.GET("/api/v1/documents/stages")
          : await api.GET("/api/v1/documents/mine/stages"),
      ),
    refetchInterval: REFRESH_MS,
  });
  const count = (stage: Tab) => stages.data?.find((s) => s.stage === stage)?.count ?? 0;
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const opens = can(session, "document.view");
  return (
    <PageBody>
      <PageTitle
        title={<Text id="forms.title" />}
        actions={
          can(session, "batch.upload") ? (
            <Link to="/upload" className={buttonVariants()}>
              <UploadIcon data-icon="inline-start" />
              <Text id="forms.upload" />
            </Link>
          ) : null
        }
      >
        <Text id={every ? "forms.about" : "forms.about.mine"} />
      </PageTitle>
      <Tabs value={tab} onValueChange={(next) => setTab(next as Tab)}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="no-scrollbar max-w-full overflow-x-auto">
            <TabsList>
              {TABS.map((t) => (
                <TabsTrigger key={t} value={t}>
                  <Text id={messageId(`stage.${t}`, "code.unknown")} values={{ code: t }} />
                  {count(t) > 0 ? (
                    <Badge variant="gray" aria-hidden="true">
                      <FormattedNumber value={count(t)} />
                    </Badge>
                  ) : null}
                </TabsTrigger>
              ))}
            </TabsList>
          </div>
          <div className="relative w-full sm:w-52">
            <SearchIcon className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              type="search"
              inputMode="numeric"
              autoComplete="off"
              maxLength={12}
              className="pl-8"
              aria-label={text("forms.find")}
              placeholder={text("forms.find")}
              value={wanted}
              onChange={(event) => setWanted(digits(event.target.value))}
            />
          </div>
        </div>
        <TabsContent value={tab} className="flex flex-col gap-3 pt-1">
          {list.isError ? (
            <ErrorPanel error={list.error} retry={() => void list.refetch()} />
          ) : null}
          {list.isPending ? <Skeleton className="h-40 w-full rounded-xl" /> : null}
          {list.isSuccess && items.length === 0 ? (
            <None filtered={tab !== "all" || !!number} />
          ) : null}
          {items.length > 0 ? <Rows items={items} opens={opens} /> : null}
          {list.hasNextPage ? (
            <Button
              variant="outline"
              className="w-fit"
              disabled={list.isFetchingNextPage}
              onClick={() => void list.fetchNextPage()}
            >
              <Text id="supervision.more" />
            </Button>
          ) : null}
        </TabsContent>
      </Tabs>
    </PageBody>
  );
}

function None({ filtered }: { filtered: boolean }) {
  return (
    <Empty className="border">
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <FilesIcon />
        </EmptyMedia>
        <EmptyTitle>
          <Text id={filtered ? "forms.none.filtered" : "forms.none"} />
        </EmptyTitle>
        <EmptyDescription>
          <Text id="forms.none.about" />
        </EmptyDescription>
      </EmptyHeader>
    </Empty>
  );
}

function Rows({ items, opens }: { items: FormRow[]; opens: boolean }) {
  const labelOf = useLabel();
  return (
    <Card className="py-0">
      <CardContent className="px-0">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="pl-4">
                <Text id="forms.number" />
              </TableHead>
              <TableHead className="hidden sm:table-cell">
                <Text id="forms.type" />
              </TableHead>
              <TableHead className="hidden md:table-cell">
                <Text id="forms.received" />
              </TableHead>
              <TableHead>
                <Text id="forms.stage" />
              </TableHead>
              <TableHead className="hidden md:table-cell">
                <Text id="forms.progress" />
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {items.map((form) => (
              <TableRow key={form.id}>
                <TableCell className="pl-4 align-top font-medium tabular-nums md:align-middle">
                  {opens && form.form_id !== null ? (
                    <Link
                      className="underline underline-offset-4 hover:text-muted-foreground"
                      to={`/supervision/documents/${form.id}`}
                    >
                      {form.number}
                    </Link>
                  ) : (
                    form.number
                  )}
                </TableCell>
                <TableCell className="hidden whitespace-normal sm:table-cell">
                  {form.title !== null ? (
                    labelOf({ label: form.title, label_bn: form.title_bn })
                  ) : (
                    <span className="text-muted-foreground">
                      <Text id="forms.type.unknown" />
                    </span>
                  )}
                </TableCell>
                <TableCell className="hidden md:table-cell">
                  <When at={form.created_at} />
                </TableCell>
                <TableCell className="whitespace-normal">
                  <StatusBadge prefix="stage" code={form.stage} />
                  <div className="pt-1.5 md:hidden">
                    <HowFar form={form} />
                  </div>
                </TableCell>
                <TableCell className="hidden whitespace-normal md:table-cell">
                  <HowFar form={form} />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

/** How far a form is in its stage, or why it stopped. */
function HowFar({ form }: { form: FormRow }) {
  const { stage, done, total } = form;
  if (stage === "stopped" || stage === "rejected") {
    return <Code prefix="reason" code={form.reason} />;
  }
  if (stage === "finished") {
    return (
      <Text
        id={form.sent ? "forms.sent" : "forms.notSent"}
        values={{ at: new Date(form.updated_at) }}
      />
    );
  }
  if (stage === "settle") {
    return <Text id="forms.differ" values={{ count: total ?? 0 }} />;
  }
  if (done === null || total === null) {
    return null;
  }
  const words = stage === "first_check" ? "forms.checked" : "forms.typedAgain";
  return (
    <div className="flex items-center gap-2.5">
      <Progress aria-hidden="true" className="w-20 shrink-0" value={done} max={total} />
      <Text id={words} values={{ done, total }} />
    </div>
  );
}
