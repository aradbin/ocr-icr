import { ApiError } from "../api/client";

/** The data of an openapi-fetch result, or an ApiError with the problem's code. */
export function dataOf<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.data === undefined) {
    throw ApiError.from(result.response, result.error);
  }
  return result.data;
}

/** The problem code of a failed call (shown translated), or ``other``. */
export function codeOf(error: unknown): string {
  return error instanceof ApiError ? error.code : "other";
}

/** Content views are audited per request: fetch once, never again on focus or remount. */
export const CONTENT_QUERY = {
  staleTime: Number.POSITIVE_INFINITY,
  refetchOnWindowFocus: false,
  refetchOnMount: false,
  retry: false,
} as const;
