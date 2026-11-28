import type { RouteObject } from "react-router";
import { Layout } from "./Layout";
import { ErrorPage, HomePage, NotFoundPage, NotYetPage, SignedOutPage } from "./pages";

/** The app's routes. Pages of later steps are placeholders until they are built. */
export const ROUTES: RouteObject[] = [
  { path: "/signed-out", element: <SignedOutPage /> },
  {
    path: "/",
    element: <Layout />,
    errorElement: <ErrorPage />,
    children: [
      { index: true, element: <HomePage /> },
      { path: "review", element: <NotYetPage /> },
      { path: "upload", element: <NotYetPage /> },
      { path: "supervision", element: <NotYetPage /> },
      { path: "configuration", element: <NotYetPage /> },
      { path: "audit", element: <NotYetPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
