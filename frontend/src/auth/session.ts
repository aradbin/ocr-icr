import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, type Schemas, setCsrfToken } from "../api/client";
import { useApi } from "../api/context";

export type Session = Schemas["SessionInfo"];
export type Permission = Schemas["Permission"];

export const SESSION_KEY = ["session"] as const;
export const LOGIN_URL = "/api/v1/auth/login";

/** The signed-in session, or null when there is none (401). */
export function useSession() {
  const api = useApi();
  return useQuery({
    queryKey: SESSION_KEY,
    queryFn: async (): Promise<Session | null> => {
      const { data, error, response } = await api.GET("/api/v1/auth/session");
      if (response.status === 401) {
        setCsrfToken(null);
        return null;
      }
      if (data === undefined) {
        throw ApiError.from(response, error);
      }
      setCsrfToken(data.csrf_token);
      return data;
    },
    staleTime: 60_000,
    retry: false,
  });
}

export function can(session: Session, permission: Permission): boolean {
  return session.permissions.includes(permission);
}

/** Only an https URL may be followed after sign-out (the IdP's end-session endpoint). */
export function safeLogoutUrl(url: string | null | undefined): string | null {
  if (!url) {
    return null;
  }
  try {
    return new URL(url).protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}

export function useSignOut(navigate: (url: string) => void) {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await api.POST("/api/v1/auth/logout");
      if (data === undefined && response.status !== 401) {
        throw ApiError.from(response, error);
      }
      return safeLogoutUrl(data?.idp_logout_url);
    },
    onSuccess: (idpLogout) => {
      setCsrfToken(null);
      navigate(idpLogout ?? "/signed-out"); // first, so the sign-in page never flashes
      queries.removeQueries({ queryKey: SESSION_KEY });
      queries.removeQueries({ queryKey: ["batches"] }); // file names, kept in memory only
    },
  });
}
