import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { expect, test } from "vitest";
import type { Schemas } from "../api/client";
import { makeQueryClient, Providers } from "../app/App";
import { ROUTES } from "../app/routes";
import { fakeApi, session } from "../test/fakeApi";

type FormRow = Schemas["FormRowOut"];

const SUPERVISOR = session({
  roles: ["supervisor"],
  permissions: ["queue.manage", "exception.handle", "document.view"],
});
const OFFICER = session({ roles: ["operator"], permissions: ["batch.upload", "task.work"] });

function form(number: number, over: Partial<FormRow> = {}): FormRow {
  return {
    id: `doc_${number}`,
    number,
    form_id: "demo_bank.aof",
    title: "Account opening",
    title_bn: null,
    created_at: "2026-12-29T04:32:00Z",
    updated_at: "2026-12-29T05:14:00Z",
    stage: "first_check",
    done: 13,
    total: 34,
    reason: null,
    sent: false,
    ...over,
  };
}

const ROWS = [
  form(1042),
  form(1041, { stage: "second_check", done: 3, total: 11 }),
  form(1040, { stage: "settle", done: null, total: 1 }),
  form(1039, { stage: "stopped", done: null, total: null, reason: "alignment_failed" }),
  form(1038, { stage: "finished", done: null, total: null, sent: true }),
  form(1037, { stage: "stopped", form_id: null, title: null, reason: "form_unknown" }),
];

function show(who: ReturnType<typeof session>, base: string, items: FormRow[] = ROWS) {
  const api = fakeApi({
    "GET /api/v1/auth/session": { status: 200, body: who },
    [`GET ${base}`]: { status: 200, body: { items, next_cursor: null } },
    [`GET ${base}/stages`]: {
      status: 200,
      body: [
        { stage: "first_check", count: 1 },
        { stage: "stopped", count: 2 },
      ],
    },
  });
  const router = createMemoryRouter(ROUTES, { initialEntries: ["/forms"] });
  render(
    <Providers api={api.client} queries={makeQueryClient()}>
      <RouterProvider router={router} />
    </Providers>,
  );
  const lists = () => api.calls.filter((c) => c.path === base);
  return { ...api, lists };
}

const row = async (number: string) =>
  within((await screen.findByRole("cell", { name: number })).closest("tr") as HTMLElement);

test("a supervisor sees where every form is, how far, and opens one", async () => {
  show(SUPERVISOR, "/api/v1/documents");
  expect((await row("1042")).getAllByText("13 of 34 values")).not.toHaveLength(0);
  expect((await row("1041")).getAllByText("3 of 11 important values")).not.toHaveLength(0);
  expect((await row("1040")).getAllByText("1 value differs between the two people")).toBeTruthy();
  expect((await row("1039")).getAllByText("A page could not be aligned")).not.toHaveLength(0);
  expect((await row("1038")).getAllByText(/^Sent Dec 29, 2026/)).not.toHaveLength(0);
  expect(screen.getByRole("link", { name: "1042" }).getAttribute("href")).toBe(
    "/supervision/documents/doc_1042",
  );
  // A form nobody recognised has no values to open.
  expect((await row("1037")).getByText("Not recognised")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "1037" })).toBeNull();
});

test("a stage and a number narrow the list, in Bangla digits too", async () => {
  const user = userEvent.setup();
  const { lists } = show(SUPERVISOR, "/api/v1/documents");
  await user.click(await screen.findByRole("tab", { name: "Stopped" }));
  await waitFor(() => expect(lists().at(-1)?.query).toEqual({ stage: "stopped" }));
  await user.type(screen.getByRole("searchbox", { name: "Form number" }), "no ১০39");
  await waitFor(() => expect(lists().at(-1)?.query).toEqual({ stage: "stopped", number: "1039" }));
});

test("a person who uploads follows their own forms, without opening them", async () => {
  const { calls } = show(OFFICER, "/api/v1/documents/mine", [form(7)]);
  await row("7");
  expect(screen.queryByRole("link", { name: "7" })).toBeNull();
  expect(screen.getByRole("link", { name: "Upload forms" }).getAttribute("href")).toBe("/upload");
  expect(calls.some((c) => c.path === "/api/v1/documents")).toBe(false);
});

test("an empty list says when forms appear", async () => {
  show(OFFICER, "/api/v1/documents/mine", []);
  expect(await screen.findByText("No forms yet")).toBeTruthy();
});
