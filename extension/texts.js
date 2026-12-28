// The extension's texts in applAI's language, which chrome.storage.local keeps (background.js).
import en from "./locales/en.json" with { type: "json" };
import fr from "./locales/fr.json" with { type: "json" };

export const LANGUAGE = "language"; // chrome.storage.local's key
let messages = fr;

// Await it before t: a worker Chrome restarted holds no language. Unreadable: the last one read.
export async function readLanguage(browser = globalThis.chrome) {
  try {
    messages = (await browser.storage.local.get(LANGUAGE))[LANGUAGE] === "en" ? en : fr;
  } catch { /* storage unreadable */ }
}

export const lookup = (key) => (Object.hasOwn(messages, key) ? messages[key] : undefined);

// A message, its {name} placeholders filled from values; an unknown key shows as itself.
export const t = (key, values = {}) =>
  (lookup(key) ?? key).replace(/\{(\w+)\}/g, (_, name) => String(values[name] ?? ""));

// Whether n takes the .one key: French counts 0 as one, English does not.
export const isOne = (n) => new Intl.PluralRules(t("lang")).select(n) === "one";
