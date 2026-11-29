import { useQuery } from "@tanstack/react-query";
import { useApi } from "../api/context";
import { messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";
import { Code } from "../supervision/codes";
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
    <section className="card" aria-labelledby="deliveries-title">
      <h2 id="deliveries-title">
        <Text id="deliveries.title" />
      </h2>
      {receipts.isError ? (
        <p className="notice" role="alert">
          <Text
            id={messageId(`deliveries.error.${codeOf(receipts.error)}`, "deliveries.error.other")}
          />
        </p>
      ) : null}
      {receipts.data && receipts.data.length === 0 ? (
        <p className="muted">
          <Text id="deliveries.none" />
        </p>
      ) : null}
      {receipts.data && receipts.data.length > 0 ? (
        <table className="files">
          <thead>
            <tr>
              <th>
                <Text id="deliveries.destination" />
              </th>
              <th>
                <Text id="deliveries.status" />
              </th>
              <th>
                <Text id="deliveries.target" />
              </th>
              <th>
                <Text id="deliveries.sha256" />
              </th>
              <th>
                <Text id="deliveries.when" />
              </th>
            </tr>
          </thead>
          <tbody>
            {receipts.data.map((d) => (
              <tr key={d.id}>
                <td>
                  <code>{d.destination_id}</code>
                  {d.generation.startsWith("bulk:") ? (
                    <span className="muted">
                      {" · "}
                      <Text id="deliveries.bulk" />
                    </span>
                  ) : null}
                </td>
                <td>
                  <Code prefix="delivery" code={d.status} />
                  {d.reason ? (
                    <span className="muted">
                      {" · "}
                      <Text
                        id={messageId(`delivery.reason.${d.reason}`, "delivery.reason.other")}
                        values={{ code: d.reason }}
                      />
                    </span>
                  ) : null}
                  {d.response_status !== null ? (
                    <span className="muted">
                      {" · "}
                      <Text id="deliveries.http" values={{ status: d.response_status }} />
                    </span>
                  ) : null}
                  <span className="muted">
                    {" · "}
                    <Text id="deliveries.attempts" values={{ count: d.attempts }} />
                  </span>
                </td>
                <td>{d.target ? <code>{d.target}</code> : null}</td>
                <td>
                  {d.payload_sha256 ? (
                    <code title={d.payload_sha256}>{d.payload_sha256.slice(0, 12)}</code>
                  ) : null}
                </td>
                <td>{d.delivered_at ?? d.updated_at}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </section>
  );
}
