import type { Ref } from "react";
import { useLabel } from "../i18n/locale";
import { Text, useText } from "../i18n/Text";
import { accept, dateMask, type Rules, type Value } from "./input";

interface Props {
  rules: Rules;
  fieldType: string;
  label: string;
  value: Value;
  onChange: (value: Value) => void;
  inputRef?: Ref<HTMLInputElement>;
}

const PRESENCE = new Set(["signature", "photo"]);

/** The value input, constrained by the field's keying rules. */
export function FieldInput({ rules, fieldType, label, value, onChange, inputRef }: Props) {
  const text = useText();
  const labelOf = useLabel();
  if (rules.kind === "choice") {
    return (
      <fieldset className="choices">
        <legend className="sr-only">{label}</legend>
        {rules.options.map((option, index) => (
          <label key={option.value} className="choice">
            <input
              type="radio"
              name="choice"
              checked={value === option.value}
              onChange={() => onChange(option.value)}
            />
            <kbd>{index + 1}</kbd> {labelOf(option)}
          </label>
        ))}
      </fieldset>
    );
  }
  if (rules.kind === "flag") {
    const presence = PRESENCE.has(fieldType);
    return (
      <fieldset className="choices">
        <legend className="sr-only">{label}</legend>
        <label className="choice">
          <input
            type="radio"
            name="flag"
            checked={value === true}
            onChange={() => onChange(true)}
          />
          <kbd>Y</kbd> <Text id={presence ? "review.flag.present" : "review.flag.ticked"} />
        </label>
        <label className="choice">
          <input
            type="radio"
            name="flag"
            checked={value === false}
            onChange={() => onChange(false)}
          />
          <kbd>N</kbd> <Text id={presence ? "review.flag.absent" : "review.flag.notTicked"} />
        </label>
      </fieldset>
    );
  }
  const date = rules.kind === "date";
  return (
    <input
      ref={inputRef}
      className="field-input"
      aria-label={label}
      autoComplete="off"
      spellCheck={false}
      inputMode={date || rules.pattern === "^[0-9]*$" ? "numeric" : "text"}
      placeholder={date ? text("review.date.hint") : undefined}
      value={typeof value === "string" ? value : ""}
      onChange={(event) => {
        const next = date ? dateMask(event.target.value) : accept(rules, event.target.value);
        if (next !== null) {
          onChange(next === "" ? null : next);
        }
      }}
    />
  );
}
