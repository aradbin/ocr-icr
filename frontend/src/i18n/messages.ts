import en from "./en.json";

/** Every message ID, from the English catalogue: an unknown ID fails the type check. */
export type MessageId = keyof typeof en;

export type Locale = "en";

/** Catalogues per locale (ICU MessageFormat). English only in Phase 1; Bangla later. */
export const CATALOGS: Readonly<Record<Locale, Readonly<Record<MessageId, string>>>> = { en };

export const DEFAULT_LOCALE: Locale = "en";

/** A message ID built from a server code (e.g. ``review.error.charset``), or ``fallback``. */
export function messageId(id: string, fallback: MessageId): MessageId {
  return Object.hasOwn(CATALOGS[DEFAULT_LOCALE], id) ? (id as MessageId) : fallback;
}
