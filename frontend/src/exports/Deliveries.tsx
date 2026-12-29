import { useQuery } from "@tanstack/react-query";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useApi } from "../api/context";
import { Notice, When } from "../app/parts";
import { messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";
import { StatusBadge } from "../supervision/codes";
import { codeOf, dataOf } from "../supervision/query";

/** A document's delivery receipts (ADR 0032): where it went, the SHA-256 of what was sent, the
 * receiver's status, and why a delivery failed. Metadata only, never content. */
export function Deliveries({ documentId }: { documentId: string }) {
  const api = useApi();
  const receipts = useQuery({
    queryKey: ["supervision", "document", documentId, "deliveries"],
    queryFn: async () =>
      dataOf(
        await api.GET("/api/v1/supervision/documents/{document_id}/deliveries", {
          params: { path: { document_id: documentId } },
        }),
      ),
  });
  return (
    <section className="flex flex-col gap-3" aria-labelledby="deliveries-title">
      <h2 id="deliveries-title" className="text-sm font-medium">
        <Text id="deliveries.title" />
      </h2>
      {receipts.isError ? (
        <Notice>
          <Text
            id={messageId(`deliveries.error.${codeOf(receipts.error)}`, "deliveries.error.other")}
          />
        </Notice>
      ) : null}
      {receipts.data && receipts.data.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          <Text id="deliveries.none" />
        </p>
      ) : null}
      {receipts.data && receipts.data.length > 0 ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>
                <Text id="deliveries.destination" />
              </TableHead>
              <TableHead>
                <Text id="deliveries.status" />
              </TableHead>
              <TableHead>
                <Text id="deliveries.target" />
              </TableHead>
              <TableHead>
                <Text id="deliveries.sha256" />
              </TableHead>
              <TableHead>
                <Text id="deliveries.when" />
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {receipts.data.map((d) => (
              <TableRow key={d.id}>
                <TableCell>
                  <code>{d.destination_id}</code>
                  {d.generation.startsWith("bulk:") ? (
                    <span className="text-muted-foreground">
                      {" · "}
                      <Text id="deliveries.bulk" />
                    </span>
                  ) : null}
                </TableCell>
                <TableCell>
                  <StatusBadge prefix="delivery" code={d.status} />
                  {d.reason ? (
                    <span className="text-muted-foreground">
                      {" · "}
                      <Text
                        id={messageId(`delivery.reason.${d.reason}`, "delivery.reason.other")}
                        values={{ code: d.reason }}
                      />
                    </span>
                  ) : null}
                  {d.response_status !== null ? (
                    <span className="text-muted-foreground">
                      {" · "}
                      <Text id="deliveries.http" values={{ status: d.response_status }} />
                    </span>
                  ) : null}
                  <span className="text-muted-foreground">
                    {" · "}
                    <Text id="deliveries.attempts" values={{ count: d.attempts }} />
                  </span>
                </TableCell>
                <TableCell>{d.target ? <code>{d.target}</code> : null}</TableCell>
                <TableCell>
                  {d.payload_sha256 ? (
                    <code title={d.payload_sha256}>{d.payload_sha256.slice(0, 12)}</code>
                  ) : null}
                </TableCell>
                <TableCell>
                  <When at={d.delivered_at ?? d.updated_at} />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : null}
    </section>
  );
}
