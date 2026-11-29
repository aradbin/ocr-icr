import type { Permission, Session } from "../auth/session";
import type { MessageId } from "../i18n/messages";

export interface NavItem {
  to: string;
  label: MessageId;
  /** Shown when the session has any of these; the server checks every request regardless. */
  anyOf: readonly Permission[];
}

export const NAV: readonly NavItem[] = [
  { to: "/review", label: "nav.review", anyOf: ["task.work"] },
  { to: "/adjudication", label: "nav.adjudication", anyOf: ["task.adjudicate"] },
  { to: "/upload", label: "nav.upload", anyOf: ["batch.upload"] },
  {
    to: "/supervision",
    label: "nav.supervision",
    anyOf: ["queue.manage", "exception.handle", "document.view"],
  },
  { to: "/exports", label: "nav.exports", anyOf: ["export.request"] },
  { to: "/configuration", label: "nav.configuration", anyOf: ["config.read", "system.admin"] },
  { to: "/audit", label: "nav.audit", anyOf: ["audit.read"] },
];

export function navFor(session: Session): NavItem[] {
  return NAV.filter((item) => item.anyOf.some((p) => session.permissions.includes(p)));
}
