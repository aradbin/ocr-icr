import { createContext, type ReactNode, useContext, useEffect, useState } from "react";
import { IntlProvider } from "react-intl";
import { CATALOGS, DEFAULT_LOCALE, type Locale } from "./messages";
import { Text } from "./Text";

/** The only thing the app keeps in browser storage: a language code, never content (V14.3.3). */
export const LOCALE_KEY = "ocricr.locale";

const OTHER: Readonly<Record<Locale, Locale>> = { en: "bn", bn: "en" };

function remembered(): Locale {
  try {
    const stored = window.localStorage.getItem(LOCALE_KEY);
    return stored === "en" || stored === "bn" ? stored : DEFAULT_LOCALE;
  } catch {
    return DEFAULT_LOCALE; // storage is blocked on this workstation
  }
}

function remember(locale: Locale): void {
  try {
    window.localStorage.setItem(LOCALE_KEY, locale);
  } catch {
    // storage is blocked: the choice lasts until the page is reloaded
  }
}

const LocaleContext = createContext<{ locale: Locale; choose: (locale: Locale) => void }>({
  locale: DEFAULT_LOCALE,
  choose: () => {},
});

/** The interface language: remembered per browser, so it survives signing in and out. */
export function LocaleProvider({ children }: { children: ReactNode }) {
  const [locale, setLocale] = useState(remembered);
  useEffect(() => {
    document.documentElement.lang = locale;
    document.title = CATALOGS[locale]["app.name"];
  }, [locale]);
  function choose(next: Locale): void {
    remember(next);
    setLocale(next);
  }
  return (
    <LocaleContext value={{ locale, choose }}>
      <IntlProvider locale={locale} messages={CATALOGS[locale]}>
        {children}
      </IntlProvider>
    </LocaleContext>
  );
}

/** A Form Definition's label in the interface language: English where the form has no Bangla. */
export function useLabel(): (of: { label: string; label_bn: string | null }) => string {
  const { locale } = useContext(LocaleContext);
  return (of) => (locale === "bn" ? of.label_bn : null) ?? of.label;
}

/** Switches to the other language, named in that language. */
export function LanguageSwitch({ className = "button quiet" }: { className?: string }) {
  const { locale, choose } = useContext(LocaleContext);
  const other = OTHER[locale];
  return (
    <button type="button" className={className} lang={other} onClick={() => choose(other)}>
      <Text id="language.switch" />
    </button>
  );
}
