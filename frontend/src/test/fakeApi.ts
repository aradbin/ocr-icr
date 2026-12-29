import { makeClient } from "../api/client";
import type { Session } from "../auth/session";

export interface Call {
  method: string;
  path: string;
  query: Record<string, string>;
  headers: Headers;
  body: unknown;
}

type Reply = { status: number; body?: unknown; bytes?: Blob; contentType?: string };

/** A fake backend: replies per "METHOD /path", and a log of every request it saw. */
export function fakeApi(replies: Record<string, Reply | (() => Reply)>) {
  const calls: Call[] = [];
  const fetchImpl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const request = input instanceof Request ? input : new Request(input, init);
    const { pathname: path, searchParams } = new URL(request.url);
    const text = request.method === "GET" ? "" : await request.text();
    calls.push({
      method: request.method,
      path,
      query: Object.fromEntries(searchParams),
      headers: request.headers,
      body: text ? parsed(text) : undefined,
    });
    const entry = replies[`${request.method} ${path}`];
    const reply = typeof entry === "function" ? entry() : entry;
    if (reply === undefined) {
      return problem(404, "not_found");
    }
    if (reply.bytes !== undefined) {
      return new Response(reply.bytes, {
        status: reply.status,
        headers: { "Content-Type": reply.contentType ?? "application/octet-stream" },
      });
    }
    const problemType = reply.status >= 400 ? "application/problem+json" : "application/json";
    return new Response(reply.body === undefined ? null : JSON.stringify(reply.body), {
      status: reply.status,
      headers: { "Content-Type": problemType },
    });
  };
  return { client: makeClient(fetchImpl), calls };
}

/** JSON bodies parsed; anything else (an uploaded file) kept as text. */
function parsed(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export function problem(status: number, code: string, requestId = "req_0123456789abcdef01234567") {
  return new Response(
    JSON.stringify({
      type: `urn:ocricr:problem:${code}`,
      title: code,
      status,
      code,
      request_id: requestId,
    }),
    { status, headers: { "Content-Type": "application/problem+json" } },
  );
}

export function session(overrides: Partial<Session> = {}): Session {
  return {
    user_id: "usr_0190f3a0c0de7000800000000000aaaa",
    tenant_id: "ten_0190f3a0c0de7000800000000000bbbb",
    expires_at: "2026-11-28T18:00:00Z",
    idle_expires_at: "2026-11-28T08:15:00Z",
    auth_time: "2026-11-28T08:00:00Z",
    csrf_token: "csrf-test-token",
    roles: ["operator"],
    permissions: ["batch.upload", "task.work"],
    ...overrides,
  };
}
