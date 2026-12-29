import { CSPProvider } from "@base-ui/react/csp-provider";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { createBrowserRouter, RouterProvider } from "react-router";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { ApiClient } from "../api/client";
import { ApiProvider } from "../api/context";
import { LocaleProvider } from "../i18n/locale";
import { ROUTES } from "./routes";
import { ThemeProvider } from "./theme";

export function makeQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { refetchOnWindowFocus: true } } });
}

/** Providers shared by the app and its tests. The components never add a `<style>` element: the
 * CSP would block it (ADR 0031, ADR 0046). */
export function Providers({
  api,
  queries,
  children,
}: {
  api: ApiClient;
  queries: QueryClient;
  children: ReactNode;
}) {
  return (
    <CSPProvider disableStyleElements>
      <ThemeProvider>
        <LocaleProvider>
          <ApiProvider client={api}>
            <QueryClientProvider client={queries}>
              <TooltipProvider>{children}</TooltipProvider>
            </QueryClientProvider>
          </ApiProvider>
        </LocaleProvider>
      </ThemeProvider>
    </CSPProvider>
  );
}

export function App({ api }: { api: ApiClient }) {
  return (
    <Providers api={api} queries={makeQueryClient()}>
      <RouterProvider router={createBrowserRouter(ROUTES)} />
    </Providers>
  );
}
