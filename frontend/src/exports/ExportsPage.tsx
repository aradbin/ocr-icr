import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { FormattedNumber } from "react-intl";
import { useOutletContext } from "react-router";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import type { Session } from "../auth/session";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { Code } from "../supervision/codes";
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
    <section>
      <h1>
        <Text id="exports.title" />
      </h1>
      <p className="muted">
        <Text id="exports.intro" />
      </p>
      <Propose />
      <Requests me={session.user_id} />
    </section>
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
    <form className="card" onSubmit={submit} aria-labelledby="propose-title">
      <h2 id="propose-title">
        <Text id="exports.propose.title" />
      </h2>
      <div className="actions">
        <label className="field-label" htmlFor="export-destination">
          <Text id="exports.destination" />
        </label>
        <select
          id="export-destination"
          value={destination}
          onChange={(event) => setDestination(event.target.value)}
        >
          <option value="">{text("exports.destination.choose")}</option>
          {(destinations.data ?? []).map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
      </div>
      {destinations.data && destinations.data.length === 0 ? (
        <p className="muted">
          <Text id="exports.destination.none" />
        </p>
      ) : null}
      <div className="actions">
        <label className="field-label" htmlFor="export-from">
          <Text id="exports.from" />
        </label>
        <input
          id="export-from"
          type="date"
          value={from}
          onChange={(event) => setFrom(event.target.value)}
        />
        <label className="field-label" htmlFor="export-to">
          <Text id="exports.to" />
        </label>
        <input
          id="export-to"
          type="date"
          value={to}
          onChange={(event) => setTo(event.target.value)}
        />
      </div>
      <div className="actions">
        <input
          id="export-resend"
          type="checkbox"
          checked={resend}
          onChange={(event) => setResend(event.target.checked)}
        />
        <label htmlFor="export-resend">
          <Text id="exports.resend" />
        </label>
      </div>
      <div className="actions">
        <label className="field-label" htmlFor="export-reason">
          <Text id="exports.reason" />
        </label>
        <input
          id="export-reason"
          type="text"
          maxLength={500}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
        />
      </div>
      {propose.isError ? (
        <p className="notice" role="alert">
          <Text id={messageId(`exports.error.${codeOf(propose.error)}`, "exports.error.other")} />
        </p>
      ) : null}
      {count?.documents !== undefined && propose.isSuccess ? (
        <p role="status">
          <Text id="exports.proposed" values={{ count: count.documents }} />
        </p>
      ) : null}
      <button type="submit" className="button" disabled={!ready || propose.isPending}>
        <Text id="exports.propose" />
      </button>
    </form>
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
    <section className="card" aria-labelledby="requests-title">
      <h2 id="requests-title">
        <Text id="exports.requests.title" />
      </h2>
      {requests.isError ? (
        <p className="notice" role="alert">
          <Text id={messageId(`exports.error.${codeOf(requests.error)}`, "exports.error.other")} />
        </p>
      ) : null}
      {requests.data && items.length === 0 ? (
        <p className="muted">
          <Text id="exports.requests.none" />
        </p>
      ) : null}
      {items.length > 0 ? (
        <table className="files">
          <thead>
            <tr>
              <th>
                <Text id="exports.destination" />
              </th>
              <th>
                <Text id="exports.documents" />
              </th>
              <th>
                <Text id="exports.reason" />
              </th>
              <th>
                <Text id="exports.status" />
              </th>
              <th>
                <span className="sr-only">
                  <Text id="document.actions" />
                </span>
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((change) => (
              <Request key={change.id} change={change} mine={change.maker === me} />
            ))}
          </tbody>
        </table>
      ) : null}
    </section>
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
    <tr>
      <td>{scope?.destination ?? ""}</td>
      <td>
        {scope?.documents !== undefined ? <FormattedNumber value={scope.documents} /> : null}
        {scope?.include_exported ? (
          <span className="muted">
            {" · "}
            <Text id="exports.resent" />
          </span>
        ) : null}
      </td>
      <td>{change.reason}</td>
      <td>
        <Code prefix="change" code={change.status} />
        {decide.isError ? (
          <p className="notice" role="alert">
            <Text id={messageId(`exports.error.${codeOf(decide.error)}`, "exports.error.other")} />
            {codeOf(decide.error) === "reauthentication_required" ? (
              <>
                {" "}
                <a href={REAUTH_URL}>
                  <Text id="exports.signInAgain" />
                </a>
              </>
            ) : null}
          </p>
        ) : null}
      </td>
      <td className="row-actions">
        {pending && mine ? (
          <button
            type="button"
            className="button quiet"
            disabled={decide.isPending}
            onClick={() => decide.mutate("withdraw")}
          >
            <Text id="exports.withdraw" />
          </button>
        ) : null}
        {pending && !mine ? (
          <>
            <button
              type="button"
              className="button"
              disabled={decide.isPending}
              onClick={() => decide.mutate("approve")}
            >
              <Text id="exports.approve" />
            </button>
            <label className="sr-only" htmlFor={`note-${change.id}`}>
              <Text id="exports.rejectNote" />
            </label>
            <input
              id={`note-${change.id}`}
              type="text"
              maxLength={500}
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
            <button
              type="button"
              className="button quiet"
              disabled={decide.isPending || note.trim() === ""}
              onClick={() => decide.mutate("reject")}
            >
              <Text id="exports.reject" />
            </button>
          </>
        ) : null}
      </td>
    </tr>
  );
}
