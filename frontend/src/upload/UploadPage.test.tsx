import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { makeQueryClient, Providers } from "../app/App";
import { fakeApi } from "../test/fakeApi";
import { UploadPage } from "./UploadPage";

const BATCH = "bat_0190f3a0c0de7000800000000000cccc";
const NOW = "2026-11-28T10:00:00Z";
const FORMS = [{ form_id: "demo_bank.aof_individual", version: "1.0.0", title: "Account opening" }];

function batch(status: string) {
  return {
    id: BATCH,
    channel: "upload",
    status,
    form_hint: "demo_bank.aof_individual",
    created_at: NOW,
    submitted_at: null,
  };
}

function upload(id: string, status: string, over: Record<string, unknown> = {}) {
  return { id, status, reason: null, size: 9, page_count: null, pages: [], ...over };
}

function pages(outcome: string, count: number, reason: string | null = null) {
  return { outcome, reason, count };
}

const REFUSED = upload("upl_1", "decoded", {
  page_count: 8,
  pages: [pages("refused", 8, "bitonal_scan")],
});

/** The caller's batches, as the server lists them. */
function recent(...batches: unknown[]) {
  return { status: 200, body: { items: batches, next_cursor: null } };
}

function show(replies: Parameters<typeof fakeApi>[0]) {
  const api = fakeApi({
    "GET /api/v1/batches/forms": { status: 200, body: FORMS },
    "GET /api/v1/batches": recent(),
    ...replies,
  });
  render(
    <Providers api={api.client} queries={makeQueryClient()}>
      <UploadPage />
    </Providers>,
  );
  return api;
}

function file(name: string, content = "synthetic"): File {
  return new File([content], name, { type: "application/pdf" });
}

describe("upload", () => {
  afterEach(() => vi.useRealTimers());

  test("files go into one batch with the form hint, their names only in a header", async () => {
    let sent = 0;
    const api = show({
      "POST /api/v1/batches": { status: 201, body: batch("open") },
      [`POST /api/v1/batches/${BATCH}/files`]: () => {
        sent += 1;
        return { status: 201, body: upload(`upl_${sent}`, "received") };
      },
    });
    await screen.findByRole("option", { name: "Account opening" });
    await userEvent.selectOptions(screen.getByLabelText(/Form/), "demo_bank.aof_individual");
    await userEvent.upload(screen.getByLabelText(/Choose files/), [
      file("আবেদন ১.pdf", "one"),
      file("form 2.pdf", "two"),
    ]);
    await waitFor(() => expect(screen.getAllByText(/Received/)).toHaveLength(2));
    const create = api.calls.find((c) => c.path === "/api/v1/batches" && c.method === "POST");
    expect(create?.body).toEqual({ form_hint: "demo_bank.aof_individual" });
    const files = api.calls.filter((c) => c.path.endsWith("/files"));
    expect(files.map((c) => c.body)).toEqual(["one", "two"]);
    expect(files.map((c) => decodeURIComponent(c.headers.get("X-File-Name") ?? ""))).toEqual([
      "আবেদন ১.pdf",
      "form 2.pdf",
    ]);
    expect(files.every((c) => !c.path.includes("pdf"))).toBe(true);
    expect(files[0]?.headers.get("Content-Type")).toBe("application/octet-stream");
    expect(
      api.calls.filter((c) => c.path === "/api/v1/batches" && c.method === "POST"),
    ).toHaveLength(1);
  });

  test("a refused upload says why", async () => {
    show({
      "POST /api/v1/batches": { status: 201, body: batch("open") },
      [`POST /api/v1/batches/${BATCH}/files`]: {
        status: 413,
        body: { code: "content_too_large" },
      },
    });
    await userEvent.upload(await screen.findByLabelText(/Choose files/), [file("big.pdf")]);
    expect(await screen.findByText(/too large/i)).toBeTruthy();
  });

  test("without submitting, a file is followed until its pages are refused, and why", async () => {
    let polls = 0;
    show({
      "POST /api/v1/batches": { status: 201, body: batch("open") },
      [`POST /api/v1/batches/${BATCH}/files`]: { status: 201, body: upload("upl_1", "received") },
      "GET /api/v1/batches": () => {
        polls += 1;
        if (polls === 1) return recent();
        const now = [
          upload("upl_1", "received"),
          upload("upl_1", "decoded", { page_count: 8, pages: [pages("processing", 8)] }),
          REFUSED,
        ][Math.min(polls - 2, 2)];
        return recent({ ...batch("open"), uploads: [now] });
      },
    });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await userEvent.upload(await screen.findByLabelText(/Choose files/), [file("a.pdf")]);
    await screen.findByText(/Received/);
    await act(() => vi.advanceTimersByTimeAsync(3_100));
    expect(await screen.findByText(/8 pages are being checked/)).toBeTruthy();
    await act(() => vi.advanceTimersByTimeAsync(3_100));
    const row = (await screen.findByText(/8 pages refused/)).closest("tr");
    expect(row?.textContent).toMatch(/a\.pdf.*black and white only \(scan in greyscale\)/);
    expect(screen.getByText(/were not accepted/)).toBeTruthy();
    expect(screen.queryByText("Every file is accounted for.")).toBeNull();
    const before = polls;
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(polls).toBe(before); // settled: no more polling
  });

  test("after a refresh the open batch goes on, and earlier ones are still listed", async () => {
    let status = "open";
    const older = "bat_0190f3a0c0de7000800000000000dddd";
    const api = show({
      [`POST /api/v1/batches/${BATCH}/submit`]: () => {
        status = "submitted";
        return { status: 200, body: batch("submitted") };
      },
      "GET /api/v1/batches": () =>
        recent(
          { ...batch(status), uploads: [REFUSED] },
          {
            ...batch("submitted"),
            id: older,
            uploads: [
              upload("upl_2", "decoded", {
                page_count: 4,
                pages: [pages("accepted", 3), pages("supervisor", 1, "form_unknown")],
              }),
            ],
          },
        ),
    });
    expect(await screen.findByText(/8 pages refused/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Your earlier uploads" })).toBeTruthy();
    expect(screen.getByText("3 pages read")).toBeTruthy();
    expect(screen.getByText(/waiting for a supervisor.*not recognised/)).toBeTruthy();
    expect(screen.getAllByText("File 1 (0.1 MB)")).toHaveLength(2);
    expect(screen.getByText(/File names can contain customer names/)).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Submit the batch (1 file)" }));
    await userEvent.click(await screen.findByRole("button", { name: "Upload more files" }));
    expect(screen.getByLabelText(/Choose files/)).toBeTruthy(); // a new batch can start
    expect(screen.queryByRole("button", { name: /Submit/ })).toBeNull();
    expect(screen.getByText(/8 pages refused/)).toBeTruthy(); // among the earlier ones now
    expect(api.calls.filter((c) => c.path === "/api/v1/batches" && c.method === "POST")).toEqual(
      [],
    );
  });

  test("accepted black-and-white pages say that their readings need care", async () => {
    const pagesRead = [pages("accepted", 8, "bitonal_scan")];
    show({
      "GET /api/v1/batches": recent({
        ...batch("open"),
        uploads: [upload("upl_1", "decoded", { page_count: 8, pages: pagesRead })],
      }),
    });
    const outcome = await screen.findByText(/8 pages read/);
    expect(outcome.textContent).toMatch(/black and white.*check every value/);
    expect(screen.getByText("Every file is accounted for.")).toBeTruthy();
  });

  test("files added while others are being sent are sent too", async () => {
    let sent = 0;
    const api = show({
      "POST /api/v1/batches": { status: 201, body: batch("open") },
      [`POST /api/v1/batches/${BATCH}/files`]: () => {
        sent += 1;
        return { status: 201, body: upload(`upl_${sent}`, "received") };
      },
    });
    const input = await screen.findByLabelText(/Choose files/);
    fireEvent.change(input, { target: { files: [file("a.pdf")] } });
    fireEvent.change(input, { target: { files: [file("b.pdf")] } });
    await waitFor(() => expect(screen.getAllByText(/Received/)).toHaveLength(2));
    expect(
      api.calls.filter((c) => c.path === "/api/v1/batches" && c.method === "POST"),
    ).toHaveLength(1);
  });

  test("a batch that cannot be created is shown on the file, not left waiting", async () => {
    show({ "POST /api/v1/batches": { status: 429, body: { code: "rate_limited" } } });
    await userEvent.upload(await screen.findByLabelText(/Choose files/), [file("a.pdf")]);
    expect(await screen.findByText(/Too many files at once/)).toBeTruthy();
    expect(screen.queryByText("Waiting")).toBeNull();
  });
});
