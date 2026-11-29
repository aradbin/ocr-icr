import { defineConfig } from "@playwright/test";

/**
 * End-to-end test against the development stack (step 19d; deploy/compose/e2e-test.sh starts it).
 * The stack's TLS certificates come from an internal CA generated for each run, so the browser
 * accepts them (ignoreHTTPSErrors); every hop inside the stack still verifies against that CA.
 * OCRICR_E2E_CHROMIUM points at a preinstalled Chromium where Playwright's own is not installed.
 */
export default defineConfig({
  testDir: "e2e",
  timeout: 15 * 60_000,
  expect: { timeout: 60_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  use: {
    ignoreHTTPSErrors: true,
    trace: "off",
    launchOptions: process.env.OCRICR_E2E_CHROMIUM
      ? { executablePath: process.env.OCRICR_E2E_CHROMIUM }
      : {},
  },
});
