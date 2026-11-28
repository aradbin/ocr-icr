import type { Schemas } from "../api/client";

export type Rules = Schemas["RulesOut"];
export type Value = string | boolean | null;

/**
 * What a keystroke may change the text to, under the field's keying rules (ADR 0030): upper-cased
 * for upper-case charsets, at most ``max_length``, matching ``pattern``. Returns ``null`` to refuse
 * the change, so the operator sees the input not accept a character the server would refuse.
 */
export function accept(rules: Rules, next: string): string | null {
  const text = rules.uppercase ? next.toUpperCase() : next;
  if (rules.max_length !== null && text.length > rules.max_length) {
    return null;
  }
  if (rules.pattern !== null && !new RegExp(rules.pattern, "u").test(text)) {
    return null;
  }
  return text;
}

/** Digits typed into a date field, shown as dd/mm/yyyy as the operator types. */
export function dateMask(next: string): string {
  const digits = next.replace(/[^0-9]/g, "").slice(0, 8);
  const parts = [digits.slice(0, 2), digits.slice(2, 4), digits.slice(4)];
  return parts.filter((p, i) => p !== "" || i === 0).join("/");
}

/** Whether a value is ready to submit (the server checks it again). */
export function complete(rules: Rules, value: Value): boolean {
  if (rules.kind === "flag") {
    return typeof value === "boolean";
  }
  if (typeof value !== "string" || value.trim() === "") {
    return false;
  }
  if (rules.kind === "date") {
    return /^\d{2}\/\d{2}\/\d{4}$/.test(value);
  }
  if (rules.kind === "choice") {
    return rules.options.some((o) => o.value === value);
  }
  return true;
}
