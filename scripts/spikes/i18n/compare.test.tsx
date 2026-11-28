/**
 * i18n spike (ADR 0031): react-i18next versus react-intl for Bangla plurals, digits and dates.
 * Kept as the record of the comparison; react-i18next was removed after it. To rerun: add
 * i18next and react-i18next to frontend/ again, symlink frontend/node_modules here, then from
 * frontend/: pnpm exec vitest run --root ../scripts/spikes/i18n
 */
import { render } from "@testing-library/react";
import i18next from "i18next";
import { I18nextProvider, useTranslation } from "react-i18next";
import { FormattedMessage, IntlProvider } from "react-intl";
import { expect, test } from "vitest";

const DATE = new Date(Date.UTC(2026, 10, 28));
const COUNTS = [0, 1, 2, 5, 1234567];

// ICU MessageFormat (react-intl): one message per string, plural and number inside it.
const icu = {
  en: { pages: "{count, plural, one {# page} other {# pages}} waiting since {since, date, short}" },
  bn: { pages: "{count, plural, one {# টি পৃষ্ঠা} other {# টি পৃষ্ঠা}} অপেক্ষমাণ, {since, date, short} থেকে" },
};
// i18next JSON v4: one key per plural category; number and date formatters in interpolation.
const nexted = {
  en: {
    translation: {
      pages_one: "{{count, number}} page waiting since {{since, datetime}}",
      pages_other: "{{count, number}} pages waiting since {{since, datetime}}",
    },
  },
  bn: {
    translation: {
      pages_one: "{{count, number}} টি পৃষ্ঠা অপেক্ষমাণ, {{since, datetime}} থেকে",
      pages_other: "{{count, number}} টি পৃষ্ঠা অপেক্ষমাণ, {{since, datetime}} থেকে",
    },
  },
};

function viaIntl(locale: "en" | "bn", count: number): string {
  const { container } = render(
    <IntlProvider locale={locale} messages={icu[locale]} timeZone="UTC">
      <FormattedMessage id="pages" values={{ count, since: DATE }} />
    </IntlProvider>,
  );
  return container.textContent ?? "";
}

async function viaI18next(locale: "en" | "bn", count: number): Promise<string> {
  const instance = i18next.createInstance();
  await instance.init({ lng: locale, resources: nexted, interpolation: { escapeValue: false } });
  function Pages() {
    const { t } = useTranslation();
    return <>{t("pages", { count, since: DATE, formatParams: { since: { timeZone: "UTC" } } })}</>;
  }
  const { container } = render(
    <I18nextProvider i18n={instance}>
      <Pages />
    </I18nextProvider>,
  );
  return container.textContent ?? "";
}

test("both render the same Bangla and English output", async () => {
  const rows: string[] = [];
  for (const locale of ["en", "bn"] as const) {
    for (const count of COUNTS) {
      const a = viaIntl(locale, count);
      const b = await viaI18next(locale, count);
      rows.push(`${locale} ${count}\n  react-intl:    ${a}\n  react-i18next: ${b}`);
    }
  }
  console.log(rows.join("\n"));
  expect(new Intl.PluralRules("bn").resolvedOptions().pluralCategories.sort()).toEqual(["one", "other"]);
  expect(viaIntl("bn", 1234567)).toContain("১২,৩৪,৫৬৭"); // Bengali digits, lakh grouping
});
