import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { FormattedNumber } from "react-intl";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { ErrorPanel } from "../app/pages";
import { useLabel } from "../i18n/locale";
import { type MessageId, messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";
import { dataOf } from "./query";

const DAYS = [1, 7] as const;
const REFRESH_MS = 5 * 60_000;

/** How well the computer read the forms finished lately, per kind of value and for each critical
 * one. Counts only: no percentages, which say little about a few forms. */
export function Reading() {
  const api = useApi();
  const labelOf = useLabel();
  const [days, setDays] = useState<number>(1);
  const report = useQuery({
    queryKey: ["supervision", "reading", days],
    queryFn: async () =>
      dataOf(await api.GET("/api/v1/supervision/reading", { params: { query: { days } } })),
    refetchInterval: REFRESH_MS,
  });
  const forms = new Set(report.data?.critical.map((c) => c.form_id));
  return (
    <Card>
      <CardHeader>
        <h2>
          <CardTitle>
            <Text id="reading.title" />
          </CardTitle>
        </h2>
        <CardDescription>
          <Text id="reading.about" />
        </CardDescription>
        <CardAction>
          <Tabs value={days} onValueChange={(next) => setDays(Number(next))}>
            <TabsList>
              {DAYS.map((n) => (
                <TabsTrigger key={n} value={n}>
                  <Text id="reading.days" values={{ days: n }} />
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        </CardAction>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {report.isError ? (
          <ErrorPanel error={report.error} retry={() => void report.refetch()} />
        ) : report.data === undefined ? (
          <Skeleton className="h-40 w-full" />
        ) : report.data.documents === 0 ? (
          <p className="text-sm text-muted-foreground">
            <Text id="reading.none" />
          </p>
        ) : (
          <>
            <p className="text-sm text-muted-foreground">
              <Text id="reading.documents" values={{ count: report.data.documents }} />
            </p>
            <div className="grid items-start gap-6 xl:grid-cols-2">
              <Counts
                heading="reading.kind"
                rows={report.data.types.map((t) => ({
                  key: t.type,
                  name: (
                    <Text
                      id={messageId(`reading.type.${t.type}`, "code.unknown")}
                      values={{ code: t.type }}
                    />
                  ),
                  counts: t,
                }))}
              />
              {report.data.critical.length > 0 ? (
                <Counts
                  heading="reading.critical"
                  rows={report.data.critical.map((c) => ({
                    key: `${c.form_id} ${c.label}`,
                    name: (
                      <>
                        {labelOf(c)}
                        {forms.size > 1 ? (
                          <span className="block text-xs text-muted-foreground">{c.form_id}</span>
                        ) : null}
                      </>
                    ),
                    counts: c,
                  }))}
                />
              ) : null}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

function Counts({
  heading,
  rows,
}: {
  heading: MessageId;
  rows: {
    key: string;
    name: ReactNode;
    counts: Pick<Schemas["TypeReadingOut"], "right" | "wrong" | "unread">;
  }[];
}) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>
            <Text id={heading} />
          </TableHead>
          {(["right", "wrong", "unread"] as const).map((n) => (
            <TableHead key={n} className="text-right whitespace-normal">
              <Text id={`reading.${n}`} />
            </TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map(({ key, name, counts }) => (
          <TableRow key={key}>
            <TableCell className="whitespace-normal">{name}</TableCell>
            {[counts.right, counts.wrong, counts.unread].map((n, i) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: the columns are fixed
              <TableCell key={i} className="text-right tabular-nums">
                <FormattedNumber value={n} />
              </TableCell>
            ))}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
