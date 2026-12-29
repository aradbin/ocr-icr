import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, test } from "vitest";
import { makeQueryClient, Providers } from "../app/App";
import { ROUTES } from "../app/routes";
import { pick } from "../test/actions";
import { fakeApi, session } from "../test/fakeApi";
import { endOfDay, startOfDay } from "./ExportsPage";

const ME = "usr_0190f3a0c0de7000800000000000aaaa";
const OTHER = "usr_0190f3a0c0de7000800000000000bbbb";
const DEST = "dst_0190f3a0c0de7000800000000000d0d0";
const DOC = "doc_0190f3a0c0de7000800000000000d0c1";
const CHG = "chg_0190f3a0c0de7000800000000000c0c0";
const SUPERVISOR = session({
  user_id: ME,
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
  return api;
}

function change(maker: string, status = "pending") {
  return {
    id: CHG,
    kind: "bulk_export",
    status,
    payload: {},
    diff: { bulk_export: { destination: "CBS", documents: 42, include_exported: false } },
    reason: "Verified before the CBS folder existed",
    maker,
    created_at: "2026-11-29T09:00:00Z",
    decided_by: null,
    decided_at: null,
    decision_note: null,
  };
}

const DESTINATIONS = {
  status: 200,
  body: [{ id: DEST, name: "CBS", kind: "file_drop", format: "json", form_id: null }],
};

describe("bulk exports", () => {
  test("a request names a destination, a local date range and a reason", async () => {
    const api = show(
      {
        "GET /api/v1/bulk-exports/destinations": DESTINATIONS,
        "GET /api/v1/bulk-exports": { status: 200, body: { items: [], next_cursor: null } },
        "POST /api/v1/change-requests/bulk-export": { status: 201, body: change(ME) },
      },
      "/exports",
    );
    const user = userEvent.setup();
    expect(await screen.findByText("No bulk exports have been requested.")).toBeTruthy();
    const submit = screen.getByRole("button", { name: "Request" });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    await pick("Destination", "CBS");
    await user.type(screen.getByLabelText("Verified from"), "2026-11-01");
    await user.type(screen.getByLabelText("to (inclusive)"), "2026-11-28");
    await user.type(screen.getByLabelText("Reason"), "Before the folder existed");
    await user.click(submit);
    await screen.findByText(/Requested: 42 documents/);
    const post = api.calls.find((c) => c.method === "POST");
    expect(post?.body).toEqual({
      destination_id: DEST,
      verified_after: startOfDay("2026-11-01"),
      verified_before: endOfDay("2026-11-28"),
      include_exported: false,
      reason: "Before the folder existed",
    });
  });

  test("another supervisor approves; the maker can only withdraw", async () => {
    const api = show(
      {
        "GET /api/v1/bulk-exports/destinations": DESTINATIONS,
        "GET /api/v1/bulk-exports": {
          status: 200,
          body: { items: [change(OTHER)], next_cursor: null },
        },
        [`POST /api/v1/change-requests/bulk-export/${CHG}/approve`]: {
          status: 401,
          body: {
            type: "urn:ocricr:problem:reauthentication_required",
            title: "x",
            status: 401,
            code: "reauthentication_required",
            request_id: "req_0123456789abcdef01234567",
          },
        },
      },
      "/exports",
    );
    const user = userEvent.setup();
    const row = (await screen.findByText("Verified before the CBS folder existed")).closest(
      "tr",
    ) as HTMLElement;
    expect(within(row).getByText("42")).toBeTruthy();
    expect(within(row).getByText("Waiting for approval")).toBeTruthy();
    expect(within(row).queryByRole("button", { name: "Withdraw" })).toBeNull();
    await user.click(within(row).getByRole("button", { name: "Approve" }));
    const link = await within(row).findByRole("link", { name: "Sign in again" });
    expect(link.getAttribute("href")).toBe("/api/v1/auth/login?reauth=true");
    expect(api.calls.some((c) => c.path.endsWith("/approve"))).toBe(true);
  });

  test("the maker sees withdraw, not approve", async () => {
    show(
      {
        "GET /api/v1/bulk-exports/destinations": DESTINATIONS,
        "GET /api/v1/bulk-exports": {
          status: 200,
          body: { items: [change(ME)], next_cursor: null },
        },
      },
      "/exports",
    );
    const row = (await screen.findByText("Verified before the CBS folder existed")).closest(
      "tr",
    ) as HTMLElement;
    expect(within(row).getByRole("button", { name: "Withdraw" })).toBeTruthy();
    expect(within(row).queryByRole("button", { name: "Approve" })).toBeNull();
  });

  test("the nav offers exports only with export.request", async () => {
    show({}, "/", session({ roles: ["operator"], permissions: ["task.work"] }));
    await screen.findByRole("link", { name: "Home" });
    expect(screen.queryByRole("link", { name: "Exports" })).toBeNull();
  });

  test("a document shows its delivery receipts", async () => {
    show(
      {
        [`GET /api/v1/supervision/documents/${DOC}/deliveries`]: {
          status: 200,
          body: [
            {
              id: "dlv_0190f3a0c0de7000800000000000e0e0",
              destination_id: DEST,
              generation: "verified",
              required: true,
              status: "failed",
              attempts: 3,
              format: "json",
              payload_sha256: "a".repeat(64),
              payload_bytes: 1200,
              target: null,
              response_status: 503,
              reason: "webhook_server_error",
              created_at: "2026-11-29T09:00:00Z",
              updated_at: "2026-11-29T09:05:00Z",
              delivered_at: null,
            },
          ],
        },
      },
      `/supervision/documents/${DOC}`,
    );
    await userEvent.click(await screen.findByRole("tab", { name: "Deliveries" }));
    const table = (await screen.findByRole("heading", { name: "Deliveries" })).closest(
      "section",
    ) as HTMLElement;
    await within(table).findByText(/The receiver had an error/);
    expect(within(table).getByText(/^Failed/)).toBeTruthy();
    expect(within(table).getByText(/The receiver had an error/)).toBeTruthy();
    expect(within(table).getByText(/HTTP 503/)).toBeTruthy();
    expect(within(table).getByText(/3 attempts/)).toBeTruthy();
    expect(within(table).getByText("aaaaaaaaaaaa")).toBeTruthy();
  });
});
