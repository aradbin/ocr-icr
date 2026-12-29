import type { VariantProps } from "class-variance-authority";
import { Badge, type badgeVariants } from "@/components/ui/badge";
import { messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";

const CODES = {
  status: (code: string) => `status.${code}`,
  reason: (code: string) => `reason.${code}`,
  fieldState: (code: string) => `fieldState.${code}`,
  mark: (code: string) => `mark.${code}`,
  delivery: (code: string) => `delivery.status.${code}`,
  change: (code: string) => `change.status.${code}`,
  stage: (code: string) => `stage.${code}`,
} as const;

/** A constant code from the server, translated; unknown codes are shown as they are (codes are
 * constants, never values). */
export function Code({
  prefix,
  code,
}: {
  prefix: keyof typeof CODES;
  code: string | null | undefined;
}) {
  if (code === null || code === undefined) {
    return null;
  }
  return <Text id={messageId(CODES[prefix](code), "code.unknown")} values={{ code }} />;
}

type Tone = NonNullable<VariantProps<typeof badgeVariants>["variant"]>;

const TONES: Readonly<Record<string, Tone>> = {
  first_check: "blue",
  second_check: "violet",
  settle: "amber",
  stopped: "red",
  finished: "green",
  in_review: "blue",
  needs_review: "blue",
  extracted: "blue",
  reviewed: "violet",
  double_reviewed: "violet",
  pending: "amber",
  stale: "amber",
  exception: "red",
  failed: "red",
  rejected: "red",
  done: "green",
  verified: "green",
  exported: "green",
  final: "green",
  auto_accepted: "green",
  delivered: "green",
  approved: "green",
};

/** A status as a badge: blue and violet are work under way, amber waits for someone, red has
 * stopped, green is finished. The words always say it too. */
export function StatusBadge({
  prefix,
  code,
}: {
  prefix: keyof typeof CODES;
  code: string | null | undefined;
}) {
  if (code === null || code === undefined) {
    return null;
  }
  return (
    <Badge variant={TONES[code] ?? "gray"}>
      <Code prefix={prefix} code={code} />
    </Badge>
  );
}
