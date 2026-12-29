import {
  FileOutputIcon,
  FilesIcon,
  HistoryIcon,
  LayoutDashboardIcon,
  ListChecksIcon,
  type LucideIcon,
  ScaleIcon,
  SettingsIcon,
  UploadIcon,
} from "lucide-react";
import type { Permission, Session } from "../auth/session";
import type { MessageId } from "../i18n/messages";

export interface NavItem {
  to: string;
  label: MessageId;
  /** One line on the home page: what the person does there. */
  about: MessageId;
  icon: LucideIcon;
  /** Shown when the session has any of these; the server checks every request regardless. */
  anyOf: readonly Permission[];
}

export const NAV: readonly NavItem[] = [
  {
    to: "/review",
    label: "nav.review",
    about: "home.review",
    icon: ListChecksIcon,
    anyOf: ["task.work"],
  },
  {
    to: "/adjudication",
    label: "nav.adjudication",
    about: "home.adjudication",
    icon: ScaleIcon,
    anyOf: ["task.adjudicate"],
  },
  {
    to: "/upload",
    label: "nav.upload",
    about: "home.upload",
    icon: UploadIcon,
    anyOf: ["batch.upload"],
  },
  {
    to: "/forms",
    label: "nav.forms",
    about: "home.forms",
    icon: FilesIcon,
    anyOf: ["batch.upload", "queue.manage"],
  },
  {
    to: "/supervision",
    label: "nav.supervision",
    about: "home.supervision",
    icon: LayoutDashboardIcon,
    anyOf: ["queue.manage", "exception.handle", "document.view"],
  },
  {
    to: "/exports",
    label: "nav.exports",
    about: "home.exports",
    icon: FileOutputIcon,
    anyOf: ["export.request"],
  },
  {
    to: "/configuration",
    label: "nav.configuration",
    about: "notYet.title",
    icon: SettingsIcon,
    anyOf: ["config.read", "system.admin"],
  },
  {
    to: "/audit",
    label: "nav.audit",
    about: "notYet.title",
    icon: HistoryIcon,
    anyOf: ["audit.read"],
  },
];

export function navFor(session: Session): NavItem[] {
  return NAV.filter((item) => item.anyOf.some((p) => session.permissions.includes(p)));
}

/** Where the person is, for the top bar: the menu item, then the page inside it. */
export interface Crumbs {
  crumbs: readonly { label: MessageId; to?: string }[];
  /** A work screen: the menu starts folded to icons, and the page fills the window. */
  work?: boolean;
}
