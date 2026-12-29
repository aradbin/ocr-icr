import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { makeQueryClient, Providers } from "../app/App";
import { ROUTES } from "../app/routes";
import { fakeApi, session } from "../test/fakeApi";
import { LOCALE_KEY } from "./locale";

afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
});

function show(signedIn = true) {
  const api = fakeApi({
    "GET /api/v1/auth/session": signedIn
      ? { status: 200, body: session() }
      : { status: 401, body: { code: "unauthenticated" } },
  });
  return render(
    <Providers api={api.client} queries={makeQueryClient()}>
      <RouterProvider router={createMemoryRouter(ROUTES)} />
    </Providers>,
  );
}

test("the switch changes every string, the page language and title, and is remembered", async () => {
  const first = show();
  await screen.findByRole("navigation", { name: "Main" });
  expect(document.documentElement.lang).toBe("en");
  const button = screen.getByRole("button", { name: "বাংলা" });
  expect(button.lang).toBe("bn");
  await userEvent.click(button);
  const nav = screen.getByRole("navigation", { name: "প্রধান মেনু" });
  expect([...nav.querySelectorAll("a")].map((a) => a.textContent)).toEqual(["হোম", "যাচাই", "আপলোড"]);
  expect(document.documentElement.lang).toBe("bn");
  expect(document.title).toBe("OCR/ICR তথ্য সংগ্রহ");
  expect({ ...window.localStorage }).toEqual({ [LOCALE_KEY]: "bn" }); // a language code only
  first.unmount();

  show();
  await userEvent.click(await screen.findByRole("button", { name: "English" }));
  expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy();
  expect(window.localStorage.getItem(LOCALE_KEY)).toBe("en");
});

test("the sign-in page offers the language before anyone signs in", async () => {
  show(false);
  await userEvent.click(await screen.findByRole("button", { name: "বাংলা" }));
  expect(screen.getByRole("link", { name: "সাইন ইন করুন" })).toBeTruthy();
});

test("an unknown stored value, or blocked storage, falls back to English", async () => {
  window.localStorage.setItem(LOCALE_KEY, "xx");
  show(false).unmount();
  expect(document.documentElement.lang).toBe("en");
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  show(false);
  await userEvent.click(await screen.findByRole("button", { name: "বাংলা" }));
  expect(screen.getByRole("link", { name: "সাইন ইন করুন" })).toBeTruthy();
});
