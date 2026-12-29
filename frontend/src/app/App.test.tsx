import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, test, vi } from "vitest";
import { SESSION_KEY } from "../auth/session";
import { menu } from "../test/actions";
import { fakeApi, session } from "../test/fakeApi";
import { makeQueryClient, Providers } from "./App";
import * as layout from "./Layout";
import { ROUTES } from "./routes";
import { THEME_KEY } from "./theme";

function show(replies: Parameters<typeof fakeApi>[0], path = "/") {
  const api = fakeApi(replies);
  const router = createMemoryRouter(ROUTES, { initialEntries: [path] });
  const queries = makeQueryClient();
  render(
    <Providers api={api.client} queries={queries}>
      <RouterProvider router={router} />
    </Providers>,
  );
  return { ...api, router, queries };
}

describe("signing in", () => {
  test("without a session the sign-in page links to the login route", async () => {
    show({ "GET /api/v1/auth/session": { status: 401, body: { code: "unauthenticated" } } });
    const link = await screen.findByRole("link", { name: "Sign in" });
    expect(link.getAttribute("href")).toBe("/api/v1/auth/login");
    expect(screen.queryByRole("navigation")).toBeNull();
  });

  test("an operator sees only the menu items their permissions allow", async () => {
    show({ "GET /api/v1/auth/session": { status: 200, body: session() } });
    const nav = await screen.findByRole("navigation", { name: "Main" });
    const items = [...nav.querySelectorAll("a")].map((a) => a.textContent);
    expect(items).toEqual(["Home", "Check", "Upload", "Forms"]);
    await userEvent.click(screen.getByRole("button", { name: "Your account" }));
    expect(await screen.findByText("Role: Operator")).toBeTruthy();
  });

  test("an auditor sees configuration and audit, not review or upload", async () => {
    const auditor = session({ roles: ["auditor"], permissions: ["audit.read", "config.read"] });
    show({ "GET /api/v1/auth/session": { status: 200, body: auditor } });
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect([...nav.querySelectorAll("a")].map((a) => a.textContent)).toEqual([
      "Home",
      "Configuration",
      "Audit",
    ]);
  });

  test("a server error shows a reference, never the server's text", async () => {
    show({
      "GET /api/v1/auth/session": {
        status: 503,
        body: { code: "not_ready", title: "Detail that must not show", request_id: "req_abc" },
      },
    });
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText(/req_abc/)).toBeTruthy();
    expect(screen.queryByText(/Detail that must not show/)).toBeNull();
  });

  test("a session that ends says so on the sign-in page", async () => {
    let signedIn = true;
    const { queries } = show({
      "GET /api/v1/auth/session": () =>
        signedIn ? { status: 200, body: session() } : { status: 401, body: { code: "x" } },
    });
    await screen.findByRole("navigation", { name: "Main" });
    signedIn = false;
    await queries.invalidateQueries({ queryKey: SESSION_KEY }); // as on focus or a 401
    expect(await screen.findByText("Your session has ended. Please sign in again.")).toBeTruthy();
    expect(screen.queryByRole("navigation")).toBeNull();
  });

  test("unknown pages say so inside the layout", async () => {
    show({ "GET /api/v1/auth/session": { status: 200, body: session() } }, "/nowhere");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeTruthy();
  });
});

describe("signing out", () => {
  test("posts with the CSRF token, then opens the IdP's logout page", async () => {
    const leave = vi.spyOn(layout.browser, "leave").mockImplementation(() => {});
    const { calls } = show({
      "GET /api/v1/auth/session": { status: 200, body: session() },
      "POST /api/v1/auth/logout": {
        status: 200,
        body: { idp_logout_url: "https://idp.example.test/logout" },
      },
    });
    await menu("Your account", "Sign out");
    await waitFor(() => expect(leave).toHaveBeenCalledWith("https://idp.example.test/logout"));
    const post = calls.find((c) => c.method === "POST");
    expect(post?.headers.get("X-CSRF-Token")).toBe("csrf-test-token");
    const get = calls.find((c) => c.method === "GET");
    expect(get?.headers.get("X-CSRF-Token")).toBeNull();
  });

  test("without an IdP logout page, or with an unsafe one, it shows the signed-out page", async () => {
    const leave = vi.spyOn(layout.browser, "leave").mockImplementation(() => {});
    const { router } = show({
      "GET /api/v1/auth/session": { status: 200, body: session() },
      "POST /api/v1/auth/logout": { status: 200, body: { idp_logout_url: "javascript:alert(1)" } },
    });
    await menu("Your account", "Sign out");
    expect(await screen.findByRole("heading", { name: "Signed out" })).toBeTruthy();
    expect(router.state.location.pathname).toBe("/signed-out");
    expect(leave).not.toHaveBeenCalled();
  });
});

describe("your sessions", () => {
  const here = {
    id: "ses_0190f3a0c0de7000800000000000cccc",
    created_at: "2026-11-28T08:00:00Z",
    last_seen_at: "2026-11-28T08:10:00Z",
    expires_at: "2026-11-28T18:00:00Z",
    current: true,
  };
  const phone = { ...here, id: "ses_0190f3a0c0de7000800000000000dddd", current: false };

  test("the home page lists them and ends another one", async () => {
    const { calls } = show({
      "GET /api/v1/auth/session": { status: 200, body: session() },
      "GET /api/v1/auth/sessions": { status: 200, body: [here, phone] },
      [`POST /api/v1/auth/sessions/${phone.id}/revoke`]: { status: 200, body: { revoked: 1 } },
    });
    await screen.findByRole("heading", { name: "Where you are signed in" });
    expect(screen.getByText("This browser")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Sign out there" }));
    await waitFor(() =>
      expect(calls.some((c) => c.path === `/api/v1/auth/sessions/${phone.id}/revoke`)).toBe(true),
    );
    const posted = calls.find((c) => c.path.endsWith("/revoke"));
    expect(posted?.headers.get("X-CSRF-Token")).toBe("csrf-test-token");
  });

  test("signing out everywhere else asks for a recent sign-in when it needs one", async () => {
    show({
      "GET /api/v1/auth/session": { status: 200, body: session() },
      "GET /api/v1/auth/sessions": { status: 200, body: [here, phone] },
      "POST /api/v1/auth/sessions/revoke-others": {
        status: 401,
        body: { code: "reauthentication_required", status: 401 },
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Sign out everywhere else" }));
    expect(
      await screen.findByText("Signing out everywhere else needs a recent sign-in."),
    ).toBeTruthy();
    const again = screen.getByRole("link", { name: "Sign in again" });
    expect(again.getAttribute("href")).toBe("/api/v1/auth/login?reauth=true");
  });

  test("with only this session there is nothing else to sign out of", async () => {
    show({
      "GET /api/v1/auth/session": { status: 200, body: session() },
      "GET /api/v1/auth/sessions": { status: 200, body: [here] },
    });
    await screen.findByText("This browser");
    expect(screen.queryByRole("button", { name: "Sign out everywhere else" })).toBeNull();
  });
});

describe("the frame", () => {
  test("the theme is chosen with one button and remembered", async () => {
    show({ "GET /api/v1/auth/session": { status: 200, body: session() } });
    await userEvent.click(await screen.findByRole("button", { name: "Use the dark theme" }));
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");
    await userEvent.click(screen.getByRole("button", { name: "Use the light theme" }));
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    window.localStorage.clear();
  });

  test("the menu is folded to icons on a work screen, and the top bar says where you are", async () => {
    show({ "GET /api/v1/auth/session": { status: 200, body: session() } }, "/review");
    const place = await screen.findByRole("navigation", { name: "Where you are" });
    expect(place.textContent).toBe("Check");
    const sidebar = document.querySelector('[data-slot="sidebar"]');
    await waitFor(() => expect(sidebar?.getAttribute("data-state")).toBe("collapsed"));
    await userEvent.click(screen.getAllByRole("button", { name: /Open or close/ })[0] as Element);
    expect(sidebar?.getAttribute("data-state")).toBe("expanded");
  });
});
