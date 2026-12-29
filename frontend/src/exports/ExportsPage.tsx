import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { FormattedNumber } from "react-intl";
import { useOutletContext } from "react-router";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { Choose, Notice, PageBody, PageTitle } from "../app/parts";
import type { Session } from "../auth/session";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { StatusBadge } from "../supervision/codes";
import { codeOf, dataOf } from "../supervision/query";

type Change = Schemas["ChangeRequestOut"];

/** Approving needs a recent sign-in (ADR 0026): the IdP asks again, then comes back. */
const REAUTH_URL = "/api/v1/auth/login?reauth=true";

/** Midnight at the start of a local calendar day (``YYYY-MM-DD``), as an ISO instant. */
export function startOfDay(day: string): string {
  return new Date(`${day}T00:00:00`).toISOString();
}

/** Midnight after a local calendar day: the end of an inclusive date range. */
export function endOfDay(day: string): string {
  const next = new Date(`${day}T00:00:00`);
  next.setDate(next.getDate() + 1);
  return next.toISOString();
}

/**
 * Bulk exports (plan §5.15, ADR 0032, T42): a supervisor asks to send the documents verified
 * in a date range to one destination; another supervisor approves after signing in again.
 */
export function ExportsPage() {
  const session = useOutletContext<Session>();
  return (
    <PageBody>
      <PageTitle title={<Text id="exports.title" />}>
        <Text id="exports.intro" />
      </PageTitle>
      <Propose />
      <Requests me={session.user_id} />
    </PageBody>
  );
}

function Propose() {
  const api = useApi();
  const text = useText();
  const queries = useQueryClient();
  const destinations = useQuery({
    queryKey: ["exports", "destinations"],
    queryFn: async () => dataOf(await api.GET("/api/v1/bulk-exports/destinations")),
  });
  const [destination, setDestination] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [resend, setResend] = useState(false);
  const [reason, setReason] = useState("");
  const propose = useMutation({
    mutationFn: async () =>
      dataOf(
        await api.POST("/api/v1/change-requests/bulk-export", {
          body: {
            destination_id: destination,
            verified_after: startOfDay(from),
            verified_before: endOfDay(to),
            include_exported: resend,
            reason,
          },
        }),
      ),
    onSuccess: () => {
      setReason("");
      void queries.invalidateQueries({ queryKey: ["exports", "requests"] });
    },
  });
  function submit(event: FormEvent): void {
    event.preventDefault();
    propose.mutate();
  }
  const ready = destination !== "" && from !== "" && to !== "" && reason.trim() !== "";
  const count = propose.data?.diff?.bulk_export as { documents?: number } | undefined;
  return (
    <Card>
      <CardHeader>
        <h2>
          <CardTitle>
            <Text id="exports.propose.title" />
          </CardTitle>
        </h2>
      </CardHeader>
      <CardContent>
        <form className="flex flex-col gap-4" onSubmit={submit}>
          <FieldGroup className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Field>
              <FieldLabel htmlFor="export-destination">
                <Text id="exports.destination" />
              </FieldLabel>
              <Choose
                id="export-destination"
                value={destination}
                placeholder={text("exports.destination.choose")}
                choices={(destinations.data ?? []).map((d) => ({ value: d.id, label: d.name }))}
                disabled={destinations.data?.length === 0}
                onChange={setDestination}
              />
              {destinations.data?.length === 0 ? (
                <FieldDescription>
                  <Text id="exports.destination.none" />
                </FieldDescription>
              ) : null}
            </Field>
            <Field>
              <FieldLabel htmlFor="export-from">
                <Text id="exports.from" />
              </FieldLabel>
              <Input
                id="export-from"
                type="date"
                value={from}
                onChange={(event) => setFrom(event.target.value)}
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="export-to">
                <Text id="exports.to" />
              </FieldLabel>
              <Input
                id="export-to"
                type="date"
                value={to}
                onChange={(event) => setTo(event.target.value)}
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="export-reason">
                <Text id="exports.reason" />
              </FieldLabel>
              <Input
                id="export-reason"
                maxLength={500}
                value={reason}
                onChange={(event) => setReason(event.target.value)}
              />
            </Field>
          </FieldGroup>
          <Field orientation="horizontal">
            <Checkbox id="export-resend" checked={resend} onCheckedChange={setResend} />
            <FieldLabel htmlFor="export-resend" className="font-normal">
              <Text id="exports.resend" />
            </FieldLabel>
          </Field>
          {propose.isError ? (
            <Notice>
              <Text
                id={messageId(`exports.error.${codeOf(propose.error)}`, "exports.error.other")}
              />
            </Notice>
          ) : null}
          {count?.documents !== undefined && propose.isSuccess ? (
            <Notice kind="status">
              <Text id="exports.proposed" values={{ count: count.documents }} />
            </Notice>
          ) : null}
          <Button type="submit" className="w-fit" disabled={!ready || propose.isPending}>
            <Text id="exports.propose" />
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

function Requests({ me }: { me: string }) {
  const api = useApi();
  const requests = useQuery({
    queryKey: ["exports", "requests"],
    queryFn: async () => dataOf(await api.GET("/api/v1/bulk-exports")),
  });
  const items = requests.data?.items ?? [];
  return (
    <Card>
      <CardHeader>
        <h2>
          <CardTitle>
            <Text id="exports.requests.title" />
          </CardTitle>
        </h2>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {requests.isError ? (
          <Notice>
            <Text
              id={messageId(`exports.error.${codeOf(requests.error)}`, "exports.error.other")}
            />
          </Notice>
        ) : null}
        {requests.data && items.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            <Text id="exports.requests.none" />
          </p>
        ) : null}
        {items.length > 0 ? (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>
                  <Text id="exports.destination" />
                </TableHead>
                <TableHead>
                  <Text id="exports.documents" />
                </TableHead>
                <TableHead>
                  <Text id="exports.reason" />
                </TableHead>
                <TableHead>
                  <Text id="exports.status" />
                </TableHead>
                <TableHead>
                  <span className="sr-only">
                    <Text id="document.actions" />
                  </span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((change) => (
                <Request key={change.id} change={change} mine={change.maker === me} />
              ))}
            </TableBody>
          </Table>
        ) : null}
      </CardContent>
    </Card>
  );
}

function Request({ change, mine }: { change: Change; mine: boolean }) {
  const api = useApi();
  const queries = useQueryClient();
  const [note, setNote] = useState("");
  const scope = change.diff.bulk_export as
    | { destination?: string; documents?: number; include_exported?: boolean }
    | undefined;
  const decide = useMutation({
    mutationFn: async (step: "approve" | "reject" | "withdraw") => {
      const params = { path: { change_id: change.id } };
      if (step === "approve") {
        return dataOf(
          await api.POST("/api/v1/change-requests/bulk-export/{change_id}/approve", { params }),
        );
      }
      if (step === "reject") {
        return dataOf(
          await api.POST("/api/v1/change-requests/bulk-export/{change_id}/reject", {
            params,
            body: { note },
          }),
        );
      }
      return dataOf(
        await api.POST("/api/v1/change-requests/bulk-export/{change_id}/withdraw", { params }),
      );
    },
    onSettled: () => void queries.invalidateQueries({ queryKey: ["exports", "requests"] }),
  });
  const pending = change.status === "pending";
  return (
    <TableRow>
      <TableCell>{scope?.destination ?? ""}</TableCell>
      <TableCell>
        {scope?.documents !== undefined ? <FormattedNumber value={scope.documents} /> : null}
        {scope?.include_exported ? (
          <span className="text-muted-foreground">
            {" · "}
            <Text id="exports.resent" />
          </span>
        ) : null}
      </TableCell>
      <TableCell>{change.reason}</TableCell>
      <TableCell>
        <StatusBadge prefix="change" code={change.status} />
        {decide.isError ? (
          <Notice>
            <Text id={messageId(`exports.error.${codeOf(decide.error)}`, "exports.error.other")} />
            {codeOf(decide.error) === "reauthentication_required" ? (
              <>
                {" "}
                <a href={REAUTH_URL}>
                  <Text id="exports.signInAgain" />
                </a>
              </>
            ) : null}
          </Notice>
        ) : null}
      </TableCell>
      <TableCell>
        <div className="flex justify-end gap-2">
          {pending && mine ? (
            <Button
              variant="outline"
              size="sm"
              disabled={decide.isPending}
              onClick={() => decide.mutate("withdraw")}
            >
              <Text id="exports.withdraw" />
            </Button>
          ) : null}
          {pending && !mine ? (
            <>
              <Button
                size="sm"
                disabled={decide.isPending}
                onClick={() => decide.mutate("approve")}
              >
                <Text id="exports.approve" />
              </Button>
              <AlertDialog>
                <AlertDialogTrigger
                  render={<Button variant="destructive" size="sm" disabled={decide.isPending} />}
                >
                  <Text id="exports.reject" />
                </AlertDialogTrigger>
                <AlertDialogContent>
                  <AlertDialogHeader>
                    <AlertDialogTitle>
                      <Text id="exports.reject.title" />
                    </AlertDialogTitle>
                    <AlertDialogDescription>
                      <Text id="exports.reject.about" />
                    </AlertDialogDescription>
                  </AlertDialogHeader>
                  <Field>
                    <FieldLabel htmlFor={`note-${change.id}`}>
                      <Text id="exports.rejectNote" />
                    </FieldLabel>
                    <Input
                      id={`note-${change.id}`}
                      maxLength={500}
                      value={note}
                      onChange={(event) => setNote(event.target.value)}
                    />
                  </Field>
                  <AlertDialogFooter>
                    <AlertDialogCancel>
                      <Text id="align.cancel" />
                    </AlertDialogCancel>
                    <AlertDialogCancel
                      variant="destructive"
                      disabled={note.trim() === ""}
                      onClick={() => decide.mutate("reject")}
                    >
                      <Text id="exports.reject" />
                    </AlertDialogCancel>
                  </AlertDialogFooter>
                </AlertDialogContent>
              </AlertDialog>
            </>
          ) : null}
        </div>
      </TableCell>
    </TableRow>
  );
}
