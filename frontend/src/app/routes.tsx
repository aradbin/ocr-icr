import type { RouteObject } from "react-router";
import { ExportsPage } from "../exports/ExportsPage";
import { FieldMode } from "../review/FieldMode";
import { ClassifyPage } from "../supervision/ClassifyPage";
import { DocumentPage } from "../supervision/DocumentPage";
import { SupervisionPage } from "../supervision/SupervisionPage";
import { UploadPage } from "../upload/UploadPage";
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
      { path: "review", element: <FieldMode kind="key" /> },
      { path: "adjudication", element: <FieldMode kind="adjudicate" /> },
      { path: "upload", element: <UploadPage /> },
      { path: "supervision", element: <SupervisionPage /> },
      { path: "supervision/documents/:documentId", element: <DocumentPage /> },
      { path: "supervision/pages/:pageId/classify", element: <ClassifyPage /> },
      { path: "exports", element: <ExportsPage /> },
      { path: "configuration", element: <NotYetPage /> },
      { path: "audit", element: <NotYetPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
