import type { RouteObject } from "react-router";
import { ExportsPage } from "../exports/ExportsPage";
import { FormsPage } from "../forms/FormsPage";
import { FieldMode } from "../review/FieldMode";
import { ClassifyPage } from "../supervision/ClassifyPage";
import { DocumentPage } from "../supervision/DocumentPage";
import { SupervisionPage } from "../supervision/SupervisionPage";
import { UploadPage } from "../upload/UploadPage";
import { Layout } from "./Layout";
import type { Crumbs } from "./nav";
import { ErrorPage, HomePage, NotFoundPage, NotYetPage, SignedOutPage } from "./pages";

const at = (...crumbs: Crumbs["crumbs"]): Crumbs => ({ crumbs });
const OVERVIEW = { label: "nav.supervision", to: "/supervision" } as const;

/** The app's routes. Pages of later steps are placeholders until they are built. */
export const ROUTES: RouteObject[] = [
  { path: "/signed-out", element: <SignedOutPage /> },
  {
    path: "/",
    element: <Layout />,
    errorElement: <ErrorPage />,
    children: [
      { index: true, element: <HomePage />, handle: at({ label: "nav.home" }) },
      {
        path: "review",
        element: <FieldMode kind="key" />,
        handle: { ...at({ label: "nav.review" }), work: true },
      },
      {
        path: "adjudication",
        element: <FieldMode kind="adjudicate" />,
        handle: { ...at({ label: "nav.adjudication" }), work: true },
      },
      { path: "upload", element: <UploadPage />, handle: at({ label: "nav.upload" }) },
      { path: "forms", element: <FormsPage />, handle: at({ label: "nav.forms" }) },
      {
        path: "supervision",
        element: <SupervisionPage />,
        handle: at({ label: "nav.supervision" }),
      },
      {
        path: "supervision/documents/:documentId",
        element: <DocumentPage />,
        handle: { ...at(OVERVIEW, { label: "document.title" }), work: true },
      },
      {
        path: "supervision/pages/:pageId/classify",
        element: <ClassifyPage />,
        handle: { ...at(OVERVIEW, { label: "classify.title" }), work: true },
      },
      { path: "exports", element: <ExportsPage />, handle: at({ label: "nav.exports" }) },
      {
        path: "configuration",
        element: <NotYetPage />,
        handle: at({ label: "nav.configuration" }),
      },
      { path: "audit", element: <NotYetPage />, handle: at({ label: "nav.audit" }) },
      { path: "*", element: <NotFoundPage />, handle: at({ label: "notFound.title" }) },
    ],
  },
];
