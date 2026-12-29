import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { createBrowserRouter, RouterProvider } from "react-router";
import type { ApiClient } from "../api/client";
import { ApiProvider } from "../api/context";
import { LocaleProvider } from "../i18n/locale";
import { ROUTES } from "./routes";

export function makeQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { refetchOnWindowFocus: true } } });
}

/** Providers shared by the app and its tests. */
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
    <LocaleProvider>
      <ApiProvider client={api}>
        <QueryClientProvider client={queries}>{children}</QueryClientProvider>
      </ApiProvider>
    </LocaleProvider>
  );
}

export function App({ api }: { api: ApiClient }) {
  return (
    <Providers api={api} queries={makeQueryClient()}>
      <RouterProvider router={createBrowserRouter(ROUTES)} />
    </Providers>
  );
}
