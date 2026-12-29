import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

/** Chooses an option in the select named ``label``, as a person does: open it, then click. */
export async function pick(label: string | RegExp, option: string): Promise<void> {
  await userEvent.click(await screen.findByRole("combobox", { name: label }));
  await userEvent.click(await screen.findByRole("option", { name: option }));
}

/** Chooses an item in the menu behind the button named ``button``. */
export async function menu(button: string | RegExp, item: string, role = "menuitem") {
  await userEvent.click(await screen.findByRole("button", { name: button }));
  await userEvent.click(await screen.findByRole(role, { name: item }));
}
