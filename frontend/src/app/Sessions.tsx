import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useApi } from "../api/context";
import { messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";
import { codeOf, dataOf } from "../supervision/query";

const REAUTH_URL = "/api/v1/auth/login?reauth=true";
const KEY = ["auth", "sessions"] as const;

/**
 * The person's own sessions (ASVS V7.5.2): where else they are signed in, with a way to end one
 * or all of the others (after a lost device, for example; that needs a recent sign-in).
 */
export function Sessions() {
  const api = useApi();
  const client = useQueryClient();
  const sessions = useQuery({
    queryKey: KEY,
    queryFn: async () => dataOf(await api.GET("/api/v1/auth/sessions")),
  });
  const endOne = useMutation({
    mutationFn: async (sessionId: string) =>
      dataOf(
        await api.POST("/api/v1/auth/sessions/{session_id}/revoke", {
          params: { path: { session_id: sessionId } },
        }),
      ),
    onSettled: () => client.invalidateQueries({ queryKey: KEY }),
  });
  const endOthers = useMutation({
    mutationFn: async () => dataOf(await api.POST("/api/v1/auth/sessions/revoke-others")),
    onSettled: () => client.invalidateQueries({ queryKey: KEY }),
  });
  if (!sessions.isSuccess) {
    return null;
  }
  const others = sessions.data.filter((s) => !s.current);
  const failed = endOne.error ?? endOthers.error;
  return (
    <section aria-labelledby="sessions-title">
      <h2 id="sessions-title">
        <Text id="sessions.title" />
      </h2>
      <table className="files">
        <thead>
          <tr>
            <th>
              <Text id="sessions.signedIn" />
            </th>
            <th>
              <Text id="sessions.lastSeen" />
            </th>
            <th />
          </tr>
        </thead>
        <tbody>
          {sessions.data.map((s) => (
            <tr key={s.id}>
              <td>
                <Text id="sessions.when" values={{ at: new Date(s.created_at) }} />
              </td>
              <td>
                <Text id="sessions.when" values={{ at: new Date(s.last_seen_at) }} />
              </td>
              <td className="row-actions">
                {s.current ? (
                  <span className="muted">
                    <Text id="sessions.current" />
                  </span>
                ) : (
                  <button
                    type="button"
                    className="button quiet"
                    disabled={endOne.isPending}
                    onClick={() => endOne.mutate(s.id)}
                  >
                    <Text id="sessions.end" />
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {others.length > 0 ? (
        <button
          type="button"
          className="button"
          disabled={endOthers.isPending}
          onClick={() => endOthers.mutate()}
        >
          <Text id="sessions.endOthers" />
        </button>
      ) : null}
      {failed ? (
        <p className="notice" role="alert">
          <Text id={messageId(`sessions.error.${codeOf(failed)}`, "sessions.error.other")} />
          {codeOf(failed) === "reauthentication_required" ? (
            <>
              {" "}
              <a href={REAUTH_URL}>
                <Text id="sessions.signInAgain" />
              </a>
            </>
          ) : null}
        </p>
      ) : null}
    </section>
  );
}
