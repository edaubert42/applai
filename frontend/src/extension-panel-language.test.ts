// What the extension's window and side panel share, in the language applAI's settings chose: the
// offer's work mode, Review's problems, the send not confirmed and « ‹ Tout », on Northwind.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { openWindow, settle, setup, STATUS } from "./tests/extension-panel-fakes";

afterEach(() => vi.unstubAllGlobals());

const drawn = async () => { for (let n = 0; n < 12; n++) await settle(); };
const URL_ = "https://jobs.example.org/northwind";
const CARD = { title: "Chargée de logistique", company: "Northwind" };
// Each code of Review (applai.form.review.problems), then a problem in words.
const PROBLEMS: [string, string, string][] = [
  ["required_empty", "Champ obligatoire vide.", "Required field left empty."],
  ["letter_missing", "Lettre de motivation manquante.", "Cover letter missing."],
  ["cv_missing", "CV manquant.", "CV missing."],
  ["cv_title_not_tailored", "La ligne de titre du CV joint n'est pas adaptée à l'offre.", "The attached CV's title line is not tailored to the offer."],
  ["gender_marker", "Le texte porte la marque de genre de l'offre (H/F, (e)…).", "The text carries the offer's gender marker (H/F, (e)…)."],
  ["cv_not_this_application", "Le CV sélectionné n'est pas celui de cette candidature.", "The selected CV is not this application's."],
  ["unfilled", "Champ non rempli.", "Field left unfilled."],
  ["site_entry_error", "Une entrée ouverte par le site est en erreur.", "An entry the site opened is in error."],
  ["unread_field:2", "page 2 : champ non lu, à remplir dans l'onglet", "page 2: field not read, to fill in the tab"],
  ["Le salaire contredit l'annonce.", "Le salaire contredit l'annonce.", "Le salaire contredit l'annonce."],
];
const problems = PROBLEMS.map(([message]) => ({ severity: "blocking", field: "Ville", message }));
const listed = (language: string) => PROBLEMS.map(([, fr, en]) => (language === "fr" ? `Ville : ${fr}` : `Ville: ${en}`));
const WORDS = {
  fr: {
    modes: ["Télétravail", "Hybride", "Sur place"], back: "‹ Tout",
    unconfirmed: "Envoi non confirméapplAI n'a pas vu la confirmation de l'envoi.Tes corrections n'ont pas été lues.Je l'ai envoyée",
  },
  en: {
    modes: ["Remote", "Hybrid", "On-site"], back: "‹ All",
    unconfirmed: "Send not confirmedapplAI did not see the confirmation of the send.Your corrections were not read.I sent it",
  },
};
const MODES = ["remote", "hybrid", "onsite"];
const UNSEEN = { ...STATUS, problems: [], send_unconfirmed: true, send_read_error: "timeout" };
const texts = (root: ParentNode, selector: string) => [...root.querySelectorAll(selector)].map((e) => e.textContent);

async function chosen(language: string, more: Parameters<typeof setup>[0]) {
  const tab = setup(more);
  await tab.chrome.storage.local.set({ language });
  return tab;
}

test.each(["fr", "en"] as const)("the window in %s: each work mode, each code of Review, a problem in words, the send not confirmed", async (language) => {
  for (const [n, work_mode] of MODES.entries()) {
    const preview = { ...CARD, location: "Lyon", work_mode, contract: "CDI", cv_languages: ["fr"], offer_language: "fr", application_id: null, refusal: null };
    await chosen(language, { lock: null, route: () => ({ status: 200, body: preview }) });
    expect((await openWindow()).querySelector(".tags")?.textContent).toBe(`Lyon · ${WORDS[language].modes[n]} · CDI`);
  }

  const tab = await chosen(language, { lock: null, status: { ...UNSEEN, review: "done", problems } });
  tab.session["copilot-tab:7"] = { url: URL_, card: CARD };
  const view = await openWindow();
  expect(texts(view, ".review li")).toEqual(listed(language));
  expect(view.querySelector(".unconfirmed")?.textContent).toBe(WORDS[language].unconfirmed);
});

test.each(["fr", "en"] as const)("the panel in %s: each work mode, the send not confirmed, the way back", async (language) => {
  for (const [n, work_mode] of MODES.entries()) {
    const tab = await chosen(language, { status: { ...UNSEEN, work_mode } });
    await openPanel(tab.view).then(drawn);
    expect(tab.view.querySelector(".tags")?.textContent).toBe(`Lyon · ${WORDS[language].modes[n]} · CDI`);
    expect(tab.view.querySelector(".unconfirmed")?.textContent).toBe(WORDS[language].unconfirmed);
    tab.view.querySelector<HTMLButtonElement>(".entry button")?.click(); // « Mes infos »
    expect(tab.view.querySelector(".head button")?.textContent).toBe(WORDS[language].back);
  }
});

test.each(["fr", "en"] as const)("the panel of an agent's tab in %s: each code of Review and a problem in words", async (language) => {
  const review = { ...CARD, url: URL_, state: "reviewed", problems: [], review_error: null, fill_error: null, fill_again: false };
  const tab = await chosen(language, {
    lock: { applicationId: 42, reads: false }, status: { ...STATUS, language: null, problems },
    route: (path) => {
      if (path === "/api/applications/42/review") return { status: 200, body: review };
      return path === "/api/browser/locks/42" ? { status: 200, body: { status: "set", tab_id: 7 } } : undefined;
    },
  });
  await openPanel(tab.view).then(drawn);
  expect(texts(tab.view, ".review li")).toEqual(listed(language));
});

test("Chrome's storage fails when the language is read: the window and the panel still draw, in French", async () => {
  const unreadable = async () => {
    const tab = await chosen("en", { status: UNSEEN }), get = tab.chrome.storage.local.get;
    tab.chrome.storage.local.get = async (key: string) => (key === "language" ? Promise.reject(new Error("storage")) : get(key));
    tab.session["copilot-tab:7"] = { url: URL_, card: CARD };
    return tab;
  };
  await unreadable();
  expect((await openWindow()).textContent).toContain("Envoi non confirmé");

  await chosen("fr", { lock: null, status: null }).then((tab) => openPanel(tab.view)); // the module last read French
  const tab = await unreadable();
  await openPanel(tab.view).then(drawn);
  expect(tab.view.textContent).toContain("Envoi non confirmé");
});
