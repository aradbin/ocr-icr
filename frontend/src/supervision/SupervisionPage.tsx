import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Link, useOutletContext } from "react-router";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { ErrorPanel } from "../app/pages";
import { can, type Session } from "../auth/session";
import { messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";
import { codeOf, dataOf } from "./query";

type Queue = Schemas["ExceptionOut"]["queue"];
const QUEUES: readonly Queue[] = ["review", "documents", "classification", "uploads"];
const REFRESH_MS = 30_000;

/**
 * Supervision (Phase 1 plan §5.14, ADR 0040): what is waiting where, the exception queues, and
 * who holds which task. Each part shows only with its permission; the server checks regardless.
 */
export function SupervisionPage() {
  const session = useOutletContext<Session>();
  return (
    <section className="supervision">
      <h1>
        <Text id="supervision.title" />
      </h1>
      {can(session, "queue.manage") ? <Overview /> : null}
      {can(session, "exception.handle") ? <Queues /> : null}
      {can(session, "queue.manage") ? <Leases /> : null}
    </section>
  );
}

const CODES = {
  status: (code: string) => `status.${code}`,
  reason: (code: string) => `reason.${code}`,
  fieldState: (code: string) => `fieldState.${code}`,
  mark: (code: string) => `mark.${code}`,
} as const;

/** A constant code from the server, translated; unknown codes are shown as they are (codes are
 * constants, never values). */
export function Code({
  prefix,
  code,
}: {
  prefix: keyof typeof CODES;
  code: string | null | undefined;
}) {
  if (code === null || code === undefined) {
    return null;
  }
  return <Text id={messageId(CODES[prefix](code), "code.unknown")} values={{ code }} />;
}

function When({ at }: { at: string | null | undefined }) {
  if (!at) {
    return <>—</>;
  }
  return <Text id="supervision.when" values={{ at: new Date(at) }} />;
}

function Overview() {
  const api = useApi();
  const overview = useQuery({
    queryKey: ["supervision", "overview"],
    queryFn: async () => dataOf(await api.GET("/api/v1/supervision/overview")),
    refetchInterval: REFRESH_MS,
  });
  if (overview.isPending) {
    return <Text id="app.loading" />;
  }
  if (overview.isError) {
    return <ErrorPanel error={overview.error} retry={() => void overview.refetch()} />;
  }
  const view = overview.data;
  const rows: { key: string; label: ReactNode; count: number; oldest: string | null }[] = [
    ...view.tasks.map((t) => ({
      key: `task:${t.queue}:${t.state}`,
      label: (
        <Text id="supervision.overview.task" values={{ kind: t.queue, state: t.state ?? "" }} />
      ),
      count: t.count,
      oldest: t.oldest,
    })),
    ...view.review_exceptions.map((e) => ({
      key: `exception:${e.state}`,
      label: <Code prefix="reason" code={e.state} />,
      count: e.count,
      oldest: e.oldest,
    })),
    ...view.documents.map((d) => ({
      key: `document:${d.state}:${d.reason}`,
      label: (
        <>
          <Code prefix="status" code={d.state} />
          {d.reason ? " · " : null}
          <Code prefix="reason" code={d.reason} />
        </>
      ),
      count: d.count,
      oldest: d.oldest,
    })),
    {
      key: "classification",
      label: <Text id="supervision.overview.classification" />,
      count: view.classification.count,
      oldest: view.classification.oldest,
    },
    {
      key: "uploads",
      label: <Text id="supervision.overview.uploads" />,
      count: view.refused_uploads.count,
      oldest: view.refused_uploads.oldest,
    },
  ];
  return (
    <section aria-labelledby="overview-title">
      <h2 id="overview-title">
        <Text id="supervision.overview.title" />
      </h2>
      <table className="files">
        <thead>
          <tr>
            <th>
              <Text id="supervision.overview.what" />
            </th>
            <th>
              <Text id="supervision.overview.count" />
            </th>
            <th>
              <Text id="supervision.overview.oldest" />
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <td>{row.label}</td>
              <td>{row.count}</td>
              <td>
                <When at={row.oldest} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Queues() {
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
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section aria-labelledby="queues-title">
      <h2 id="queues-title">
        <Text id="supervision.queues.title" />
      </h2>
      <div className="tabs">
        {QUEUES.map((q) => (
          <button
            key={q}
            type="button"
            className={q === queue ? "button" : "button quiet"}
            aria-pressed={q === queue}
            onClick={() => setQueue(q)}
          >
            <Text id={messageId(`supervision.queue.${q}`, "code.unknown")} values={{ code: q }} />
          </button>
        ))}
      </div>
      {list.isError ? <ErrorPanel error={list.error} retry={() => void list.refetch()} /> : null}
      {list.isSuccess && items.length === 0 ? (
        <p className="muted">
          <Text id="supervision.queues.empty" />
        </p>
      ) : null}
      {items.length > 0 ? (
        <table className="files">
          <thead>
            <tr>
              <th>
                <Text id="supervision.queues.item" />
              </th>
              <th>
                <Text id="supervision.queues.reason" />
              </th>
              <th>
                <Text id="supervision.queues.since" />
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.id}>
                <td>
                  {item.queue === "review" || item.queue === "documents" ? (
                    <Link to={`/supervision/documents/${item.id}`}>
                      <code>{item.id}</code>
                    </Link>
                  ) : (
                    <code>{item.id}</code>
                  )}
                </td>
                <td>
                  {item.state ? (
                    <>
                      <Code prefix="status" code={item.state} />
                      {item.reason ? " · " : null}
                    </>
                  ) : null}
                  <Code prefix="reason" code={item.reason} />
                </td>
                <td>
                  <When at={item.since} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {list.hasNextPage ? (
        <button
          type="button"
          className="button quiet"
          disabled={list.isFetchingNextPage}
          onClick={() => void list.fetchNextPage()}
        >
          <Text id="supervision.more" />
        </button>
      ) : null}
    </section>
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
    <section aria-labelledby="leases-title">
      <h2 id="leases-title">
        <Text id="supervision.leases.title" />
      </h2>
      {release.isError ? (
        <p className="notice" role="alert">
          <Text
            id={messageId(`supervision.error.${codeOf(release.error)}`, "supervision.error.other")}
          />
        </p>
      ) : null}
      {leases.isError ? <ErrorPanel error={leases.error} /> : null}
      {leases.isSuccess && items.length === 0 ? (
        <p className="muted">
          <Text id="supervision.leases.empty" />
        </p>
      ) : null}
      {items.length > 0 ? (
        <table className="files">
          <thead>
            <tr>
              <th>
                <Text id="supervision.leases.field" />
              </th>
              <th>
                <Text id="supervision.leases.holder" />
              </th>
              <th>
                <Text id="supervision.leases.since" />
              </th>
              <th>
                <Text id="supervision.leases.until" />
              </th>
              <th>
                <span className="sr-only">
                  <Text id="supervision.leases.actions" />
                </span>
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((task) => (
              <tr key={task.id}>
                <td>
                  <Text
                    id="supervision.leases.task"
                    values={{ kind: task.kind, field: task.field_name }}
                  />
                </td>
                <td>
                  <code>{task.holder}</code>
                </td>
                <td>
                  <When at={task.leased_at} />
                </td>
                <td>
                  <When at={task.lease_expires_at} />
                </td>
                <td>
                  <button
                    type="button"
                    className="button quiet"
                    disabled={release.isPending}
                    onClick={() => release.mutate(task.id)}
                  >
                    <Text id="supervision.leases.release" />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {leases.hasNextPage ? (
        <button type="button" className="button quiet" onClick={() => void leases.fetchNextPage()}>
          <Text id="supervision.more" />
        </button>
      ) : null}
    </section>
  );
}
