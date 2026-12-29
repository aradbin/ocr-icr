import type { Schemas } from "../api/client";
import { Text } from "../i18n/Text";
import { Code } from "./codes";

/** A field's value as the server gave it (masked by class), or the one just revealed. */
export function FieldValue({
  field,
  revealed,
}: {
  field: Schemas["DocumentFieldOut"];
  revealed?: string | boolean | null;
}) {
  if (field.mark !== null) {
    return <Code prefix="mark" code={field.mark} />;
  }
  const value = revealed !== undefined ? revealed : field.value;
  if (value === null) {
    return (
      <span className="text-muted-foreground">
        <Text id="document.notFinal" />
      </span>
    );
  }
  if (typeof value === "boolean") {
    return <Text id={value ? "review.flag.ticked" : "review.flag.notTicked"} />;
  }
  return <span className={revealed !== undefined ? "font-medium" : undefined}>{value}</span>;
}
