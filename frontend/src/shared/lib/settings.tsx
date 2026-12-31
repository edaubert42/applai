import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import en from "../../locales/en.json";
import fr from "../../locales/fr.json";
import { applyTheme, type ThemeName } from "./theme";

export type Language = "fr" | "en";
export type MessageKey = keyof typeof fr;

// Typed against the French file: a key missing from English fails the typecheck.
const messages: Record<Language, Record<MessageKey, string>> = { fr, en };

const timeFormatter = (lang: Language) =>
  new Intl.DateTimeFormat(lang, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const dateFormatter = (lang: Language) =>
  new Intl.DateTimeFormat(lang, { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
const dayFormatter = (lang: Language) =>
  new Intl.DateTimeFormat(lang, { day: "numeric", month: "short" });

const TIME_FORMATS: Record<Language, Intl.DateTimeFormat> = { fr: timeFormatter("fr"), en: timeFormatter("en") };
const DATE_FORMATS: Record<Language, Intl.DateTimeFormat> = { fr: dateFormatter("fr"), en: dateFormatter("en") };
const DAY_FORMATS: Record<Language, Intl.DateTimeFormat> = { fr: dayFormatter("fr"), en: dayFormatter("en") };

interface Settings {
  language: Language;
  setLanguage: (language: Language) => void;
  theme: ThemeName;
  setTheme: (theme: ThemeName) => void;
  /** A message, its {name} placeholders filled from values. */
  t: (key: MessageKey, values?: Record<string, string | number>) => string;
  /** The message of a key built at run time (a source's name), or undefined if there is none. */
  lookup: (key: string) => string | undefined;
  /** A date and time in the candidate's language, like "22 nov., 18:00". */
  formatTime: (iso: string) => string;
  /** A date (YYYY-MM-DD) in the candidate's language, like "1 mars 2027". */
  formatDate: (date: string) => string;
  /** The day of a date and time, with no year, like "22 nov.". */
  formatDay: (iso: string) => string;
  /** A relative age in the candidate's language, like "il y a 3 j". */
  formatAgo: (iso: string) => string;
}

const SettingsContext = createContext<Settings | null>(null);

/** A choice kept in localStorage, so it survives a reload; with no allowed list, any text is kept. */
export function useStored<T extends string>(key: string, allowed: readonly T[] | null, fallback: T) {
  const [value, setValue] = useState<T>(() => {
    const saved = localStorage.getItem(key);
    return (allowed ? allowed.find((option) => option === saved) : (saved as T | null)) ?? fallback;
  });
  useEffect(() => localStorage.setItem(key, value), [key, value]);
  return [value, setValue] as const;
}

/** The candidate's language and theme, French and dark by default. */
export function SettingsProvider({ children }: { children: ReactNode }) {
  const [language, storeLanguage] = useStored<Language>("applai.language", ["fr", "en"], "fr");
  const chosen = useRef(false);
  const setLanguage = useCallback((next: Language) => {
    chosen.current = true;
    storeLanguage(next);
  }, [storeLanguage]);
  const [theme, setTheme] = useStored<ThemeName>("applai.theme", ["dark", "light"], "dark");

  useEffect(() => {
    document.documentElement.lang = language;
    document.title = messages[language]["app.name"];
  }, [language]);
  useEffect(() => applyTheme(theme, document.documentElement), [theme]);
  // After useStored's effect: the extension reads the stored language when told (extension/wake.js).
  useEffect(() => {
    if (chosen.current) window.postMessage({ type: "applai-language" }, window.location.origin);
  }, [language]);

  const value = useMemo<Settings>(() => {
    const t: Settings["t"] = (key, values = {}) =>
      messages[language][key].replace(/\{(\w+)\}/g, (_, name: string) => String(values[name] ?? ""));
    const lookup: Settings["lookup"] = (key) =>
      Object.hasOwn(messages[language], key) ? messages[language][key as MessageKey] : undefined;
    const formatTime = (iso: string) => TIME_FORMATS[language].format(new Date(iso));
    const formatDate = (date: string) => DATE_FORMATS[language].format(new Date(`${date}T00:00:00Z`));
    const formatDay = (iso: string) => DAY_FORMATS[language].format(new Date(iso));
    const formatAgo = (iso: string): string => {
      const minutes = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60_000));
      if (minutes < 1) return t("time.ago.now");
      if (minutes < 60) return t("time.ago.minutes", { n: minutes });
      const hours = Math.floor(minutes / 60);
      if (hours < 24) return t("time.ago.hours", { n: hours });
      const days = Math.floor(hours / 24);
      if (days < 30) return t("time.ago.days", { n: days });
      const months = Math.floor(days / 30);
      if (days < 365) return t("time.ago.months", { n: months });
      const years = Math.floor(days / 365);
      return years === 1 ? t("time.ago.year") : t("time.ago.years", { n: years });
    };
    return { language, setLanguage, theme, setTheme, t, lookup, formatTime, formatDate, formatDay, formatAgo };
  }, [language, setLanguage, theme, setTheme]);

  return <SettingsContext.Provider value={value}>{children}</SettingsContext.Provider>;
}

export function useSettings(): Settings {
  const settings = useContext(SettingsContext);
  if (!settings) throw new Error("useSettings needs a SettingsProvider above it");
  return settings;
}
