import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, test } from "vitest";
import type { Schemas } from "../api/client";
import { makeQueryClient, Providers } from "../app/App";
import { ROUTES } from "../app/routes";
import { fakeApi, session } from "../test/fakeApi";

const DOC = "doc_0190f3a0c0de7000800000000000d0c1";
const PAGE = "pag_0190f3a0c0de7000800000000000a9e1";
const TASK = "tsk_0190f3a0c0de7000800000000000babe";
const SINCE = "2026-11-28T09:00:00Z";
const PNG = new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" });
const SUPERVISOR = session({
  roles: ["supervisor"],
  permissions: ["queue.manage", "exception.handle", "document.view", "export.request"],
});

type Replies = Parameters<typeof fakeApi>[0];

function show(replies: Replies, path: string, who = SUPERVISOR) {
  const api = fakeApi({ "GET /api/v1/auth/session": { status: 200, body: who }, ...replies });
  const router = createMemoryRouter(ROUTES, { initialEntries: [path] });
  render(
    <Providers api={api.client} queries={makeQueryClient()}>
      <RouterProvider router={router} />
    </Providers>,
  );
  return { ...api, router };
}

const OVERVIEW = {
  tasks: [
    { queue: "key", state: "open", count: 12, oldest: SINCE },
    { queue: "adjudicate", state: "leased", count: 1, oldest: SINCE },
  ],
  review_exceptions: [
    { queue: "review", state: "required_field_illegible", count: 2, oldest: SINCE },
  ],
  documents: [{ state: "failed", reason: "page_failed", count: 1, oldest: SINCE }],
  classification: { queue: "classification", state: null, count: 3, oldest: SINCE },
  refused_uploads: { queue: "refused_uploads", state: null, count: 0, oldest: null },
};

function exception(id: string, reason: string) {
  return { queue: "review", id, state: null, reason, since: SINCE };
}

function lease() {
  return {
    id: TASK,
    kind: "key",
    document_id: DOC,
    field_name: "nid_number",
    holder: "usr_0190f3a0c0de7000800000000000aaaa",
    leased_at: SINCE,
    lease_expires_at: "2026-11-28T09:10:00Z",
  };
}

function overviewReplies(over: Replies = {}): Replies {
  return {
    "GET /api/v1/supervision/overview": { status: 200, body: OVERVIEW },
    "GET /api/v1/supervision/exceptions": {
      status: 200,
      body: { items: [exception(DOC, "required_field_illegible")], next_cursor: null },
    },
    "GET /api/v1/supervision/tasks": { status: 200, body: { items: [], next_cursor: null } },
    ...over,
  };
}

describe("supervision", () => {
  test("the overview counts what is waiting, with reasons translated", async () => {
    show(overviewReplies(), "/supervision");
    const table = (await screen.findByRole("heading", { name: "What is waiting" }))
      .nextElementSibling as HTMLElement;
    await within(table).findByText("Keying: waiting");
    const rows = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((r) => [...r.querySelectorAll("td")].slice(0, 2).map((c) => c.textContent));
    expect(rows).toEqual([
      ["Keying: waiting", "12"],
      ["Adjudication: being worked on", "1"],
      ["A required field is illegible", "2"],
      ["Failed · A page failed", "1"],
      ["Pages waiting for classification", "3"],
      ["Refused uploads", "0"],
    ]);
  });

  test("queues switch, page with a cursor, and link to document mode", async () => {
    let calls = 0;
    const { calls: log } = show(
      overviewReplies({
        "GET /api/v1/supervision/exceptions": () => {
          calls += 1;
          return calls === 1
            ? {
                status: 200,
                body: { items: [exception(DOC, "required_field_empty")], next_cursor: "c2" },
              }
            : {
                status: 200,
                body: {
                  items: [
                    { queue: "classification", id: PAGE, state: null, reason: null, since: SINCE },
                  ],
                  next_cursor: null,
                },
              };
        },
      }),
      "/supervision",
    );
    const link = await screen.findByRole("link", { name: DOC });
    expect(link.getAttribute("href")).toBe(`/supervision/documents/${DOC}`);
    expect(screen.getByText("A required field is empty")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Show more" }));
    await screen.findByText(PAGE);
    const queries = log
      .filter((c) => c.path === "/api/v1/supervision/exceptions")
      .map((c) => c.path);
    expect(queries).toHaveLength(2);
    await userEvent.click(screen.getByRole("button", { name: "Stopped documents" }));
    expect(
      screen.getByRole("button", { name: "Stopped documents" }).getAttribute("aria-pressed"),
    ).toBe("true");
  });

  test("a supervisor takes back a leased field", async () => {
    let held = true;
    const api = show(
      overviewReplies({
        "GET /api/v1/supervision/tasks": () => ({
          status: 200,
          body: { items: held ? [lease()] : [], next_cursor: null },
        }),
        [`POST /api/v1/supervision/tasks/${TASK}/release`]: () => {
          held = false;
          return { status: 204 };
        },
      }),
      "/supervision",
    );
    await screen.findByText("nid_number (keying)");
    await userEvent.click(screen.getByRole("button", { name: "Take back" }));
    expect(await screen.findByText("Nobody holds a field right now.")).toBeTruthy();
    expect(api.calls.some((c) => c.path.endsWith("/release"))).toBe(true);
  });

  test("parts show only with their permission", async () => {
    const viewer = session({ roles: ["supervisor"], permissions: ["exception.handle"] });
    const api = show(overviewReplies(), "/supervision", viewer);
    await screen.findByRole("heading", { name: "Exceptions" });
    expect(screen.queryByRole("heading", { name: "What is waiting" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Fields being worked on" })).toBeNull();
    expect(api.calls.some((c) => c.path === "/api/v1/supervision/overview")).toBe(false);
  });
});

// ---------------------------------------------------------------- document mode

type DocField = Schemas["DocumentFieldOut"];

function field(over: Partial<DocField>): DocField {
  return {
    name: "applicant_name",
    label: "Applicant name",
    page: 1,
    region: [20, 40, 100, 10],
    type: "char_boxes",
    required: true,
    pii: "name",
    state: "final",
    value: "RAHIM",
    masked: false,
    mark: null,
    produced_by: "agreement",
    warnings: [],
    round: 1,
    ...over,
  };
}

function documentOut(over: Partial<Schemas["DocumentOut"]> = {}): Schemas["DocumentOut"] {
  return {
    id: DOC,
    form_id: "demo_bank.aof_individual",
    form_version: "1.0.0",
    state: "in_review",
    review_status: "exception",
    reason: "required_field_illegible",
    warnings: [],
    fields: [
      field({}),
      field({
        name: "nid_number",
        label: "NID number",
        pii: "government_id",
        value: "••••••••••789",
        masked: true,
        region: [20, 60, 80, 10],
      }),
      field({
        name: "father_name",
        label: "Father's name",
        state: "reviewed",
        value: null,
        mark: "illegible",
      }),
    ],
    pages: [{ id: PAGE, form_page: 1, width_px: 2480, height_px: 3508 }],
    ...over,
  };
}

function documentReplies(over: Replies = {}): Replies {
  return {
    [`GET /api/v1/supervision/documents/${DOC}`]: { status: 200, body: documentOut() },
    [`GET /api/v1/supervision/documents/${DOC}/pages`]: {
      status: 200,
      body: [
        {
          id: PAGE,
          form_page: 1,
          status: "registered",
          reason: null,
          width_px: 2480,
          height_px: 3508,
          width_mm: 210,
          height_mm: 297,
          alignment_method: "markers",
          homography: [10, 0, 5, 0, 10, 7, 0, 0, 1],
        },
      ],
    },
    [`GET /api/v1/supervision/pages/${PAGE}/image`]: {
      status: 200,
      bytes: PNG,
      contentType: "image/png",
    },
    ...over,
  };
}

describe("document mode", () => {
  test("values are masked by class; one is revealed on request and hidden again", async () => {
    const api = show(
      documentReplies({
        [`POST /api/v1/supervision/documents/${DOC}/reveal`]: {
          status: 200,
          body: { value: "1990123456789" },
        },
      }),
      `/supervision/documents/${DOC}`,
    );
    expect(await screen.findByText("••••••••••789")).toBeTruthy();
    expect(screen.getByText("RAHIM")).toBeTruthy();
    expect(screen.getByText("Marked illegible")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show Applicant name" })).toBeNull(); // not masked
    await userEvent.click(screen.getByRole("button", { name: "Show NID number" }));
    expect(await screen.findByText("1990123456789")).toBeTruthy();
    expect(api.calls.find((c) => c.path.endsWith("/reveal"))?.body).toEqual({
      field: "nid_number",
    });
    await userEvent.click(screen.getByRole("button", { name: "Hide NID number" }));
    expect(screen.queryByText("1990123456789")).toBeNull();
    expect(screen.getByText("••••••••••789")).toBeTruthy();
    // the document itself was read once (each read is audited)
    expect(api.calls.filter((c) => c.path === `/api/v1/supervision/documents/${DOC}`)).toHaveLength(
      1,
    );
  });

  test("a field is outlined on its page through the page's homography", async () => {
    const api = show(documentReplies(), `/supervision/documents/${DOC}`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Show NID number on the page" }),
    );
    const page = await screen.findByRole("img", { name: "Page 1 of the document, as scanned" });
    await waitFor(() =>
      expect(page.querySelector("image")?.getAttribute("href")).toMatch(/^blob:/),
    );
    expect(page.getAttribute("viewBox")).toBe("0 0 2480 3508");
    expect(page.querySelector("polygon")?.getAttribute("points")).toBe(
      "205.0,607.0 1005.0,607.0 1005.0,707.0 205.0,707.0",
    );
    expect(screen.getByText("The outline marks NID number.")).toBeTruthy();
    expect(api.calls.filter((c) => c.path.endsWith("/image"))).toHaveLength(1);
  });

  test("a required mark can be re-keyed, accepted or rejected with a reason", async () => {
    const api = show(
      documentReplies({
        [`POST /api/v1/supervision/documents/${DOC}/decision`]: {
          status: 200,
          body: { status: "rejected" },
        },
      }),
      `/supervision/documents/${DOC}`,
    );
    expect(await screen.findByRole("button", { name: "Key the field again" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Accept the mark" })).toBeTruthy();
    const reject = screen.getByRole("button", { name: "Reject" });
    expect((reject as HTMLButtonElement).disabled).toBe(true); // a reason first
    await userEvent.selectOptions(screen.getByLabelText("Reject because"), "incomplete");
    await userEvent.click(reject);
    expect(await screen.findByRole("button", { name: "Reject: are you sure?" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Reject: are you sure?" }));
    await waitFor(() =>
      expect(api.calls.find((c) => c.path.endsWith("/decision"))?.body).toEqual({
        decision: "reject",
        reason: "incomplete",
      }),
    );
    expect((await screen.findByText(/The document is now/)).textContent).toContain("Rejected");
  });

  test("other exceptions offer only rejection; a refused decision says why", async () => {
    show(
      documentReplies({
        [`GET /api/v1/supervision/documents/${DOC}`]: {
          status: 200,
          body: documentOut({ reason: "wrong_crop" }),
        },
        [`POST /api/v1/supervision/documents/${DOC}/decision`]: {
          status: 409,
          body: { code: "not_in_exception_queue" },
        },
      }),
      `/supervision/documents/${DOC}`,
    );
    await screen.findByText(/A field was cropped wrongly/);
    expect(screen.queryByRole("button", { name: "Key the field again" })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Reject because"), "duplicate");
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    await userEvent.click(screen.getByRole("button", { name: "Reject: are you sure?" }));
    expect(
      await screen.findByText("This document is no longer waiting for a decision."),
    ).toBeTruthy();
  });

  test("a failed document is retried; priority moves its open work", async () => {
    const api = show(
      documentReplies({
        [`GET /api/v1/supervision/documents/${DOC}`]: {
          status: 200,
          body: documentOut({ state: "failed", review_status: null, reason: null }),
        },
        [`POST /api/v1/supervision/documents/${DOC}/retry`]: {
          status: 200,
          body: { state: "classified" },
        },
        [`POST /api/v1/supervision/documents/${DOC}/priority`]: {
          status: 200,
          body: { tasks: 4 },
        },
      }),
      `/supervision/documents/${DOC}`,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Retry processing" }));
    expect((await screen.findByText(/The document is now/)).textContent).toContain("Classified");
    await userEvent.selectOptions(screen.getByLabelText("Priority (9 goes first)"), "9");
    await userEvent.click(screen.getByRole("button", { name: "Set priority" }));
    expect(await screen.findByText("4 fields moved.")).toBeTruthy();
    expect(api.calls.find((c) => c.path.endsWith("/priority"))?.body).toEqual({ priority: 9 });
  });

  test("a document whose form is unknown still offers its decisions", async () => {
    show(
      documentReplies({
        [`GET /api/v1/supervision/documents/${DOC}`]: {
          status: 409,
          body: { code: "form_unknown" },
        },
      }),
      `/supervision/documents/${DOC}`,
    );
    expect(
      await screen.findByText(
        "The form of this document is not known, so its fields cannot be shown.",
      ),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reject" })).toBeTruthy();
  });
});
