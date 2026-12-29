import bn from "./bn.json";
import en from "./en.json";

/** Every message ID, from the English catalogue: an unknown ID fails the type check. */
export type MessageId = keyof typeof en;

export type Locale = "en" | "bn";

/** Catalogues per locale (ICU MessageFormat): a missing Bangla message fails the type check. */
export const CATALOGS: Readonly<Record<Locale, Readonly<Record<MessageId, string>>>> = { en, bn };

export const DEFAULT_LOCALE: Locale = "en";

/** A message ID built from a server code (e.g. ``review.error.charset``), or ``fallback``. */
export function messageId(id: string, fallback: MessageId): MessageId {
  return Object.hasOwn(CATALOGS[DEFAULT_LOCALE], id) ? (id as MessageId) : fallback;
}
