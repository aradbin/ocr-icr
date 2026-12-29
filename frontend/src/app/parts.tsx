import { CircleAlertIcon, InfoIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Text } from "../i18n/Text";

/** A page's heading, one line on what it is for, and its actions. */
export function PageTitle({
  title,
  children,
  actions,
}: {
  title: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div className="flex min-w-0 flex-col gap-0.5">
        <h1 className="font-heading text-xl font-semibold tracking-tight">{title}</h1>
        {children ? <div className="text-sm text-muted-foreground">{children}</div> : null}
      </div>
      {actions}
    </div>
  );
}

/** The padded column that every page except the work screens uses. */
export function PageBody({ children }: { children: ReactNode }) {
  return (
    <div className="mx-auto flex w-full max-w-7xl flex-col gap-4 p-4 md:px-6 md:py-5">
      {children}
    </div>
  );
}

/** Something the person must know: a problem (announced at once), a warning, or a status. */
export function Notice({
  kind = "problem",
  children,
}: {
  kind?: "problem" | "warning" | "status" | "note";
  children: ReactNode;
}) {
  const role = kind === "status" || kind === "note" ? kind : "alert";
  const Icon = role === "alert" ? CircleAlertIcon : InfoIcon;
  return (
    <Alert
      role={role}
      variant={kind === "problem" ? "destructive" : "default"}
      className={
        kind === "warning"
          ? "border-amber-300 bg-amber-50 text-amber-900 *:data-[slot=alert-description]:text-amber-900 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-200 dark:*:data-[slot=alert-description]:text-amber-200"
          : undefined
      }
    >
      <Icon />
      <AlertDescription>{children}</AlertDescription>
    </Alert>
  );
}

export interface Choice {
  value: string;
  label: string;
}

/** One choice from a list. A ``value`` that is not among them means nothing is chosen yet. */
export function Choose({
  id,
  value,
  choices,
  placeholder,
  disabled,
  onChange,
  className = "w-full",
}: {
  id: string;
  value: string;
  choices: readonly Choice[];
  placeholder?: string;
  disabled?: boolean;
  onChange: (value: string) => void;
  className?: string;
}) {
  return (
    <Select
      items={choices}
      value={choices.some((choice) => choice.value === value) ? value : null}
      disabled={disabled}
      onValueChange={(next) => onChange(next ?? "")}
    >
      <SelectTrigger id={id} className={className}>
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        {choices.map((choice) => (
          <SelectItem key={choice.value} value={choice.value}>
            {choice.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

export function When({ at }: { at: string | null | undefined }) {
  if (!at) {
    return <>—</>;
  }
  return <Text id="supervision.when" values={{ at: new Date(at) }} />;
}
