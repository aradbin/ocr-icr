import type { ReactNode } from "react";
import { FormattedMessage, useIntl } from "react-intl";
import type { MessageId } from "./messages";

type Values = Record<string, string | number | Date | ReactNode>;

/** A message from the catalogue. Only typed IDs; never a literal string in the UI. */
export function Text({ id, values }: { id: MessageId; values?: Values }) {
  return <FormattedMessage id={id} values={values} />;
}

/** For attributes (labels, titles) that need a plain string. */
export function useText(): (
  id: MessageId,
  values?: Record<string, string | number | Date>,
) => string {
  const intl = useIntl();
  return (id, values) => intl.formatMessage({ id }, values);
}
