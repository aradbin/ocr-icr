import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { Schemas } from "../api/client";
import { makeQueryClient, Providers } from "../app/App";
import { LOCALE_KEY } from "../i18n/locale";
import { fakeApi } from "../test/fakeApi";
import { FieldMode } from "./FieldMode";

type Detail = Schemas["TaskDetailOut"];
const LEASE = "2026-11-28T10:00:00Z";
const PNG = new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" });

function task(id: string, field: string, kind: "key" | "adjudicate" = "key") {
  return {
    id,
    kind,
    document_id: "doc_1",
    field_name: field,
    field_type: "char_boxes",
    lease_expires_at: LEASE,
  };
}

function detail(id: string, over: Partial<Detail> = {}): Detail {
  return {
    ...task(id, "applicant_name"),
    form_id: "demo_bank.aof_individual",
    form_version: "1.0.0",
    label: "Applicant name",
    label_bn: null,
    required: true,
    rules: {
      kind: "text",
      pattern: "^[A-Z .'\\-]*$",
      max_length: 30,
      uppercase: true,
      options: [],
    },
    keyed: [],
    proposal: null,
    card: null,
    ...over,
  };
}

/** A fake review backend: tasks handed out in order, three at a time. */
function backend(
  details: Detail[],
  submit: (body: unknown) => { status: number; body?: unknown },
  extra: Parameters<typeof fakeApi>[0] = {},
) {
  const left = [...details];
  const held: Detail[] = [];
  const replies: Parameters<typeof fakeApi>[0] = {
    "POST /api/v1/review/tasks/next": () => {
      while (held.length < 3 && left.length > 0) {
        held.push(left.shift() as Detail);
      }
      return {
        status: 200,
        body: held.map((d) => ({
          ...task(d.id, d.field_name, d.kind),
          document_id: d.document_id,
        })),
      };
    },
  };
  const next = replies["POST /api/v1/review/tasks/next"];
  if (next !== undefined) {
    replies["POST /api/v1/review/adjudications/next"] = next;
  }
  for (const d of details) {
    replies[`GET /api/v1/review/tasks/${d.id}`] = { status: 200, body: d };
    replies[`GET /api/v1/review/tasks/${d.id}/crop`] = {
      status: 200,
      bytes: PNG,
      contentType: "image/png",
    };
    const done = (body: unknown) => {
      const reply = submit(body);
      if (reply.status === 200 || reply.status === 204) {
        held.splice(
          held.findIndex((h) => h.id === d.id),
          1,
        );
      }
      return reply;
    };
    replies[`POST /api/v1/review/tasks/${d.id}`] = () => done(undefined);
    replies[`POST /api/v1/review/adjudications/${d.id}`] = () => done(undefined);
    replies[`POST /api/v1/review/tasks/${d.id}/skip`] = () => done(undefined);
    replies[`POST /api/v1/review/tasks/${d.id}/wrong-crop`] = () => done(undefined);
  }
  return fakeApi({ ...replies, ...extra });
}

const OK = {
  status: 200,
  body: { field_state: "final", document_status: "in_review", warnings: [] },
};

function show(api: ReturnType<typeof fakeApi>, kind: "key" | "adjudicate" = "key") {
  render(
    <Providers api={api.client} queries={makeQueryClient()}>
      <MemoryRouter>
        <FieldMode kind={kind} />
      </MemoryRouter>
    </Providers>,
  );
}

function bodyOf(call: { body: unknown } | undefined): Record<string, unknown> {
  return (call?.body ?? {}) as Record<string, unknown>;
}

function posts(api: ReturnType<typeof fakeApi>, suffix = "") {
  return api.calls.filter(
    (c) => c.method === "POST" && !c.path.endsWith("/next") && c.path.endsWith(suffix),
  );
}

test("in Bangla, a field shows its Bangla label, or the English one if the form has none", async () => {
  window.localStorage.setItem(LOCALE_KEY, "bn");
  const { client } = backend(
    [detail("rvt_1", { label_bn: "আবেদনকারীর নাম" }), detail("rvt_2")],
    () => ({ status: 204 }),
  );
  render(
    <Providers api={client} queries={makeQueryClient()}>
      <FieldMode kind="key" />
    </Providers>,
  );
  await userEvent.type(await screen.findByRole("textbox", { name: "আবেদনকারীর নাম" }), "A{Enter}");
  expect(await screen.findByRole("textbox", { name: "Applicant name" })).toBeTruthy();
  window.localStorage.clear();
});

describe("field mode", () => {
  test("keys a field from its crop and shows the next one at once", async () => {
    const api = backend([detail("tsk_1"), detail("tsk_2", { label: "Father's name" })], () => OK);
    show(api);
    const input = await screen.findByLabelText("Applicant name");
    expect(screen.getByRole("img", { name: "The field Applicant name, as scanned" })).toBeTruthy();
    await userEvent.type(input, "md. rahim2{Enter}");
    await waitFor(() => expect(posts(api)).toHaveLength(1));
    const body = bodyOf(posts(api)[0]);
    expect(body.value).toBe("MD. RAHIM"); // upper-cased; the digit was refused while typing
    expect(body.mark).toBeNull();
    expect(typeof body.duration_ms).toBe("number");
    expect(await screen.findByLabelText("Father's name")).toBeTruthy();
  });

  test("a machine reading is marked, and Enter confirms it", async () => {
    const date = { pattern: "^[0-9/.\\- ]*$", max_length: 10, uppercase: false, options: [] };
    const api = backend(
      [
        detail("tsk_1", {
          label: "Date of birth",
          rules: { kind: "date", ...date },
          proposal: "05031990",
        }),
        detail("tsk_2"),
      ],
      () => OK,
    );
    show(api);
    const input = await screen.findByLabelText<HTMLInputElement>("Date of birth");
    expect(input.value).toBe("05/03/1990");
    expect(screen.getByRole("note").textContent).toContain("Compare it with the picture");
    expect(posts(api)).toHaveLength(0); // nothing is sent before a person confirms
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(posts(api)).toHaveLength(1));
    expect(bodyOf(posts(api)[0]).value).toBe("05/03/1990");
    expect((await screen.findByLabelText<HTMLInputElement>("Applicant name")).value).toBe("");
    expect(screen.queryByRole("note")).toBeNull(); // no reading: an empty input, no notice
  });

  test("a value from the ID card is shown with its picture and the form's authority", async () => {
    const card = { state: "read", offered: true, image: true } as const;
    const api = backend([detail("tsk_1", { proposal: "RAHIM", card })], () => OK, {
      "GET /api/v1/review/tasks/tsk_1/card": { status: 200, bytes: PNG, contentType: "image/png" },
    });
    show(api);
    const input = await screen.findByLabelText<HTMLInputElement>("Applicant name");
    expect(input.value).toBe("RAHIM");
    expect(screen.getByAltText(/Applicant name on the ID card/)).toBeTruthy();
    expect(screen.getByRole("note").textContent).toContain("enter what the form says");
  });

  test.each([
    ["conflict", "do not agree"],
    ["unreadable", "could not be read"],
    ["unmatched", "not clear which one"],
    ["not_found", "No ID card could be read"],
  ] as const)("an ID card without a usable value says why: %s", async (state, message) => {
    const card = { state, offered: false, image: false };
    show(backend([detail("tsk_1", { card })], () => OK));
    expect((await screen.findByLabelText<HTMLInputElement>("Applicant name")).value).toBe("");
    expect(screen.getByRole("note").textContent).toContain(message);
  });

  test("typing replaces a wrong machine reading", async () => {
    const api = backend([detail("tsk_1", { proposal: "RAHLM" })], () => OK);
    show(api);
    await screen.findByLabelText("Applicant name");
    await userEvent.keyboard("rahim{Enter}");
    await waitFor(() => expect(posts(api)).toHaveLength(1));
    expect(bodyOf(posts(api)[0]).value).toBe("RAHIM");
  });

  test("a ticked box read by machine is confirmed or changed by key", async () => {
    const rules = { kind: "flag", pattern: null, max_length: null, uppercase: false, options: [] };
    const api = backend(
      [detail("tsk_1", { label: "Declaration", rules: rules as Detail["rules"], proposal: false })],
      () => OK,
    );
    show(api);
    const no = await screen.findByRole("radio", { name: "Not ticked" });
    expect(no.getAttribute("aria-checked")).toBe("true");
    await userEvent.keyboard("y{Enter}");
    await waitFor(() => expect(posts(api)).toHaveLength(1));
    expect(bodyOf(posts(api)[0]).value).toBe(true);
  });

  test("validator warnings are shown, and Enter again confirms them", async () => {
    let calls = 0;
    const api = backend(
      [
        detail("tsk_1", {
          label: "NID number",
          rules: {
            kind: "text",
            pattern: "^[0-9]*$",
            max_length: 17,
            uppercase: false,
            options: [],
          },
        }),
      ],
      () => {
        calls += 1;
        return calls === 1
          ? {
              status: 422,
              body: {
                code: "warnings_unconfirmed",
                errors: [{ loc: ["body", "confirmed_warnings"], type: "nid_format" }],
              },
            }
          : OK;
      },
    );
    show(api);
    await userEvent.type(await screen.findByLabelText("NID number"), "12345{Enter}");
    expect(await screen.findByText("This does not look like a NID number.")).toBeTruthy();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(posts(api)).toHaveLength(2));
    expect(bodyOf(posts(api)[1]).confirmed_warnings).toEqual(["nid_format"]);
  });

  test("Alt+I marks the field illegible", async () => {
    const api = backend([detail("tsk_1")], () => OK);
    show(api);
    await screen.findByLabelText("Applicant name");
    await userEvent.keyboard("{Alt>}i{/Alt}");
    await waitFor(() => expect(posts(api)).toHaveLength(1));
    expect(posts(api)[0]?.body).toMatchObject({ value: null, mark: "illegible" });
  });

  test("number keys choose an option, Y and N answer a tick box", async () => {
    const api = backend(
      [
        detail("tsk_1", {
          label: "Gender",
          rules: {
            kind: "choice",
            pattern: null,
            max_length: null,
            uppercase: false,
            options: [
              { value: "male", label: "Male", label_bn: "পুরুষ" },
              { value: "female", label: "Female", label_bn: null },
            ],
          },
        }),
        detail("tsk_2", {
          label: "SMS alerts",
          field_type: "checkbox",
          rules: { kind: "flag", pattern: null, max_length: null, uppercase: false, options: [] },
        }),
      ],
      () => OK,
    );
    show(api);
    await screen.findByRole("radiogroup", { name: "Gender" });
    await userEvent.keyboard("2{Enter}");
    await screen.findByRole("radiogroup", { name: "SMS alerts" });
    expect(screen.getByText("Ticked")).toBeTruthy();
    await userEvent.keyboard("n{Enter}");
    await waitFor(() => expect(posts(api)).toHaveLength(2));
    expect(posts(api).map((c) => bodyOf(c).value)).toEqual(["female", false]);
  });

  test("options show their Bangla labels in Bangla, English where there is none", async () => {
    window.localStorage.setItem(LOCALE_KEY, "bn");
    const options = [
      { value: "male", label: "Male", label_bn: "পুরুষ" },
      { value: "female", label: "Female", label_bn: null },
    ];
    const rules = {
      kind: "choice" as const,
      pattern: null,
      max_length: null,
      uppercase: false,
      options,
    };
    show(backend([detail("tsk_1", { label: "Gender", label_bn: "লিঙ্গ", rules })], () => OK));
    const group = await screen.findByRole("radiogroup", { name: "লিঙ্গ" });
    expect(within(group).getByRole("radio", { name: /পুরুষ/ })).toBeTruthy();
    expect(within(group).getByRole("radio", { name: /Female/ })).toBeTruthy();
    window.localStorage.clear();
  });

  test("an empty value is not sent", async () => {
    const api = backend([detail("tsk_1")], () => OK);
    show(api);
    await screen.findByLabelText("Applicant name");
    await userEvent.keyboard("{Enter}");
    expect(
      await screen.findByText("Type the value, or mark the field illegible or empty."),
    ).toBeTruthy();
    expect(posts(api)).toHaveLength(0);
  });

  test("wrong crop needs Alt+W twice", async () => {
    const api = backend([detail("tsk_1")], () => ({ status: 204 }));
    show(api);
    await screen.findByLabelText("Applicant name");
    await userEvent.keyboard("{Alt>}w{/Alt}");
    expect(await screen.findByText(/Press Alt\+W again/)).toBeTruthy();
    expect(posts(api, "/wrong-crop")).toHaveLength(0);
    await userEvent.keyboard("{Alt>}w{/Alt}");
    await waitFor(() => expect(posts(api, "/wrong-crop")).toHaveLength(1));
  });

  test("a task given to someone else is dropped without fuss", async () => {
    const api = backend([detail("tsk_1"), detail("tsk_2", { label: "Father's name" })], () => ({
      status: 409,
      body: { code: "task_not_held" },
    }));
    show(api);
    await userEvent.type(await screen.findByLabelText("Applicant name"), "RAHIM{Enter}");
    expect(await screen.findByLabelText("Father's name")).toBeTruthy();
  });

  test("says so when nothing is waiting", async () => {
    show(backend([], () => OK));
    expect(await screen.findByText("No fields are waiting for you right now.")).toBeTruthy();
  });
});

describe("adjudication", () => {
  const birth = detail("tsk_9", {
    kind: "adjudicate",
    label: "Date of birth",
    rules: {
      kind: "date",
      pattern: "^[0-9/.\\- ]*$",
      max_length: 10,
      uppercase: false,
      options: [],
    },
    keyed: [
      { value: "05031990", mark: null },
      { value: "05031991", mark: null },
    ],
  });
  const sent = (api: ReturnType<typeof fakeApi>) => posts(api, "/adjudications/tsk_9").map(bodyOf);

  test("shows what both people typed, marks what differs, and Alt+2 takes the second", async () => {
    const api = backend([birth], () => OK);
    show(api, "adjudicate");
    await screen.findByText("First person");
    const typed = [...document.querySelectorAll("[data-keyed]")];
    expect(typed.map((e) => e.textContent)).toEqual(["05/03/1990", "05/03/1991"]);
    expect(typed.map((e) => e.querySelector("mark")?.textContent)).toEqual(["0", "1"]);
    expect(screen.queryByRole("textbox")).toBeNull(); // only when neither is right
    await userEvent.keyboard("{Alt>}2{/Alt}");
    await waitFor(() => expect(sent(api)).toHaveLength(1));
    expect(sent(api)[0]).toMatchObject({ value: "05/03/1991", mark: null });
  });

  test("a value with a warning is taken only when it is confirmed", async () => {
    let calls = 0;
    const api = backend([birth], () => {
      calls += 1;
      return calls > 1
        ? OK
        : {
            status: 422,
            body: {
              code: "warnings_unconfirmed",
              errors: [{ loc: ["body", "confirmed_warnings"], type: "not_in_future" }],
            },
          };
    });
    show(api, "adjudicate");
    await userEvent.click(
      (await screen.findAllByRole("button", { name: /Use this/ }))[0] as Element,
    );
    await screen.findByText("This date is in the future.");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(sent(api)).toHaveLength(2));
    expect(sent(api)[1]).toMatchObject({
      value: "05/03/1990",
      confirmed_warnings: ["not_in_future"],
    });
  });

  test("a third value can be typed when neither is right", async () => {
    const api = backend([birth], () => OK);
    show(api, "adjudicate");
    await userEvent.click(await screen.findByRole("button", { name: "Type it myself" }));
    await userEvent.keyboard("06031990{Enter}");
    await waitFor(() => expect(sent(api)).toHaveLength(1));
    expect(sent(api)[0]).toMatchObject({ value: "06/03/1990", mark: null });
  });

  test("a mark is taken as the mark it is", async () => {
    const keyed = [
      { value: null, mark: "illegible" as const },
      { value: "05031991", mark: null },
    ];
    const api = backend([{ ...birth, keyed }], () => OK);
    show(api, "adjudicate");
    await screen.findByText("First person");
    await userEvent.keyboard("1");
    await waitFor(() => expect(sent(api)).toHaveLength(1));
    expect(sent(api)[0]).toMatchObject({ value: null, mark: "illegible" });
  });
});

describe("undo", () => {
  afterEach(() => vi.restoreAllMocks());

  test("Alt+U within 30 seconds reopens the last field and sends a correction", async () => {
    const api = backend([detail("tsk_1"), detail("tsk_2", { label: "Father's name" })], () => OK, {
      "POST /api/v1/review/tasks/tsk_1/correct": OK,
    });
    show(api);
    await userEvent.type(await screen.findByLabelText("Applicant name"), "RAHIM{Enter}");
    await screen.findByLabelText("Father's name");
    expect(screen.getByText(/Previous value \(30 s\)/)).toBeTruthy();
    await userEvent.keyboard("{Alt>}u{/Alt}");
    expect(await screen.findByText(/Correcting the field you just submitted/)).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Applicant name"), "KARIM{Enter}");
    await waitFor(() => expect(posts(api, "/correct")).toHaveLength(1));
    expect(posts(api, "/correct")[0]?.path).toBe("/api/v1/review/tasks/tsk_1/correct");
    expect(posts(api, "/correct")[0]?.body).toMatchObject({ value: "KARIM", mark: null });
    expect(await screen.findByLabelText("Father's name")).toBeTruthy(); // back to the queue
  });

  test("Escape leaves a correction without sending it", async () => {
    const api = backend([detail("tsk_1"), detail("tsk_2", { label: "Father's name" })], () => OK);
    show(api);
    await userEvent.type(await screen.findByLabelText("Applicant name"), "RAHIM{Enter}");
    await screen.findByLabelText("Father's name");
    await userEvent.keyboard("{Alt>}u{/Alt}");
    await screen.findByText(/Correcting the field you just submitted/);
    await userEvent.keyboard("{Escape}");
    expect(await screen.findByLabelText("Father's name")).toBeTruthy();
    expect(posts(api, "/correct")).toHaveLength(0);
  });

  test("after 30 seconds there is nothing to undo", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    const api = backend([detail("tsk_1"), detail("tsk_2", { label: "Father's name" })], () => OK);
    show(api);
    await userEvent.type(await screen.findByLabelText("Applicant name"), "RAHIM{Enter}");
    await screen.findByLabelText("Father's name");
    now += 31_000;
    await userEvent.keyboard("{Alt>}u{/Alt}");
    expect(await screen.findByText(/There is nothing to undo/)).toBeTruthy();
    expect(screen.getByLabelText("Father's name")).toBeTruthy();
  });

  test("a correction the server refuses says why", async () => {
    const api = backend([detail("tsk_1"), detail("tsk_2", { label: "Father's name" })], () => OK, {
      "POST /api/v1/review/tasks/tsk_1/correct": {
        status: 409,
        body: { code: "undo_window_passed" },
      },
    });
    show(api);
    await userEvent.type(await screen.findByLabelText("Applicant name"), "RAHIM{Enter}");
    await screen.findByLabelText("Father's name");
    await userEvent.keyboard("{Alt>}u{/Alt}");
    await userEvent.type(await screen.findByLabelText("Applicant name"), "KARIM{Enter}");
    expect(await screen.findByText("The 30 seconds to undo have passed.")).toBeTruthy();
  });
});

describe("adjudicator's document mode", () => {
  const document = {
    id: "doc_1",
    form_id: "demo_bank.aof_individual",
    form_version: "1.0.0",
    state: "in_review",
    review_status: "in_review",
    reason: null,
    warnings: [],
    fields: [
      {
        name: "date_of_birth",
        label: "Date of birth",
        page: 1,
        region: [10, 20, 50, 8],
        type: "char_boxes",
        required: true,
        pii: "date_of_birth",
        state: "needs_review",
        value: null,
        masked: false,
        mark: null,
        produced_by: null,
        warnings: [],
        round: 1,
      },
      {
        name: "nid_number",
        label: "NID number",
        page: 1,
        region: [10, 40, 80, 8],
        type: "char_boxes",
        required: true,
        pii: "government_id",
        state: "final",
        value: "••••••••••789",
        masked: true,
        mark: null,
        produced_by: "agreement",
        warnings: [],
        round: 1,
      },
    ],
    pages: [
      {
        id: "pag_1",
        form_page: 1,
        width_px: 2100,
        height_px: 2970,
        homography: [10, 0, 0, 0, 10, 0, 0, 0, 1],
      },
    ],
  };
  const adjudication = detail("tsk_9", {
    kind: "adjudicate",
    field_name: "date_of_birth",
    label: "Date of birth",
    keyed: [
      { value: "05031990", mark: null },
      { value: "05031991", mark: null },
    ],
  });

  test("Alt+D shows the other fields masked and the field outlined on its page", async () => {
    const api = backend([adjudication], () => OK, {
      "GET /api/v1/review/tasks/tsk_9/document": { status: 200, body: document },
      "GET /api/v1/review/tasks/tsk_9/page": { status: 200, bytes: PNG, contentType: "image/png" },
    });
    show(api, "adjudicate");
    await screen.findByText("First person");
    expect(screen.getByRole("button", { name: "Whole form" })).toBeTruthy();
    await userEvent.keyboard("{Alt>}d{/Alt}");
    expect(await screen.findByText("••••••••••789")).toBeTruthy();
    const current = screen.getByRole("listitem", { current: true });
    expect(within(current).getByText("Date of birth")).toBeTruthy();
    const page = await screen.findByRole("img", { name: "Page 1 of the document, as scanned" });
    await waitFor(() => expect(page.querySelector("polygon")).toBeTruthy());
    expect(page.querySelector("polygon")?.getAttribute("points")).toBe(
      "100.0,200.0 600.0,200.0 600.0,280.0 100.0,280.0",
    );
    await userEvent.keyboard("{Alt>}d{/Alt}");
    expect(screen.queryByText("••••••••••789")).toBeNull();
    expect(api.calls.filter((c) => c.path.endsWith("/document"))).toHaveLength(1);
  });

  test("keyers have no document mode", async () => {
    const api = backend([detail("tsk_1")], () => OK);
    show(api);
    await screen.findByLabelText("Applicant name");
    expect(screen.queryByText("Whole form")).toBeNull();
    await userEvent.keyboard("{Alt>}d{/Alt}");
    expect(api.calls.some((c) => c.path.endsWith("/document"))).toBe(false);
  });
});

describe("the form around the field (ADR 0048)", () => {
  const H = [10, 0, 0, 0, 10, 0, 0, 0, 1];
  const field = (name: string, label: string, page: number, state = "open") => ({
    name,
    label,
    label_bn: null,
    page,
    region: [10, 20, 30, 5],
    state,
  });
  const form = (id: string, number: number, second = false) => ({
    document_id: id,
    number,
    second,
    fields: [
      field("branch", "Branch", 1, "done"),
      field("applicant_name", "Applicant name", 1),
      field("nominee", "Nominee", 2),
    ],
    pages: [1, 2].map((n) => ({ number: n, width_px: 2100, height_px: 2970, homography: H })),
  });
  const page = { status: 200, bytes: PNG, contentType: "image/png" };
  const views = (api: ReturnType<typeof fakeApi>) =>
    api.calls.filter((c) => c.path.includes("/form")).map((c) => c.path.split("/tasks/")[1]);

  test("shows the page with the field outlined, and follows the work", async () => {
    const api = backend(
      [detail("t1"), detail("t2", { field_name: "nominee", label: "Nominee" })],
      () => OK,
      {
        "GET /api/v1/review/tasks/t1/form": { status: 200, body: form("doc_1", 1042) },
        "GET /api/v1/review/tasks/t1/form/pages/1": page,
        "GET /api/v1/review/tasks/t2/form/pages/2": page,
      },
    );
    show(api);
    const user = userEvent.setup();
    expect(await screen.findByRole("heading", { name: "Form 1042" })).toBeTruthy();
    expect(screen.getByText("1 of 3")).toBeTruthy();
    const scan = await screen.findByRole("img", { name: "Page 1 of the document, as scanned" });
    expect(scan.querySelector(".region")?.getAttribute("points")).toBe(
      "100.0,200.0 400.0,200.0 400.0,250.0 100.0,250.0",
    );
    await user.keyboard("RAHIM{Enter}");
    // The next field is on page 2; the form itself and page 1 are not asked for again.
    expect(
      await screen.findByRole("img", { name: "Page 2 of the document, as scanned" }),
    ).toBeTruthy();
    expect(screen.getByText("2 of 3")).toBeTruthy();
    const current = screen
      .getAllByRole("listitem")
      .filter((li) => li.getAttribute("aria-current") === "true");
    expect(current.map((li) => li.textContent)).toEqual(["NomineeTo do"]);
    expect(views(api)).toEqual(["t1/form", "t1/form/pages/1", "t2/form/pages/2"]);
  });

  test("the next form replaces everything of the one before", async () => {
    const api = backend([detail("t1"), detail("t2", { document_id: "doc_2" })], () => OK, {
      "GET /api/v1/review/tasks/t1/form": { status: 200, body: form("doc_1", 1) },
      "GET /api/v1/review/tasks/t1/form/pages/1": page,
      "GET /api/v1/review/tasks/t2/form": { status: 200, body: form("doc_2", 2, true) },
      "GET /api/v1/review/tasks/t2/form/pages/1": page,
    });
    show(api);
    const user = userEvent.setup();
    await screen.findByRole("img", { name: "Page 1 of the document, as scanned" });
    await user.keyboard("RAHIM{Enter}");
    expect(await screen.findByRole("heading", { name: "Form 2" })).toBeTruthy();
    expect(screen.getByText(/^Second person: type what you see/)).toBeTruthy();
    await waitFor(() =>
      expect(views(api)).toEqual(["t1/form", "t1/form/pages/1", "t2/form", "t2/form/pages/1"]),
    );
  });

  test("turning a page keeps the keyboard in the entry box", async () => {
    const api = backend([detail("t1")], () => OK, {
      "GET /api/v1/review/tasks/t1/form": { status: 200, body: form("doc_1", 1) },
      "GET /api/v1/review/tasks/t1/form/pages/1": page,
      "GET /api/v1/review/tasks/t1/form/pages/2": page,
    });
    show(api);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Page 2" }));
    const turned = await screen.findByRole("img", { name: "Page 2 of the document, as scanned" });
    expect(turned.querySelector(".region")).toBeNull(); // the field is on page 1
    await user.keyboard("RAHIM{Enter}");
    await waitFor(() => expect(posts(api)).toHaveLength(1));
    expect(bodyOf(posts(api)[0]).value).toBe("RAHIM");
  });

  test("a form that can't be shown says so, and the field can still be keyed", async () => {
    const api = backend([detail("t1")], () => OK);
    show(api);
    expect(await screen.findByRole("alert")).toBeTruthy();
    await userEvent.setup().keyboard("RAHIM{Enter}");
    await waitFor(() => expect(posts(api)).toHaveLength(1));
  });
});
