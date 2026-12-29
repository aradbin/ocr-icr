import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useApi } from "../api/context";
import { messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";
import { codeOf, dataOf } from "../supervision/query";
import { Notice } from "./parts";

const REAUTH_URL = "/api/v1/auth/login?reauth=true";
const KEY = ["auth", "sessions"] as const;

/**
 * The person's own sessions (ASVS V7.5.2): where else they are signed in, with a way to end one
 * or all of the others (after a lost device, for example; that needs a recent sign-in).
 */
export function Sessions({ expiresAt }: { expiresAt: string }) {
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
    <Card>
      <CardHeader>
        <h2>
          <CardTitle>
            <Text id="sessions.title" />
          </CardTitle>
        </h2>
        <CardDescription>
          <Text id="home.sessionEnds" values={{ time: new Date(expiresAt) }} />
        </CardDescription>
        {others.length > 0 ? (
          <CardAction>
            <Button
              variant="outline"
              disabled={endOthers.isPending}
              onClick={() => endOthers.mutate()}
            >
              <Text id="sessions.endOthers" />
            </Button>
          </CardAction>
        ) : null}
      </CardHeader>
      {failed ? (
        <CardContent>
          <Notice>
            <Text id={messageId(`sessions.error.${codeOf(failed)}`, "sessions.error.other")} />
            {codeOf(failed) === "reauthentication_required" ? (
              <>
                {" "}
                <a href={REAUTH_URL}>
                  <Text id="sessions.signInAgain" />
                </a>
              </>
            ) : null}
          </Notice>
        </CardContent>
      ) : null}
      <CardContent className="px-2">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>
                <Text id="sessions.signedIn" />
              </TableHead>
              <TableHead>
                <Text id="sessions.lastSeen" />
              </TableHead>
              <TableHead>
                <span className="sr-only">
                  <Text id="document.actions" />
                </span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {sessions.data.map((s) => (
              <TableRow key={s.id}>
                <TableCell>
                  <Text id="sessions.when" values={{ at: new Date(s.created_at) }} />
                </TableCell>
                <TableCell>
                  <Text id="sessions.when" values={{ at: new Date(s.last_seen_at) }} />
                </TableCell>
                <TableCell className="text-right">
                  {s.current ? (
                    <Badge variant="green">
                      <Text id="sessions.current" />
                    </Badge>
                  ) : (
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={endOne.isPending}
                      onClick={() => endOne.mutate(s.id)}
                    >
                      <Text id="sessions.end" />
                    </Button>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}
