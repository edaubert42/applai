// What the extension's window and side panel share, in the language applAI's settings chose: the
// offer's work mode, Review's problems, the send not confirmed and « ‹ Tout », on Northwind.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, expect, test, vi } from "vitest";

import { onAsk, onKept, onLocks, openPanel } from "../../extension/panel.js";
import { DRAFT, openWindow, settle, setup, STATUS } from "./tests/extension-panel-fakes";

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

// The panel's own header, above the view setup() stubbed.
function headed(tab: ReturnType<typeof setup>) {
  const html = readFileSync(resolve(__dirname, "../../extension/panel.html"), "utf8");
  tab.view.before(new DOMParser().parseFromString(html, "text/html").querySelector("header")!);
  return tab;
}
const header = () => [document.documentElement.lang, document.querySelector("header .state")?.textContent];

test.each([
  ["fr", "copilote", "Ouvre l'onglet d'une candidature : ce panneau la suit.", "Aucune candidature d'applAI dans cet onglet.",
    "applAI a répondu 500 : réessaie dans un instant.", "applAI ne répond pas : relance-le, puis rouvre ce panneau."],
  ["en", "copilot", "Open an application's tab: this panel follows it.", "No applAI application in this tab.",
    "applAI answered 500: try again in a moment.", "applAI is not answering: restart it, then reopen this panel."],
])("the panel in %s with no application to show: its sentence, its header and its page's lang", async (language, role, own, none, answered, stopped) => {
  const own_ = await chosen(language, { lock: null });
  own_.chrome.tabs.query = async () => [{ id: 7, url: "http://127.0.0.1:8000/review" }];
  const cases = [
    [own_, own],
    [await chosen(language, { lock: null, status: null }), none],
    [await chosen(language, { lock: null, route: () => ({ status: 500, body: {} }) }), answered],
    [await chosen(language, { lock: null, route: () => "unreachable" }), stopped],
  ] as const;
  for (const [tab, said] of cases) {
    vi.stubGlobal("chrome", tab.chrome);
    vi.stubGlobal("fetch", tab.fetch);
    document.body.replaceChildren(tab.view);
    await openPanel(headed(tab).view).then(drawn);
    expect([tab.view.textContent, ...header()]).toEqual([said, language, role]);
  }
});

test("the setting changed while the panel is open: what is typed stays, and its next opening is in the new language", async () => {
  const tab = headed(await chosen("fr", {}));
  for (const listen of [onAsk, onKept, onLocks]) tab.chrome.storage.onChanged.addListener(listen(tab.view));
  await openPanel(tab.view).then(drawn);
  tab.pick("Pourquoi Northwind ?");
  tab.remark("Plus court.");
  const box = tab.view.querySelector("textarea");

  await tab.chrome.storage.local.set({ language: "en" });
  await drawn();
  expect([tab.view.querySelector("textarea") === box, box?.value, ...header()]).toEqual([true, "Plus court.", "fr", "copilote"]);
  tab.pick("‹ Tout"); // drawn again by the same opening: still French
  await drawn();
  expect(tab.view.textContent).toContain("Réponses");

  await openPanel(tab.view).then(drawn); // a change of tab
  expect([tab.view.querySelector("h2")?.textContent, ...header()]).toEqual(["Answers", "en", "copilot"]);
  expect(tab.view.textContent).not.toContain("Réponses");
});

// n fields filled, then a required one left empty.
const FIELDS = (n: number) => `<form>${["a", "b"].slice(0, n).map((id) => `<label for="${id}">${id}</label><input id="${id}" value="Lyon">`).join("")}
  <label for="town">Ville</label><input id="town" required></form>`;

test.each([
  [0, "0 champ rempli · 1 pour toi", "0 fields filled · 1 for you"],
  [1, "1 champ rempli · 1 pour toi", "1 field filled · 1 for you"],
  [2, "2 champs remplis · 1 pour toi", "2 fields filled · 1 for you"],
])("the count of %i fields read, in both languages", async (n, french, english) => {
  for (const [language, count, forYou, why] of [["fr", french, "Pour toi", "Obligatoire · vide dans la page"], ["en", english, "For you", "Required · empty on the page"]] as const) {
    const tab = await chosen(language, { html: FIELDS(n) });
    await openPanel(tab.view).then(drawn);
    expect(tab.view.querySelector(".count")?.textContent).toBe(count);
    expect([tab.view.querySelector("h2")?.textContent, tab.view.querySelector(".todo .note")?.textContent]).toEqual([forYou, why]);
  }
});

test.each([
  ["fr", ["Dans la page", "Modifiée dans la page", "Pas dans la page"], ["Réponses", "Lettre"], "Mes infosE-mail, téléphone, liens, salaire… à copier",
    "Clic droit sur une case de la page : « rédiger la réponse »", "Aucune réponse rédigée pour l'instant."],
  ["en", ["In the page", "Edited in the page", "Not in the page"], ["Answers", "Letter"], "My detailsE-mail, phone, links, salary… to copy",
    "Right-click a box on the page: “draft the answer”", "No answer drafted yet."],
])("the overview in %s: each answer's state, its headings, « Mes infos », no answer drafted", async (language, states, titles, infos, hint, none) => {
  const tab = await chosen(language, {});
  [tab.field("team").value, tab.field("letter").value] = ["Autre texte.", ""];
  await openPanel(tab.view).then(drawn);
  expect(texts(tab.view, ".answers .note")).toEqual(states);
  expect([...tab.view.querySelectorAll(".answers li")].map((li) => li.className)).toEqual(["dot in", "dot edited", "dot out"]);
  expect(texts(tab.view, "h2")).toEqual(expect.arrayContaining(titles));
  expect(tab.view.querySelector(".entry button")?.textContent).toBe(infos);
  expect(tab.view.textContent).toContain(hint);

  const empty = await chosen(language, { draft: { ...DRAFT, answers: [] } });
  await openPanel(empty.view).then(drawn);
  expect(empty.view.textContent).toContain(none);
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
