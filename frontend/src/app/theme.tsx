import { MoonIcon, SunIcon } from "lucide-react";
import { createContext, type ReactNode, useContext, useLayoutEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Text } from "../i18n/Text";

export type Theme = "light" | "dark";

/** Kept in browser storage like the language: a preference, never content (V14.3.3). */
export const THEME_KEY = "ocricr.theme";

function remembered(): Theme {
  try {
    const stored = window.localStorage.getItem(THEME_KEY);
    if (stored === "light" || stored === "dark") {
      return stored;
    }
  } catch {
    // storage is blocked on this workstation: follow the system
  }
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

const ThemeContext = createContext<{ theme: Theme; toggle: () => void }>({
  theme: "light",
  toggle: () => {},
});

/** Light or dark: the system's setting until the person chooses, then their choice. */
export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setTheme] = useState(remembered);
  useLayoutEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
  }, [theme]);
  function toggle(): void {
    const next = theme === "dark" ? "light" : "dark";
    try {
      window.localStorage.setItem(THEME_KEY, next);
    } catch {
      // storage is blocked: the choice lasts until the page is reloaded
    }
    setTheme(next);
  }
  return <ThemeContext value={{ theme, toggle }}>{children}</ThemeContext>;
}

export function ThemeSwitch() {
  const { theme, toggle } = useContext(ThemeContext);
  return (
    <Button variant="ghost" size="icon" onClick={toggle}>
      <SunIcon className="scale-0 -rotate-90 transition-all dark:scale-100 dark:rotate-0" />
      <MoonIcon className="absolute scale-100 rotate-0 transition-all dark:scale-0 dark:rotate-90" />
      <span className="sr-only">
        <Text id={theme === "dark" ? "theme.light" : "theme.dark"} />
      </span>
    </Button>
  );
}
