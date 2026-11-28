import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { IntlProvider } from "react-intl";
import { createBrowserRouter, RouterProvider } from "react-router";
import type { ApiClient } from "../api/client";
import { ApiProvider } from "../api/context";
import { CATALOGS, DEFAULT_LOCALE } from "../i18n/messages";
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
    <IntlProvider locale={DEFAULT_LOCALE} messages={CATALOGS[DEFAULT_LOCALE]}>
      <ApiProvider client={api}>
        <QueryClientProvider client={queries}>{children}</QueryClientProvider>
      </ApiProvider>
    </IntlProvider>
  );
}

export function App({ api }: { api: ApiClient }) {
  return (
    <Providers api={api} queries={makeQueryClient()}>
      <RouterProvider router={createBrowserRouter(ROUTES)} />
    </Providers>
  );
}
