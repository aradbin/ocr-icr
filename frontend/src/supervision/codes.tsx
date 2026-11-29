import { messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";

const CODES = {
  status: (code: string) => `status.${code}`,
  reason: (code: string) => `reason.${code}`,
  fieldState: (code: string) => `fieldState.${code}`,
  mark: (code: string) => `mark.${code}`,
  delivery: (code: string) => `delivery.status.${code}`,
  change: (code: string) => `change.status.${code}`,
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
