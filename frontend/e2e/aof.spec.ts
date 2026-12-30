/**
 * End to end on the development stack (Phase 1 plan §8; step 19d-2), in a real browser, as people
 * work: sign-in through Keycloak, configuration through maker-checker, upload, blind double
 * keying from the keyboard, adjudication of a mismatch, verification, and the exports (JSON and
 * CSV file drops, a signed webhook) checked where they land. Synthetic data only.
 *
 * Inputs (deploy/compose/e2e-test.sh sets them): OCRICR_E2E_BATCH, the directory written by
 * deploy/compose/dev/e2e_batch.py; OCRICR_E2E_PASSWORD_FILE, the synthetic users' password.
 *
 * With OCRICR_E2E_DEMO=1 it runs against the installed demo kit (deploy/demo/test.sh), which has
 * its file drops already and no webhook receiver: that script checks the exported files itself.
 * OCRICR_E2E_ONE_PERSON=1 runs the demo's own way of working instead: one account does it all
 * (ADR 0050).
 */
import { createHmac, timingSafeEqual } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { type Browser, expect, type Page, test } from "@playwright/test";

const APP = process.env.OCRICR_E2E_APP ?? "https://localhost:8443";
const OBSERVER = process.env.OCRICR_E2E_OBSERVER ?? "https://localhost:8446";
const DEMO = process.env.OCRICR_E2E_DEMO === "1";
const ONE_PERSON = process.env.OCRICR_E2E_ONE_PERSON === "1";
const BATCH = required("OCRICR_E2E_BATCH");
const PASSWORD = readFileSync(required("OCRICR_E2E_PASSWORD_FILE"), "utf8").trim();
const FORM_ID = "demo_bank.aof_individual";
const MISTYPED = "nid_number"; // a double-review field operator2 gets wrong, for adjudication
const PACE_MS = 700; // between fields: faster than people key, slower than the rate limit

type Step = { action: string; text?: string; key?: string; double: boolean };
const KEYING: Record<string, Step> = JSON.parse(readFileSync(join(BATCH, "keying.json"), "utf8"));

function required(name: string): string {
  const value = process.env[name];
  if (!value) {
    throw new Error(`${name} is not set (run deploy/compose/e2e-test.sh)`);
  }
  return value;
}

async function signIn(browser: Browser, user: string): Promise<Page> {
  const context = await browser.newContext();
  const page = await context.newPage();
  await page.goto(`${APP}/api/v1/auth/login`);
  await page.locator("#username").fill(user);
  await page.locator("#password").fill(PASSWORD);
  await page.locator("#kc-login").click();
  await page.waitForURL(`${APP}/`);
  return page;
}

/** A call to the API as the signed-in person: their cookies, their CSRF token. */
async function api(page: Page, method: string, path: string, data?: unknown): Promise<unknown> {
  const session = (await (await page.request.get(`${APP}/api/v1/auth/session`)).json()) as {
    csrf_token: string;
  };
  const response = await page.request.fetch(`${APP}${path}`, {
    method,
    data,
    headers: { "X-CSRF-Token": session.csrf_token },
  });
  expect(response.ok(), `${method} ${path}: ${response.status()} ${await response.text()}`).toBe(
    true,
  );
  return response.json();
}

async function fourEyes(maker: Page, checker: Page, body: Record<string, unknown>): Promise<void> {
  const change = (await api(maker, "POST", "/api/v1/change-requests/destination-create", {
    reason: "End-to-end test destination",
    ...body,
  })) as { id: string };
  const approved = (await api(
    checker,
    "POST",
    `/api/v1/change-requests/destination-create/${change.id}/approve`,
  )) as { status: string };
  expect(approved.status).toBe("approved");
}

/**
 * Field mode from the keyboard until no task is left for ``page``'s person. Returns the fields
 * done. ``wrong`` names a field to key wrongly (its last digit changed).
 */
async function keyAll(page: Page, path: "review" | "adjudication", wrong?: string) {
  await page.goto(`${APP}/${path}`);
  const surface = page.locator("section[data-field]");
  const empty = page.getByText("No fields are waiting for you right now.");
  const warning = page.getByText("press Enter again to keep it", { exact: false });
  const retry = page.getByText("This could not be saved. Please try again.");
  const done: string[] = [];
  const deadline = Date.now() + 5 * 60_000;
  let emptyChecks = 0;
  for (;;) {
    await expect(surface.or(empty)).toBeVisible();
    if (await empty.isVisible()) {
      // Empty between pre-fetches, or while the pipeline still works: only an empty queue
      // three checks in a row, after some work, is the end.
      emptyChecks += 1;
      if ((done.length > 0 && emptyChecks >= 3) || Date.now() > deadline) {
        return done;
      }
      await page.waitForTimeout(2_000);
      await page.getByRole("button", { name: "Check again" }).click();
      continue;
    }
    emptyChecks = 0;
    const field = (await surface.getAttribute("data-field")) ?? "";
    const step = KEYING[field];
    expect(step, `keying instructions for ${field}`).toBeDefined();
    if (!step) {
      return done;
    }
    if (path === "adjudication") {
      const keys = await surface.locator("[data-keyed]").allTextContents();
      const right = keys.indexOf(shown(step));
      expect(right, `a key equal to the truth among ${keys.join(" | ")}`).toBeGreaterThanOrEqual(0);
      await page.keyboard.press(`Alt+${right + 1}`);
    } else if (step.action === "empty") {
      await page.keyboard.press("Alt+e");
    } else if (step.action === "choice" || step.action === "flag") {
      await page.keyboard.press(step.key ?? "");
    } else {
      const text = step.text ?? "";
      await page.keyboard.type(field === wrong ? text.slice(0, -1) + mistyped(text) : text);
    }
    if (step.action !== "empty" && path === "review") {
      await page.keyboard.press("Enter");
    }
    // The next field, the end, a warning to confirm, or "try again" (Enter again).
    const next = page.locator(`section[data-field]:not([data-field="${field}"])`);
    const advanced = next.or(empty);
    for (let attempt = 0; ; attempt += 1) {
      await expect(advanced.or(warning).or(retry)).toBeVisible();
      if (await advanced.isVisible()) {
        break;
      }
      expect(attempt, `${field} could not be saved`).toBeLessThan(5);
      await page.waitForTimeout(PACE_MS * 3);
      await page.keyboard.press("Enter");
      try {
        await expect(advanced).toBeVisible({ timeout: 5_000 });
        break;
      } catch {
        // still the same field: a warning to confirm or another "try again"
      }
    }
    done.push(field);
    // A person's pace: the API's per-user rate limit (T29) is not for scripts to exceed.
    await page.waitForTimeout(PACE_MS);
  }
}

function mistyped(text: string): string {
  return text.endsWith("1") ? "2" : "1";
}

/** How field mode shows a keyed value (dates as typed into the mask, DD/MM/YYYY). */
function shown(step: Step): string {
  const text = step.text ?? "";
  return step.action === "date" ? `${text.slice(0, 2)}/${text.slice(2, 4)}/${text.slice(4)}` : text;
}

async function poll<T>(read: () => Promise<T | null>, what: string): Promise<T> {
  const deadline = Date.now() + 3 * 60_000;
  for (;;) {
    const value = await read();
    if (value !== null) {
      return value;
    }
    if (Date.now() > deadline) {
      throw new Error(`timed out waiting for ${what}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 2_000));
  }
}

/** Configuration, four eyes: two file drops and a webhook; the maker picks up its secret. */
async function configureExports(browser: Browser): Promise<string> {
  const config1 = await signIn(browser, "config1");
  const config2 = await signIn(browser, "config2");
  await fourEyes(config1, config2, {
    name: "E2E JSON",
    kind: "file_drop",
    folder: "e2e-json",
    format: "json",
  });
  await fourEyes(config1, config2, {
    name: "E2E CSV",
    kind: "file_drop",
    folder: "e2e-csv",
    format: "csv",
    form_id: FORM_ID,
    csv_columns: ["nid_number", "applicant_name"],
  });
  await fourEyes(config1, config2, {
    name: "E2E webhook",
    kind: "webhook",
    url: "https://webhook-receiver:8446/hook",
  });
  const destinations = (await api(config1, "GET", "/api/v1/export-destinations")) as {
    id: string;
    kind: string;
  }[];
  const webhook = destinations.find((d) => d.kind === "webhook");
  expect(webhook).toBeDefined();
  const { secret } = (await api(
    config1,
    "POST",
    `/api/v1/export-destinations/${webhook?.id}/secret`,
  )) as { secret: string };
  return secret;
}

/** Verified and exported: the signed webhook, then the two file drops. */
async function checkExports(page: Page, secret: string): Promise<void> {
  const observer = page.request;
  const delivery = await poll(async () => {
    const received = (await (await observer.get(`${OBSERVER}/deliveries`)).json()) as {
      headers: Record<string, string>;
      body: string;
    }[];
    return received[0] ?? null;
  }, "the webhook delivery");
  const body = Buffer.from(delivery.body, "base64");
  const signature = delivery.headers["X-Ocricr-Signature"] ?? "";
  const [, t, v1] = /^t=(\d+),v1=([0-9a-f]{64})$/.exec(signature) ?? [];
  expect(t, `signature header ${signature}`).toBeDefined();
  const expected = createHmac("sha256", Buffer.from(secret, "utf8"))
    .update(Buffer.concat([Buffer.from(`${t}.${delivery.headers["X-Ocricr-Delivery"]}.`), body]))
    .digest();
  expect(timingSafeEqual(expected, Buffer.from(v1 ?? "", "hex"))).toBe(true);
  expect(delivery.headers["Idempotency-Key"]).toBe(delivery.headers["X-Ocricr-Delivery"]);
  const result = JSON.parse(body.toString("utf8")) as {
    document_id: string;
    state: string;
    fields: { name: string; final: { normalized: unknown } | null }[];
  };
  expect(result.document_id).toBe(delivery.headers["X-Ocricr-Document"]);
  const nid = result.fields.find((f) => f.name === MISTYPED);
  expect(nid?.final?.normalized).toBe(KEYING[MISTYPED]?.text); // the adjudicated, right value

  const dropped = async (folder: string) =>
    poll(async () => {
      const files = (await (await observer.get(`${OBSERVER}/drop/${folder}`)).json()) as Record<
        string,
        string
      >;
      const content = Object.values(files)[0];
      return content ? Buffer.from(content, "base64").toString("utf8") : null;
    }, `the ${folder} file`);
  const json = JSON.parse(await dropped("e2e-json")) as { document_id: string };
  expect(json.document_id).toBe(result.document_id);
  const csv = await dropped("e2e-csv");
  expect(csv).toContain(KEYING[MISTYPED]?.text ?? "missing");
}

test("a synthetic AOF from upload to signed exports", async ({ browser }) => {
  test.skip(ONE_PERSON, "checked by two people and a third");
  const webhookSecret = DEMO ? "" : await configureExports(browser);

  // Upload: the AOF (duplex, stamped), a bitonal scan and a corrupt file.
  const operator1 = await signIn(browser, "operator1");
  await operator1.goto(`${APP}/upload`);
  await operator1
    .locator('input[type="file"]')
    .setInputFiles(["aof.tif", "bitonal.tif", "corrupt.tif"].map((f) => join(BATCH, f)));
  // Each file's outcome shows before the batch is submitted, and again after a refresh.
  const finished = "Some files or pages were not accepted";
  const outcomes = [
    "2 pages read",
    "2 blank pages skipped",
    DEMO // the demo accepts black-and-white scans; this one lacks the form's second page
      ? "1 page is waiting for a supervisor. A page of the form is missing"
      : "1 page refused. Scanned in black and white only (scan in greyscale)",
    "Refused: the file could not be read.",
  ];
  await expect(operator1.getByText(finished)).toBeVisible({ timeout: 180_000 });
  await expect(operator1.getByRole("cell", { name: "bitonal.tif" })).toBeVisible();
  for (const outcome of outcomes) {
    await expect(operator1.getByText(outcome)).toBeVisible();
  }
  await operator1.reload();
  for (const outcome of outcomes) {
    await expect(operator1.getByText(outcome)).toBeVisible();
  }
  await operator1.getByRole("button", { name: "Submit the batch (3 files)" }).click();
  await expect(operator1.getByRole("button", { name: "Upload more files" })).toBeVisible();

  // Blind double keying: operator1 keys every field; operator2 the second keys, one wrong.
  const first = await keyAll(operator1, "review");
  expect(new Set(first)).toEqual(new Set(Object.keys(KEYING)));
  const operator2 = await signIn(browser, "operator2");
  const second = await keyAll(operator2, "review", MISTYPED);
  const doubles = Object.keys(KEYING).filter((f) => KEYING[f]?.double);
  for (const field of doubles) {
    expect(second).toContain(field);
  }

  // The mismatch goes to a third person, who keyed neither.
  const senior = await signIn(browser, "senior1");
  expect(await keyAll(senior, "adjudication")).toEqual([MISTYPED]);

  if (!DEMO) {
    await checkExports(senior, webhookSecret);
  }

  // Supervisors see the refused page and the refused file, each with its reason.
  const supervisor = await signIn(browser, "supervisor1");
  await supervisor.goto(`${APP}/supervision`);
  if (!DEMO) {
    await supervisor.getByRole("tab", { name: "Refused pages" }).click();
    await expect(
      supervisor.getByText("Scanned in black and white only", { exact: false }),
    ).toBeVisible();
  }
  await supervisor.getByRole("tab", { name: "Refused uploads" }).click();
  await expect(supervisor.getByText("The file could not be read", { exact: false })).toBeVisible();
});

test("one account takes a form from upload to download", async ({ browser }) => {
  test.skip(!ONE_PERSON, "the demo with one account only");
  const page = await signIn(browser, "demo1");
  await page.goto(`${APP}/upload`);
  await page.locator('input[type="file"]').setInputFiles(join(BATCH, "aof.tif"));
  await expect(page.getByText("2 pages read")).toBeVisible({ timeout: 180_000 });
  await page.getByRole("button", { name: "Submit the batch (1 file)" }).click();
  await expect(page.getByRole("button", { name: "Upload more files" })).toBeVisible();

  // Every value once, the doubly checked ones too.
  const done = await keyAll(page, "review");
  expect([...done].sort()).toEqual(Object.keys(KEYING).sort());

  // The finished form, and its file.
  await page.goto(`${APP}/forms`);
  await page.locator('a[href^="/supervision/documents/"]').first().click();
  await page.getByRole("button", { name: "Download" }).click();
  const file = page.waitForEvent("download");
  await page.getByRole("menuitem", { name: "For Excel (CSV)" }).click();
  const csv = readFileSync(await (await file).path(), "utf8");
  expect(csv).toContain(KEYING[MISTYPED]?.text ?? "missing");
});
