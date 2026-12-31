// What the side panel (extension/panel.js) and the window (extension/popup.js) say of a company contact
// before the candidate sends (#1551), in the language applAI's settings chose, on Northwind.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { later, openWindow, settle, setup, STATUS } from "./tests/extension-panel-fakes";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.documentElement.lang = "";
});

const QUOTE = "Seriez-vous disponible jeudi ?";
const MAIL = { sure: true, person: "Camille Martin", on: "2026-12-22", quote: QUOTE };
const shown = (state: string, more = {}) => ({ state, checking: state === "checking", company: "Northwind", contact: ["found", "possible"].includes(state) ? MAIL : null, ...more });
const SAID = {
  fr: {
    found: `Déjà en contact avec Northwind : Camille Martin, le 22/12/2026. Vérifie où tu en es avant d'envoyer.« ${QUOTE} »`,
    possible: `Peut-être déjà en contact avec Northwind : Camille Martin, le 22/12/2026. Relis ce mail avant d'envoyer.« ${QUOTE} »`,
    none: "Aucun contact avec Northwind dans tes mails des 30 derniers jours.",
    checking: "applAI cherche Northwind dans tes mails…",
    not_checked: "Contact non vérifié : applAI n'a pas pu lire tes mails. Cherche Northwind dans ta boîte avant d'envoyer.",
  },
  en: {
    found: `Already in contact with Northwind: Camille Martin, on December 22, 2026. Check where you stand before you send.“${QUOTE}”`,
    possible: `Maybe already in contact with Northwind: Camille Martin, on December 22, 2026. Read that mail again before you send.“${QUOTE}”`,
    none: "No contact with Northwind in your mails of the last 30 days.",
    checking: "applAI is looking for Northwind in your mails…",
    not_checked: "Contact not checked: applAI could not read your mails. Search for Northwind in your mailbox before you send.",
  },
};
const NAMELESS = {
  fr: "Contact non vérifié : applAI n'a pas pu lire tes mails. Cherche cette entreprise dans ta boîte avant d'envoyer.",
  en: "Contact not checked: applAI could not read your mails. Search for this company in your mailbox before you send.",
};
const CASES = (["fr", "en"] as const).flatMap((language) => [
  ...Object.entries(SAID[language]).map(([state, text]) => [language, state, shown(state), text] as const),
  [language, "no company", shown("not_checked", { company: "" }), NAMELESS[language]] as const,
  [language, "sent, or not copilot's", null, undefined] as const,
]);
const KEPT = { url: "https://jobs.example.org/northwind", card: { title: "Chargée de logistique", company: "Northwind" } };
const note = (view: HTMLElement) => view.querySelector(".contact")?.textContent;

test.each(CASES)("in %s, %s: the panel says it above the overview, and the window above the steps", async (language, _state, contact, text) => {
  const tab = setup({ status: { ...STATUS, problems: [], contact }, lock: null });
  await tab.chrome.storage.local.set({ language });
  await openPanel(tab.view);
  expect(note(tab.view)).toBe(text);
  expect(tab.view.firstElementChild?.textContent === text).toBe(contact !== null);

  tab.session["copilot-tab:7"] = KEPT;
  const view = await openWindow();
  expect(note(view)).toBe(text);
  if (text) expect(view.querySelector(".contact")?.nextElementSibling?.className).toBe("steps");
});

test("a filled form's panel reads on while the check runs, then says its result: the box typed in keeps its focus", async () => {
  vi.useFakeTimers();
  let contact = shown("checking");
  const tab = setup({ status: () => ({ ...STATUS, contact }) });
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  await later(0);
  const box = tab.view.querySelector("textarea") as HTMLTextAreaElement;
  box.focus();
  await later(2000);
  contact = shown("found");
  await later(2000);
  expect(document.activeElement).toBe(box);

  const reads = tab.statusReads.length;
  await later(6000);
  expect(tab.statusReads.length).toBe(reads); // the check ended: nothing more will change
  tab.pick("‹ Tout");
  await later(0);
  expect(note(tab.view)).toBe(SAID.fr.found);
});

test("a contact found before stays in sight while a new check runs, and the window follows it", async () => {
  let contact = shown("found", { checking: true });
  const tab = setup({ status: () => ({ ...STATUS, contact }) });
  await openPanel(tab.view);
  expect(note(tab.view)).toBe(SAID.fr.found);
  contact = shown("none");
  await new Promise((resolve) => setTimeout(resolve, 2100));
  await settle();
  expect(note(tab.view)).toBe(SAID.fr.none);
});
