// The extension's window (extension/popup.js, popup.html) before an application starts, in the
// language applAI's settings chose, on Northwind.
import { afterEach, expect, test, vi } from "vitest";

import { openWindow, type Reply, settle, setup } from "./tests/extension-panel-fakes";

afterEach(() => {
  vi.unstubAllGlobals();
  document.documentElement.lang = "";
});

const LANGUAGES = ["fr", "en"] as const;
type Language = (typeof LANGUAGES)[number];

const W = {
  fr: {
    open: "Ouvrir le panneau", connected: "Connecté", stopped: "applAI ne tourne pas",
    openOffer: "Ouvre une offre dans cet onglet pour la remplir avec applAI.", answered: "applAI a répondu 500 : réessaie dans un instant.",
    scan: "Scanner l'offre", noOffer: "Pas d'offre détectée", noOfferHere: "Pas d'offre sur cette page", nothing: "Aucune candidature créée.",
    scanFailed: "La lecture de l'offre a échoué : ", start: "Remplir avec applAI", language: "Langue", noCv: { fr: "Pas de CV en français", en: "Pas de CV en anglais" },
    detected: "Détectée dans l'offre", photo: "Photo sur le CV", photos: ["Auto", "Avec", "Sans"], note: "Tu vérifies et tu envoies toi-même.",
    hybrid: "Hybride", see: "Voir les candidatures", sent: "Déjà envoyée", applied: "Tu as déjà postulé à cette offre : « Data engineer », Northwind.",
    impossible: "Remplissage impossible", refuses: "applAI refuse cette offre.", full: "Plus de place chez Northwind",
    quota: ["0 candidature sur 0 en 90 jours.", "1 candidature sur 1 en 90 jours. Prochaine place le 3 mars.", "2 candidatures sur 2 en 90 jours. Prochaine place le 3 mars."],
  },
  en: {
    open: "Open the panel", connected: "Connected", stopped: "applAI is not running",
    openOffer: "Open an offer in this tab to fill it with applAI.", answered: "applAI answered 500: try again in a moment.",
    scan: "Scan the offer", noOffer: "No offer detected", noOfferHere: "No offer on this page", nothing: "No application created.",
    scanFailed: "Reading the offer failed: ", start: "Fill with applAI", language: "Language", noCv: { fr: "No CV in French", en: "No CV in English" },
    detected: "Detected in the offer", photo: "Photo on the CV", photos: ["Auto", "With", "Without"], note: "You check and send it yourself.",
    hybrid: "Hybrid", see: "See the applications", sent: "Already sent", applied: "You already applied to this offer: “Data engineer”, Northwind.",
    impossible: "Cannot fill", refuses: "applAI refuses this offer.", full: "No room left at Northwind",
    quota: ["0 applications out of 0 over 90 days.", "1 application out of 1 over 90 days. Next place on March 3.", "2 applications out of 2 over 90 days. Next place on March 3."],
  },
};

const PREVIEW = {
  title: "Chargée de logistique", company: "Northwind", location: "Lyon", work_mode: "hybrid", contract: "CDI",
  cv_languages: ["fr", "en"], offer_language: "fr", application_id: null as number | null, refusal: null as unknown,
};
const card = (language: Language) => ["NO", PREVIEW.title, PREVIEW.company, `Lyon · ${W[language].hybrid} · CDI`];
const drawn = async () => { for (let n = 0; n < 12; n++) await settle(); };
// Every word the window shows, the candidate's and the offer's own included.
const words = () => [...document.body.querySelectorAll("*")].flatMap((element) =>
  [...element.childNodes].filter((node) => node.nodeType === 3).map((node) => node.textContent?.trim()).filter(Boolean));
const press = async (label: string) => {
  [...document.querySelectorAll("button")].find((b) => b.textContent === label)?.click();
  await drawn();
};
// What the window shows around its view, which is all it says itself on Northwind's tab.
const framed = (language: Language, ...view: string[]) => ["applAI", W[language].connected, ...view, W[language].open];

async function open(language: Language, route: (path: string) => Reply | undefined, url?: string) {
  const tab = setup({ lock: null, route });
  if (url) tab.chrome.tabs.query = async () => [{ id: 7, url }];
  await tab.chrome.storage.local.set({ language });
  await openWindow();
  expect(document.documentElement.lang).toBe(language);
  return tab;
}
const preview = (more: Partial<typeof PREVIEW> = {}) => (path: string): Reply | undefined =>
  (path === "/api/browser/copilot/preview" ? { status: 200, body: { ...PREVIEW, ...more } } : undefined);

test.each(LANGUAGES)("in %s, applAI stopped, a tab with no web page, and applAI failing", async (language) => {
  const w = W[language];
  await open(language, () => "unreachable");
  expect(words()).toEqual(["applAI", w.stopped, w.open]);

  await open(language, () => undefined, "chrome://newtab/");
  expect(words()).toEqual(["applAI", w.openOffer, w.open]);

  await open(language, () => ({ status: 500, body: {} }));
  expect(words()).toEqual(framed(language, w.answered));
});

test.each(LANGUAGES)("in %s, no offer in the page, and a scan that failed or found none", async (language) => {
  const w = W[language], detail = "Ouvre la page d'une offre.";
  const scans: Reply[] = [{ status: 502, body: { detail: "Le lecteur a échoué." } }, { status: 404, body: {} }];
  await open(language, (path) => (path === "/api/browser/copilot/read-offer" ? scans.shift() : preview({ refusal: { status: 404, detail } })(path)));
  const none = [w.noOffer, detail, w.scan];
  expect(words()).toEqual(framed(language, ...none));

  await press(w.scan);
  expect(words()).toEqual(framed(language, ...none, `${w.scanFailed}Le lecteur a échoué.`));

  await press(w.scan);
  expect(words()).toEqual(framed(language, w.noOfferHere, w.nothing));
});

test.each(LANGUAGES.flatMap((language) => LANGUAGES.map((cv) => [language, cv] as const)))("in %s, the form with only the CV in %s", async (language, cv) => {
  const w = W[language], missing = cv === "fr" ? "en" : "fr";
  await open(language, preview({ cv_languages: [cv], offer_language: cv }));
  expect(words()).toEqual(framed(language, ...card(language), w.language, "Français", "English", w.noCv[missing],
    w.detected, w.photo, ...w.photos, w.start, w.note));
});

test.each(LANGUAGES)("in %s, the same offer already sent", async (language) => {
  const w = W[language];
  await open(language, preview({ refusal: { status: 409, detail: { duplicate: { title: "Data engineer", company: "Northwind" } } } }));
  expect(words()).toEqual(framed(language, ...card(language), w.sent, w.applied, w.see, w.nothing));
});

test.each(LANGUAGES.flatMap((language) => [0, 1, 2].map((n) => [language, n] as const)))("in %s, a company's quota full with %i applications, its date in that language", async (language, n) => {
  const w = W[language];
  await open(language, preview({ refusal: { status: 409, detail: { company: "Northwind", used: n, max: n, days: 90, next_free: n ? "2027-03-03" : null } } }));
  expect(words()).toEqual(framed(language, ...card(language), w.full, w.quota[n] as string, w.see, w.nothing));
});

test.each(LANGUAGES)("in %s, a refusal in words, shown as answered, and a start refused without any", async (language) => {
  const w = W[language], detail = "Candidature abandonnée le 3 mars.";
  await open(language, preview({ refusal: { status: 409, detail } }));
  expect(words()).toEqual(framed(language, ...card(language), w.impossible, detail, w.nothing));

  await open(language, (path) => (path === "/api/browser/copilot" ? { status: 500, body: {} } : preview()(path)));
  await press(w.start);
  expect(words()).toEqual(framed(language, ...card(language), w.impossible, w.refuses, w.nothing));
});
