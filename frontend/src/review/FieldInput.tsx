import type { Ref } from "react";
import { Field, FieldLabel, FieldTitle } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Kbd } from "@/components/ui/kbd";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Textarea } from "@/components/ui/textarea";
import { useLabel } from "../i18n/locale";
import { useText } from "../i18n/Text";
import { accept, dateMask, type Rules, type Value } from "./input";

interface Props {
  rules: Rules;
  fieldType: string;
  label: string;
  value: Value;
  onChange: (value: Value) => void;
  inputRef?: Ref<HTMLInputElement & HTMLTextAreaElement>;
}

const PRESENCE = new Set(["signature", "photo"]);
/** Longer values (addresses) wrap instead of running out of the box. */
const ONE_LINE = 40;
const LARGE = "text-lg tracking-wide tabular-nums md:text-lg";

/** The value input, constrained by the field's keying rules. */
export function FieldInput({ rules, fieldType, label, value, onChange, inputRef }: Props) {
  const text = useText();
  const labelOf = useLabel();
  if (rules.kind === "choice") {
    return (
      <Options
        label={label}
        value={typeof value === "string" ? value : null}
        options={rules.options.map((option, index) => ({
          value: option.value,
          label: labelOf(option),
          key: String(index + 1),
        }))}
        onChange={onChange}
      />
    );
  }
  if (rules.kind === "flag") {
    const presence = PRESENCE.has(fieldType);
    return (
      <Options
        label={label}
        value={typeof value === "boolean" ? (value ? "yes" : "no") : null}
        options={[
          {
            value: "yes",
            label: text(presence ? "review.flag.present" : "review.flag.ticked"),
            key: "Y",
          },
          {
            value: "no",
            label: text(presence ? "review.flag.absent" : "review.flag.notTicked"),
            key: "N",
          },
        ]}
        onChange={(next) => onChange(next === "yes")}
      />
    );
  }
  const date = rules.kind === "date";
  const shared = {
    ref: inputRef,
    "aria-label": label,
    autoComplete: "off",
    spellCheck: false,
    value: typeof value === "string" ? value : "",
    onChange: (event: { target: { value: string } }) => {
      const typed = event.target.value.replace(/\s*[\r\n]+\s*/g, " "); // pasted lines
      const next = date ? dateMask(typed) : accept(rules, typed);
      if (next !== null) {
        onChange(next === "" ? null : next);
      }
    },
  };
  if (!date && (rules.max_length ?? 0) > ONE_LINE) {
    return <Textarea {...shared} rows={2} className={LARGE} />;
  }
  return (
    <Input
      {...shared}
      className={`h-11 ${LARGE}`}
      inputMode={date || rules.pattern === "^[0-9]*$" ? "numeric" : "text"}
      placeholder={date ? text("review.date.hint") : undefined}
    />
  );
}

/** One of a few, each a card with its key. */
function Options({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string | null;
  options: { value: string; label: string; key: string }[];
  onChange: (value: string) => void;
}) {
  return (
    <RadioGroup
      aria-label={label}
      value={value}
      onValueChange={(next) => onChange(next as string)}
      className="sm:grid-cols-2"
    >
      {options.map((option) => (
        <FieldLabel key={option.value}>
          <Field orientation="horizontal">
            <RadioGroupItem value={option.value} aria-label={option.label} />
            <FieldTitle className="flex-1">{option.label}</FieldTitle>
            <Kbd>{option.key}</Kbd>
          </Field>
        </FieldLabel>
      ))}
    </RadioGroup>
  );
}
