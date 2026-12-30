import { useQuery } from "@tanstack/react-query";
import { Skeleton } from "@/components/ui/skeleton";
import { useApi } from "../api/context";
import { Notice, When } from "../app/parts";
import { Text } from "../i18n/Text";
import { Code } from "./codes";
import { dataOf } from "./query";

/** What happened to a form, oldest first, with every download and who took it. No values. */
export function History({ documentId }: { documentId: string }) {
  const api = useApi();
  const history = useQuery({
    queryKey: ["supervision", "document", documentId, "history"],
    queryFn: async () =>
      dataOf(
        await api.GET("/api/v1/supervision/documents/{document_id}/history", {
          params: { path: { document_id: documentId } },
        }),
      ),
  });
  if (history.isError) {
    return (
      <Notice>
        <Text id="document.history.error" />
      </Notice>
    );
  }
  if (history.data === undefined) {
    return <Skeleton className="h-40 w-full" />;
  }
  return (
    <ol className="flex flex-col">
      {history.data.map((event) => (
        <li key={`${event.kind} ${event.at}`} className="group flex gap-3 text-sm">
          <span className="flex w-2 flex-col items-center" aria-hidden="true">
            <span className="mt-1.5 size-2 shrink-0 rounded-full bg-primary" />
            <span className="mt-1.5 w-px flex-1 bg-border group-last:hidden" />
          </span>
          <div className="min-w-0 flex-1 pb-3">
            <p>
              <Text id={`document.history.${event.kind}`} />
              {event.kind === "downloaded" ? (
                <span className="text-muted-foreground uppercase"> {event.reason}</span>
              ) : null}
            </p>
            {event.reason !== null && event.kind !== "downloaded" ? (
              <p className="text-xs text-muted-foreground">
                <Code prefix="reason" code={event.reason} />
              </p>
            ) : null}
            {event.user_id !== null ? (
              <p className="text-xs break-all text-muted-foreground">
                <Text id="document.history.by" values={{ user: event.user_id }} />
              </p>
            ) : null}
          </div>
          <span className="shrink-0 text-xs leading-5 text-muted-foreground">
            <When at={event.at} />
          </span>
        </li>
      ))}
    </ol>
  );
}
