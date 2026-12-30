import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { Schemas } from "../api/client";
import { makeQueryClient, Providers } from "../app/App";
import { ROUTES } from "../app/routes";
import { pick } from "../test/actions";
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

afterEach(() => vi.restoreAllMocks());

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

const READING: Schemas["ReadingReportOut"] = {
  documents: 2,
  types: [{ type: "date", fields: 8, right: 5, wrong: 2, unread: 1 }],
  critical: [
    {
      form_id: "demo_bank.aof_individual",
      label: "NID number",
      label_bn: null,
      fields: 2,
      right: 1,
      wrong: 1,
      unread: 0,
    },
  ],
};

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
  refused_pages: { queue: "refused_pages", state: null, count: 1, oldest: SINCE },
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
    "GET /api/v1/supervision/reading": { status: 200, body: READING },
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
    const list = (await screen.findByRole("heading", { name: "What is waiting" }))
      .nextElementSibling as HTMLElement;
    const cards = within(list)
      .getAllByRole("listitem")
      .map((c) => [...c.querySelectorAll("h3, .tabular-nums")].map((e) => e.textContent));
    expect(cards).toEqual([
      ["Stopped", "3"],
      ["To check", "12"],
      ["To settle", "1"],
      ["Pages to identify", "3"],
    ]);
    expect(within(list).getByText("1 being worked on")).toBeTruthy();
    // each queue says how many wait in it, and why
    expect(screen.getByText(/A required field is illegible:/).textContent).toMatch(/: 2$/);
    expect(screen.getByRole("tab", { name: /Refused pages/ }).textContent).toBe("Refused pages1");
    await userEvent.click(screen.getByRole("tab", { name: /Stopped documents/ }));
    expect((await screen.findByText(/Failed · A page failed/)).textContent).toMatch(/: 1$/);
  });

  test("pages refused by QA have their own queue, with the reason translated", async () => {
    show(
      overviewReplies({
        "GET /api/v1/supervision/exceptions": {
          status: 200,
          body: {
            items: [
              { queue: "pages", id: PAGE, state: "rejected", reason: "bitonal_scan", since: SINCE },
            ],
            next_cursor: null,
          },
        },
      }),
      "/supervision",
    );
    await userEvent.click(await screen.findByRole("tab", { name: /Refused pages/ }));
    expect(await screen.findByText(PAGE)).toBeTruthy();
    expect(screen.queryByRole("link", { name: PAGE })).toBeNull();
    expect(
      screen.getByText("Rejected · Scanned in black and white only (scan in greyscale)", {
        exact: false,
      }),
    ).toBeTruthy();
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
    const stopped = screen.getByRole("tab", { name: /Stopped documents/ });
    await userEvent.click(stopped);
    expect(stopped.getAttribute("aria-selected")).toBe("true");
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
    await screen.findByRole("heading", { name: "Needs your decision" });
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
    label_bn: null,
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
    decided: over.state === undefined ? "agreed" : null,
    reading: null,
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
    number: 1042,
    state: "in_review",
    review_status: "exception",
    reason: "required_field_illegible",
    warnings: [],
    fields: [
      field({}),
      field({
        name: "nid_number",
        label: "NID number",
        label_bn: null,
        pii: "government_id",
        value: "••••••••••789",
        masked: true,
        region: [20, 60, 80, 10],
      }),
      field({
        name: "father_name",
        label: "Father's name",
        label_bn: null,
        state: "reviewed",
        value: null,
        mark: "illegible",
      }),
    ],
    pages: [{ id: PAGE, form_page: 1, width_px: 2480, height_px: 3508, homography: null }],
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

describe("how well the computer read", () => {
  const cells = (name: string) =>
    within(screen.getByRole("cell", { name }).closest("tr") as HTMLElement)
      .getAllByRole("cell")
      .slice(1)
      .map((c) => c.textContent);

  test("counts per kind of value and per important value, for a day or a week", async () => {
    const api = show(overviewReplies(), "/supervision");
    expect(await screen.findByText("2 finished forms")).toBeTruthy();
    expect(cells("Dates")).toEqual(["5", "2", "1"]);
    expect(cells("NID number")).toEqual(["1", "1", "0"]);
    await userEvent.click(screen.getByRole("tab", { name: "Last 7 days" }));
    await waitFor(() =>
      expect(api.calls.filter((c) => c.path.endsWith("/reading")).map((c) => c.query.days)).toEqual(
        ["1", "7"],
      ),
    );
  });
});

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

  test("a finished form says how it was decided, and downloads after a recent sign-in", async () => {
    let recent = false;
    const saved: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      saved.push(this.download);
    });
    const events = [
      { kind: "received", at: "2026-12-29T04:32:00Z", reason: null, user_id: null },
      { kind: "settled", at: "2026-12-29T04:51:00Z", reason: null, user_id: null },
      { kind: "downloaded", at: "2026-12-29T05:00:00Z", reason: "csv", user_id: "usr_1" },
    ];
    const api = show(
      documentReplies({
        [`GET /api/v1/supervision/documents/${DOC}`]: {
          status: 200,
          body: documentOut({
            state: "exported",
            review_status: "done",
            reason: null,
            fields: [
              field({}),
              field({ name: "a", label: "A", decided: "settled", reading: "wrong" }),
              field({ name: "b", label: "B", decided: "one", reading: "right" }),
            ],
          }),
        },
        [`GET /api/v1/supervision/documents/${DOC}/history`]: { status: 200, body: events },
        [`POST /api/v1/supervision/documents/${DOC}/download`]: () =>
          recent
            ? { status: 200, bytes: PNG, contentType: "text/csv" }
            : {
                status: 401,
                body: { code: "reauthentication_required", status: 401 },
              },
      }),
      `/supervision/documents/${DOC}`,
    );
    expect(await screen.findByText("Two people agreed")).toBeTruthy();
    expect(screen.getByText("Settled by a senior")).toBeTruthy();
    expect(screen.getByText("Read by the computer, confirmed by a person")).toBeTruthy();
    const count = (name: string) => screen.getByText(name).nextElementSibling?.textContent;
    expect(count("Values on the form")).toBe("3");
    expect(count("Corrected by people")).toBe("1");

    const download = async () => {
      await userEvent.click(screen.getByRole("button", { name: "Download" }));
      await userEvent.click(await screen.findByRole("menuitem", { name: "For Excel (CSV)" }));
    };
    await download();
    const again = await screen.findByRole("link", { name: "Sign in again" });
    expect(again.getAttribute("href")).toBe("/api/v1/auth/login?reauth=true");
    expect(saved).toEqual([]);
    recent = true;
    await download();
    await waitFor(() => expect(saved).toEqual(["form-1042.csv"]));
    expect(api.calls.filter((c) => c.path.endsWith("/download"))[1]?.body).toEqual({
      format: "csv",
    });

    await userEvent.click(screen.getByRole("tab", { name: "History" }));
    expect(await screen.findByText("Differences settled by a senior")).toBeTruthy();
    expect(screen.getByText("by usr_1")).toBeTruthy();
  });

  test("a form still being checked can't be downloaded", async () => {
    show(documentReplies(), `/supervision/documents/${DOC}`);
    expect(await screen.findByText("RAHIM")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Download" })).toBeNull();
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
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Reject this document?" });
    const reject = () => within(dialog).getByRole("button", { name: "Reject" });
    expect((reject() as HTMLButtonElement).disabled).toBe(true); // a reason first
    await pick("Reject because", "The document is incomplete");
    await userEvent.click(reject());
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
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    await pick("Reject because", "It is a duplicate");
    await userEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Reject" }),
    );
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
    await pick("Priority (9 goes first)", "9");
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

// ---------------------------------------------------------------- classification and alignment

const FORMS = [
  {
    form_id: "demo_bank.aof_individual",
    version: "1.0.0",
    title: "Account opening",
    pages: [
      { number: 1, width_mm: 210, height_mm: 297 },
      { number: 2, width_mm: 210, height_mm: 297 },
    ],
  },
];

function classifyReplies(over: Replies = {}): Replies {
  return {
    "GET /api/v1/supervision/forms": { status: 200, body: FORMS },
    [`GET /api/v1/supervision/pages/${PAGE}/image`]: {
      status: 200,
      bytes: PNG,
      contentType: "image/png",
    },
    ...over,
  };
}

describe("classification", () => {
  test("the queue links a waiting page to its classification", async () => {
    show(
      overviewReplies({
        "GET /api/v1/supervision/exceptions": {
          status: 200,
          body: {
            items: [{ queue: "classification", id: PAGE, state: null, reason: null, since: SINCE }],
            next_cursor: null,
          },
        },
      }),
      "/supervision",
    );
    const link = await screen.findByRole("link", { name: PAGE });
    expect(link.getAttribute("href")).toBe(`/supervision/pages/${PAGE}/classify`);
  });

  test("a page is classified as a page of a published form", async () => {
    const api = show(
      classifyReplies({
        [`POST /api/v1/supervision/pages/${PAGE}/classification`]: {
          status: 200,
          body: { assembly_queued: true },
        },
      }),
      `/supervision/pages/${PAGE}/classify`,
    );
    expect(
      await screen.findByRole("img", { name: "The page to classify, as scanned" }),
    ).toBeTruthy();
    const submit = screen.getByRole("button", { name: "Classify" });
    expect((submit as HTMLButtonElement).disabled).toBe(true); // a form first
    await pick("Form", "Account opening (version 1.0.0)");
    await pick("Page of the form", "Page 2");
    await userEvent.click(submit);
    expect(
      await screen.findByText("Classified. The upload is being put together into documents."),
    ).toBeTruthy();
    expect(api.calls.find((c) => c.path.endsWith("/classification"))?.body).toEqual({
      kind: "form_page",
      form_id: "demo_bank.aof_individual",
      version: "1.0.0",
      page: 2,
    });
    expect(api.calls.filter((c) => c.path.endsWith("/image"))).toHaveLength(1);
  });

  test("a blank page needs no form; a refusal says why", async () => {
    const api = show(
      classifyReplies({
        [`POST /api/v1/supervision/pages/${PAGE}/classification`]: {
          status: 409,
          body: { code: "page_not_waiting" },
        },
      }),
      `/supervision/pages/${PAGE}/classify`,
    );
    await userEvent.click(await screen.findByRole("radio", { name: "A blank page" }));
    expect(screen.queryByLabelText("Form")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Classify" }));
    expect(
      await screen.findByText("This page is no longer waiting for classification."),
    ).toBeTruthy();
    expect(api.calls.find((c) => c.path.endsWith("/classification"))?.body).toEqual({
      kind: "blank",
    });
  });
});

function alignReplies(over: Replies = {}): Replies {
  return documentReplies({
    [`GET /api/v1/supervision/documents/${DOC}`]: {
      status: 200,
      body: documentOut({ state: "classified", review_status: null, reason: null }),
    },
    [`GET /api/v1/supervision/documents/${DOC}/pages`]: {
      status: 200,
      body: [
        {
          id: PAGE,
          form_page: 1,
          status: "alignment_failed",
          reason: "alignment_failed",
          width_px: 1000,
          height_px: 1400,
          width_mm: 210,
          height_mm: 297,
          alignment_method: null,
          homography: null,
        },
      ],
    },
    ...over,
  });
}

describe("alignment", () => {
  test("corners are moved with the keyboard and sent clockwise from top left", async () => {
    const api = show(
      alignReplies({
        [`POST /api/v1/supervision/pages/${PAGE}/alignment`]: {
          status: 200,
          body: { cropping: true },
        },
      }),
      `/supervision/documents/${DOC}`,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Align page 1 by hand" }));
    await screen.findByRole("img", { name: "Page 1 with the form's corners marked" });
    // no alignment yet: the corners start 5% inside the scan
    expect(screen.getByRole("button", { name: "Top left (50, 70)" })).toBeTruthy();
    await userEvent.keyboard("3{Shift>}{ArrowRight}{/Shift}{ArrowDown}");
    expect(screen.getByRole("button", { name: "Bottom right (960, 1331)" })).toBeTruthy();
    await userEvent.keyboard("{Enter}");
    expect(
      await screen.findByText(
        "Aligned. The document's fields are being cut out again and go back to review.",
      ),
    ).toBeTruthy();
    expect(api.calls.find((c) => c.path.endsWith("/alignment"))?.body).toEqual({
      corners: [
        [50, 70],
        [950, 70],
        [960, 1331],
        [50, 1330],
      ],
    });
  });

  test("impossible corners are refused with the reason; Esc leaves the editor", async () => {
    show(
      alignReplies({
        [`POST /api/v1/supervision/pages/${PAGE}/alignment`]: {
          status: 422,
          body: { code: "corners_not_clockwise" },
        },
      }),
      `/supervision/documents/${DOC}`,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Align page 1 by hand" }));
    await userEvent.click(await screen.findByRole("button", { name: "Align the page" }));
    expect(await screen.findByText(/The corners are in the wrong order/)).toBeTruthy();
    await userEvent.keyboard("{Escape}");
    expect(
      await screen.findByRole("img", { name: "Page 1 of the document, as scanned" }),
    ).toBeTruthy();
  });

  test("an aligned page starts from its current alignment", async () => {
    show(
      documentReplies({
        [`GET /api/v1/supervision/documents/${DOC}`]: {
          status: 200,
          body: documentOut({ reason: "wrong_crop" }),
        },
      }),
      `/supervision/documents/${DOC}`,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Align page 1 by hand" }));
    // homography 10 px/mm + (5, 7): the A4 corners
    expect(await screen.findByRole("button", { name: "Bottom right (2105, 2977)" })).toBeTruthy();
  });
});
