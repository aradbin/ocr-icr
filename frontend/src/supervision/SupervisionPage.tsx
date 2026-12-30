import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleAlertIcon, FileQuestionIcon, ListChecksIcon, ScaleIcon } from "lucide-react";
import { type ReactNode, useState } from "react";
import { FormattedNumber } from "react-intl";
import { Link, useOutletContext } from "react-router";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
import { Notice, PageBody, PageTitle, When } from "../app/parts";
import { can, type Session } from "../auth/session";
import { messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";
import { Code } from "./codes";
import { codeOf, dataOf } from "./query";
import { Reading } from "./Reading";

type Queue = Schemas["ExceptionOut"]["queue"];
type View = Schemas["OverviewOut"];
type Waiting = { count: number; oldest?: string | null };
const QUEUES: readonly Queue[] = ["review", "documents", "classification", "uploads", "pages"];
const REFRESH_MS = 30_000;

/**
 * Supervision (Phase 1 plan §5.14, ADR 0040): what is waiting where, the exception queues, and
 * who holds which task. Each part shows only with its permission; the server checks regardless.
 */
export function SupervisionPage() {
  const session = useOutletContext<Session>();
  return (
    <PageBody>
      <PageTitle title={<Text id="supervision.title" />}>
        <Text id="supervision.about" />
      </PageTitle>
      {can(session, "queue.manage") ? <Overview /> : null}
      {can(session, "exception.handle") ? <Queues counted={can(session, "queue.manage")} /> : null}
      {can(session, "queue.manage") ? <Reading /> : null}
      {can(session, "queue.manage") ? <Leases /> : null}
    </PageBody>
  );
}

function useOverview(enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: ["supervision", "overview"],
    queryFn: async () => dataOf(await api.GET("/api/v1/supervision/overview")),
    refetchInterval: REFRESH_MS,
    enabled,
  });
}

/** Several counts as one: their sum, and the oldest of what is waiting. */
export function together(parts: readonly Waiting[]): { count: number; oldest: string | null } {
  const waiting = parts.filter((p) => p.count > 0 && p.oldest).map((p) => p.oldest as string);
  return {
    count: parts.reduce((sum, p) => sum + p.count, 0),
    oldest: waiting.sort((x, y) => Date.parse(x) - Date.parse(y))[0] ?? null,
  };
}

function Overview() {
  const overview = useOverview();
  if (overview.isPending) {
    return <Skeleton className="h-28 w-full rounded-xl" />;
  }
  if (overview.isError) {
    return <ErrorPanel error={overview.error} retry={() => void overview.refetch()} />;
  }
  const view = overview.data;
  const tasks = (kind: string) => view.tasks.filter((t) => t.queue === kind);
  const taken = (kind: string) => together(tasks(kind).filter((t) => t.state === "leased")).count;
  return (
    <section aria-labelledby="overview-title">
      <h2 id="overview-title" className="sr-only">
        <Text id="supervision.overview.title" />
      </h2>
      <ul className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Count
          label={<Text id="supervision.count.stopped" />}
          icon={<CircleAlertIcon className="size-4 text-red-600 dark:text-red-400" />}
          of={together([...view.review_exceptions, ...view.documents])}
        />
        <Count
          label={<Text id="supervision.count.check" />}
          icon={<ListChecksIcon className="size-4 text-blue-600 dark:text-blue-400" />}
          of={together(tasks("key"))}
          taken={taken("key")}
        />
        <Count
          label={<Text id="supervision.count.settle" />}
          icon={<ScaleIcon className="size-4 text-amber-600 dark:text-amber-400" />}
          of={together(tasks("adjudicate"))}
          taken={taken("adjudicate")}
        />
        <Count
          label={<Text id="supervision.count.pages" />}
          icon={<FileQuestionIcon className="size-4 text-muted-foreground" />}
          of={together([view.classification])}
        />
      </ul>
    </section>
  );
}

function Count({
  label,
  icon,
  of,
  taken = 0,
}: {
  label: ReactNode;
  icon: ReactNode;
  of: { count: number; oldest: string | null };
  taken?: number;
}) {
  return (
    <li>
      <Card size="sm" className="h-full gap-1.5">
        <CardHeader className="flex items-center justify-between">
          <h3 className="text-sm text-muted-foreground">{label}</h3>
          {icon}
        </CardHeader>
        <CardContent>
          <p className="text-2xl font-semibold tabular-nums">
            <FormattedNumber value={of.count} />
          </p>
          <p className="text-xs text-muted-foreground">
            {of.oldest !== null ? (
              <Text id="supervision.count.oldest" values={{ at: new Date(of.oldest) }} />
            ) : (
              <Text id="supervision.count.none" />
            )}
          </p>
          {taken > 0 ? (
            <p className="text-xs text-muted-foreground">
              <Text id="supervision.count.taken" values={{ count: taken }} />
            </p>
          ) : null}
        </CardContent>
      </Card>
    </li>
  );
}

/** How many wait in a queue, and why: from the overview, for those who may see it. */
function inQueue(
  view: View,
  queue: Queue,
): { count: number; why: { key: string; why: ReactNode; count: number }[] } {
  if (queue === "review") {
    return {
      count: together(view.review_exceptions).count,
      why: view.review_exceptions.map((e) => ({
        key: e.state ?? "",
        why: <Code prefix="reason" code={e.state} />,
        count: e.count,
      })),
    };
  }
  if (queue === "documents") {
    return {
      count: together(view.documents).count,
      why: view.documents.map((d) => ({
        key: `${d.state}:${d.reason}`,
        why: <Why state={d.state} reason={d.reason} />,
        count: d.count,
      })),
    };
  }
  const one = {
    classification: view.classification,
    uploads: view.refused_uploads,
    pages: view.refused_pages,
  }[queue];
  return { count: one.count, why: [] };
}

function Why({ state, reason }: { state: string | null; reason: string | null }) {
  return (
    <>
      <Code prefix="status" code={state} />
      {state && reason ? " · " : null}
      <Code prefix="reason" code={reason} />
    </>
  );
}

function Queues({ counted }: { counted: boolean }) {
  const api = useApi();
  const [queue, setQueue] = useState<Queue>("review");
  const list = useInfiniteQuery({
    queryKey: ["supervision", "exceptions", queue],
    queryFn: async ({ pageParam }) =>
      dataOf(
        await api.GET("/api/v1/supervision/exceptions", {
          params: { query: { queue, ...(pageParam ? { cursor: pageParam } : {}) } },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    refetchInterval: REFRESH_MS,
  });
  const overview = useOverview(counted);
  const waiting = overview.data ? inQueue(overview.data, queue) : null;
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Card>
      <CardHeader>
        <h2>
          <CardTitle>
            <Text id="supervision.queues.title" />
          </CardTitle>
        </h2>
        <CardDescription>
          <Text id="supervision.queues.about" />
        </CardDescription>
      </CardHeader>
      <CardContent>
        <Tabs value={queue} onValueChange={(next) => setQueue(next as Queue)}>
          <div className="no-scrollbar overflow-x-auto">
            <TabsList>
              {QUEUES.map((q) => (
                <TabsTrigger key={q} value={q}>
                  <Text
                    id={messageId(`supervision.queue.${q}`, "code.unknown")}
                    values={{ code: q }}
                  />
                  {overview.data && inQueue(overview.data, q).count > 0 ? (
                    <Badge variant="gray" aria-hidden="true">
                      <FormattedNumber value={inQueue(overview.data, q).count} />
                    </Badge>
                  ) : null}
                </TabsTrigger>
              ))}
            </TabsList>
          </div>
          <TabsContent value={queue} className="flex flex-col gap-3 pt-1">
            {waiting && waiting.why.length > 0 ? (
              <ul className="flex flex-wrap gap-1.5">
                {waiting.why.map(({ key, why, count }) => (
                  <li key={key}>
                    <Badge variant="red">
                      {why}: <FormattedNumber value={count} />
                    </Badge>
                  </li>
                ))}
              </ul>
            ) : null}
            {list.isError ? (
              <ErrorPanel error={list.error} retry={() => void list.refetch()} />
            ) : null}
            {list.isPending ? <Skeleton className="h-20 w-full" /> : null}
            {list.isSuccess && items.length === 0 ? (
              <p className="py-6 text-center text-sm text-muted-foreground">
                <Text id="supervision.queues.empty" />
              </p>
            ) : null}
            {items.length > 0 ? (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>
                      <Text id="supervision.queues.reason" />
                    </TableHead>
                    <TableHead>
                      <Text id="supervision.queues.since" />
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {items.map((item) => (
                    <TableRow key={item.id}>
                      <TableCell className="font-medium whitespace-normal">
                        <p>
                          <Why state={item.state} reason={item.reason} />
                        </p>
                        {item.queue === "uploads" || item.queue === "pages" ? (
                          <code className="text-xs break-all text-muted-foreground">{item.id}</code>
                        ) : (
                          <Link
                            className="underline underline-offset-4 hover:text-muted-foreground"
                            to={
                              item.queue === "classification"
                                ? `/supervision/pages/${item.id}/classify`
                                : `/supervision/documents/${item.id}`
                            }
                          >
                            <code className="text-xs break-all">{item.id}</code>
                          </Link>
                        )}
                      </TableCell>
                      <TableCell className="align-top">
                        <When at={item.since} />
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            ) : null}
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
      </CardContent>
    </Card>
  );
}

function Leases() {
  const api = useApi();
  const queries = useQueryClient();
  const leases = useInfiniteQuery({
    queryKey: ["supervision", "leases"],
    queryFn: async ({ pageParam }) =>
      dataOf(
        await api.GET("/api/v1/supervision/tasks", {
          params: { query: pageParam ? { cursor: pageParam } : {} },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    refetchInterval: REFRESH_MS,
  });
  const release = useMutation({
    mutationFn: async (taskId: string) => {
      const { response, error } = await api.POST("/api/v1/supervision/tasks/{task_id}/release", {
        params: { path: { task_id: taskId } },
      });
      if (!response.ok) {
        dataOf({ response, error });
      }
    },
    onSettled: () => queries.invalidateQueries({ queryKey: ["supervision"] }),
  });
  const items = leases.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Card>
      <CardHeader>
        <h2>
          <CardTitle>
            <Text id="supervision.leases.title" />
          </CardTitle>
        </h2>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {release.isError ? (
          <Notice>
            <Text
              id={messageId(
                `supervision.error.${codeOf(release.error)}`,
                "supervision.error.other",
              )}
            />
          </Notice>
        ) : null}
        {leases.isError ? <ErrorPanel error={leases.error} /> : null}
        {leases.isSuccess && items.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            <Text id="supervision.leases.empty" />
          </p>
        ) : null}
        {items.length > 0 ? (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>
                  <Text id="supervision.leases.field" />
                </TableHead>
                <TableHead>
                  <Text id="supervision.leases.holder" />
                </TableHead>
                <TableHead>
                  <Text id="supervision.leases.since" />
                </TableHead>
                <TableHead>
                  <Text id="supervision.leases.until" />
                </TableHead>
                <TableHead>
                  <span className="sr-only">
                    <Text id="supervision.leases.actions" />
                  </span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((task) => (
                <TableRow key={task.id}>
                  <TableCell>
                    <Text
                      id="supervision.leases.task"
                      values={{ kind: task.kind, field: task.field_name }}
                    />
                  </TableCell>
                  <TableCell>
                    <code className="text-xs">{task.holder}</code>
                  </TableCell>
                  <TableCell>
                    <When at={task.leased_at} />
                  </TableCell>
                  <TableCell>
                    <When at={task.lease_expires_at} />
                  </TableCell>
                  <TableCell>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={release.isPending}
                      onClick={() => release.mutate(task.id)}
                    >
                      <Text id="supervision.leases.release" />
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : null}
        {leases.hasNextPage ? (
          <Button variant="outline" size="sm" onClick={() => void leases.fetchNextPage()}>
            <Text id="supervision.more" />
          </Button>
        ) : null}
      </CardContent>
    </Card>
  );
}
