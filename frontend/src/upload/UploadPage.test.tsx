import { act, render, screen, waitFor } from "@testing-library/react";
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
  return { id, status, reason: null, size: 9, page_count: null, ...over };
}

function show(replies: Parameters<typeof fakeApi>[0]) {
  const api = fakeApi({ "GET /api/v1/batches/forms": { status: 200, body: FORMS }, ...replies });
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
    const create = api.calls.find((c) => c.path === "/api/v1/batches");
    expect(create?.body).toEqual({ form_hint: "demo_bank.aof_individual" });
    const files = api.calls.filter((c) => c.path.endsWith("/files"));
    expect(files.map((c) => c.body)).toEqual(["one", "two"]);
    expect(files.map((c) => decodeURIComponent(c.headers.get("X-File-Name") ?? ""))).toEqual([
      "আবেদন ১.pdf",
      "form 2.pdf",
    ]);
    expect(files.every((c) => !c.path.includes("pdf"))).toBe(true);
    expect(files[0]?.headers.get("Content-Type")).toBe("application/octet-stream");
    expect(api.calls.filter((c) => c.path === "/api/v1/batches")).toHaveLength(1);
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

  test("after submitting, statuses are polled until every file is settled", async () => {
    let polls = 0;
    const api = show({
      "POST /api/v1/batches": { status: 201, body: batch("open") },
      [`POST /api/v1/batches/${BATCH}/files`]: { status: 201, body: upload("upl_1", "received") },
      [`POST /api/v1/batches/${BATCH}/submit`]: { status: 200, body: batch("submitted") },
      [`GET /api/v1/batches/${BATCH}`]: () => {
        polls += 1;
        return {
          status: 200,
          body: {
            ...batch("submitted"),
            uploads: [
              polls < 2
                ? upload("upl_1", "received")
                : upload("upl_1", "decoded", { page_count: 3 }),
            ],
          },
        };
      },
    });
    await userEvent.upload(await screen.findByLabelText(/Choose files/), [file("a.pdf")]);
    await screen.findByText(/Received/);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await userEvent.click(screen.getByRole("button", { name: /Submit/ }));
    await screen.findByText(/Checking the files/);
    expect(screen.queryByLabelText(/Choose files/)).toBeNull(); // the batch takes no more
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6_500);
    });
    expect(await screen.findByText(/3 pages/)).toBeTruthy();
    const before = polls;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(polls).toBe(before); // settled: no more polling
    expect(api.calls.some((c) => c.path.endsWith("/submit"))).toBe(true);
  });
});
