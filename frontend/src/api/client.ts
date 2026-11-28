import createClient, { type Middleware } from "openapi-fetch";
import type { components, paths } from "./schema";

export type Schemas = components["schemas"];
export type Problem = Schemas["Problem"];

const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

/** The CSRF token of the current session (ADR 0026); set when the session is read. */
let csrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

const csrf: Middleware = {
  onRequest({ request }) {
    if (UNSAFE.has(request.method) && csrfToken !== null) {
      request.headers.set("X-CSRF-Token", csrfToken);
    }
    return request;
  },
};

/** The typed API client. Same origin only: cookies are `__Host-` and `SameSite=Strict`. */
export function makeClient(fetchImpl?: typeof fetch) {
  const client = createClient<paths>({
    baseUrl: "",
    credentials: "same-origin",
    ...(fetchImpl ? { fetch: fetchImpl } : {}),
  });
  client.use(csrf);
  return client;
}

export type ApiClient = ReturnType<typeof makeClient>;

/** Thrown for unexpected responses; carries only the problem's constant code and request ID. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly requestId: string | null,
  ) {
    super(`api_error:${code}`);
    this.name = "ApiError";
  }

  static from(response: Response, problem: unknown): ApiError {
    const body = (problem ?? {}) as Partial<Problem>;
    return new ApiError(
      response.status,
      typeof body.code === "string" ? body.code : "unexpected_response",
      typeof body.request_id === "string" ? body.request_id : null,
    );
  }
}
