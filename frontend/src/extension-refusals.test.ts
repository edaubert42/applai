// applAI's refusals are codes (the routes of copilot's start, Take over, the send recorded by hand,
// a text's rewrite, variants, pick and new answer): the extension's window and side panel word each
// in the language shown, on Northwind.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { answer, DRAFT, openWindow, type Reply, settle, setup, STATUS, TEAM, VARIANTS } from "./tests/extension-panel-fakes";

afterEach(() => {
  vi.unstubAllGlobals();
});

const SAID: [code: string, fr: string, en: string][] = [
  ["refused_sent", "Cette candidature est déjà envoyée.", "This application is already sent."],
  ["refused_by_company", "L'entreprise a déjà refusé cette candidature.", "The company has already refused this application."],
  ["refused_dropped", "Cette candidature est abandonnée.", "This application is dropped."],
  ["refused_validated", "Cette candidature est déjà validée : son envoi se suit dans applAI.", "This application is already validated: follow its send in applAI."],
  ["refused_elsewhere", "Cette candidature se finit dans un autre onglet : continue là-bas.", "This application is being finished in another tab: carry on there."],
  ["refused_still_working", "L'agent ne s'est pas encore arrêté : l'onglet reste bloqué. Réessaie.", "The agent has not stopped yet: the tab stays locked. Try again."],
  ["refused_tab_lost", "applAI n'a plus l'onglet de ce formulaire, fermé ou déverrouillé : « Reprendre la candidature » dans applAI le remplit à nouveau.", "applAI no longer has this form's tab, closed or unlocked: “Resume the application” in applAI fills it again."],
  ["refused_tab_gone", "applAI n'a plus l'onglet de ce formulaire : suis la candidature dans applAI.", "applAI no longer has this form's tab: follow the application in applAI."],
  ["refused_other_tab", "applAI a ce formulaire dans un autre onglet : reprends la main dans celui-là.", "applAI has this form in another tab: take over in that one."],
  ["refused_no_offer", "Ouvre la page d'une offre : applAI ne trouve ni offre ni entreprise dans celle-ci.", "Open an offer's page: applAI finds neither an offer nor a company in this one."],
  ["refused_unreadable", "applAI n'a pas pu lire l'offre dans la page.", "applAI could not read the offer in the page."],
  ["refused_tab_closed", "L'onglet de l'offre est fermé : rouvre l'offre et clique sur « Remplir avec applAI ».", "The offer's tab is closed: reopen the offer and click “Fill with applAI”."],
  ["refused_language_chosen:fr", "La candidature est déjà lancée en français : la langue ne change pas en cours de route.", "The application is already started in French: the language does not change along the way."],
  ["refused_language_chosen:en", "La candidature est déjà lancée en anglais : la langue ne change pas en cours de route.", "The application is already started in English: the language does not change along the way."],
  ["refused_no_cv:fr", "Pas de CV en français dans le profil.", "No CV in French in the profile."],
  ["refused_no_cv:en", "Pas de CV en anglais dans le profil.", "No CV in English in the profile."],
  ["refused_dropped_on:2026-11-03", "Candidature abandonnée le 03/11/2026.", "Application dropped on November 3, 2026."],
  ["refused_by_hand", "Candidature à la main : aucun agent d'applAI ne la prépare.", "Applying by hand: no applAI agent prepares this application."],
  ["refused_not_copilot", "Cette candidature n'est pas en copilote : son envoi ne s'enregistre pas ici.", "This application is not in copilot: its send is not recorded here."],
  ["refused_demo", "applAI est en démo : il ne lit et ne remplit aucune offre.", "applAI is in demo: it reads and fills no offer."],
  ["refused_watch_off", "La veille est coupée : applAI a été lancé sans elle.", "The watch is off: applAI was started without it."],
  ["refused_added_meanwhile", "L'offre a été ajoutée entre-temps : clique à nouveau.", "The offer was added meanwhile: click again."],
  ["refused_filling", "applAI remplit cette candidature : réessaie quand il a fini.", "applAI is filling this application: try again once it is done."],
  ["A sentence this extension has no words for.", "A sentence this extension has no words for.", "A sentence this extension has no words for."],
];

const LANGUAGES = [["fr", 1], ["en", 2]] as const;
const PREVIEW = { title: "Chargée de logistique", company: "Northwind", cv_languages: ["fr", "en"], offer_language: "fr", application_id: null, refusal: null as unknown };
const drawn = async () => { for (let n = 0; n < 12; n++) await settle(); };
const text = (selector: string) => document.querySelector(selector)?.textContent;

async function inWindow(language: string, route: (path: string) => Reply | undefined) {
  const tab = setup({ lock: null, route });
  await tab.chrome.storage.local.set({ language });
  await openWindow();
}
const previewed = (refusal: unknown) => (path: string): Reply | undefined =>
  (path === "/api/browser/copilot/preview" ? { status: 200, body: { ...PREVIEW, refusal } } : undefined);

const OF_A_TEXT: typeof SAID = [
  ["refused_drafting", "applAI travaille déjà sur les textes de cette candidature : réessaie quand il a fini.", "applAI is already working on this application's texts: try again once it is done."],
  ["refused_planning", "applAI prépare le remplissage : réessaie ensuite.", "applAI is planning the fill: try again after."],
  ["refused_texts_closed", "Les textes de cette candidature ne se modifient plus : elle est envoyée, abandonnée ou cette étape est passée.", "This application's texts can no longer be changed: it is sent, dropped or past that step."],
  ["refused_changed", "Le texte a changé entre-temps : relis-le, puis redemande.", "The text changed meanwhile: read it, then ask again."],
  ["refused_no_fact", "Aucun fait de ton profil ne répond à cela : écris-le dans la page.", "No fact of your profile answers this: write it in the page."],
  ["refused_unread_box", "applAI n'a pas lu cette case : écris ta réponse dans la page.", "applAI did not read this box: write your answer in the page."],
  ["refused_no_variant", "Cette variante n'est plus là : redemande les 3 variantes.", "That variant is no longer there: ask for the 3 variants again."],
  ["refused_retry", "applAI a refusé : réessaie.", "applAI refused: try again."],
  ["refused_watch_off", "La veille est coupée : applAI a été lancé sans elle.", "The watch is off: applAI was started without it."],
];
const refusedText = (): Reply[] => OF_A_TEXT.map(([code]) => ({ status: 409, body: { detail: code } }));
const notes = (view: HTMLElement) => [...view.querySelectorAll("p.note")].map((p) => p.textContent);
const BUTTONS = {
  fr: { shorter: "Plus court", variants: "3 variantes", choose: "Choisir", write: "Rédiger et remplir" },
  en: { shorter: "Shorter", variants: "3 variants", choose: "Choose", write: "Draft and fill" },
};

async function onAnswer(language: "fr" | "en", more: Parameters<typeof setup>[0]) {
  const tab = setup(more);
  await tab.chrome.storage.local.set({ language });
  await openPanel(tab.view);
  await drawn();
  tab.pick("Pourquoi Northwind ?");
  await drawn();
  const press = async (label: string) => { tab.pick(label); await drawn(); };
  return { tab, press };
}

test.each(LANGUAGES)("in %s, the panel words each code of a refused rewrite, variants and pick", async (language, at) => {
  const w = BUTTONS[language];
  const { tab, press } = await onAnswer(language, { rewrites: refusedText(), asks: [...refusedText(), { status: 200, body: VARIANTS }], picks: refusedText() });
  for (const label of [w.shorter, w.variants]) {
    for (const said of OF_A_TEXT) {
      await press(label);
      expect(notes(tab.view)).toContain(said[at]);
    }
  }
  await press(w.variants); // asked once more, they show
  for (const said of OF_A_TEXT) {
    await press(w.choose);
    expect(notes(tab.view)).toContain(said[at]);
  }
  expect([tab.posted.length, tab.woken()]).toEqual([OF_A_TEXT.length, []]);
});

test.each(LANGUAGES)("in %s, the panel words each code of a refused new answer", async (language, at) => {
  const tab = setup({ questions: refusedText() });
  Object.defineProperty(tab.page, "activeElement", { value: tab.page.getElementById("why"), configurable: true });
  await tab.chrome.storage.local.set({ language });
  await openPanel(tab.view, { tabId: 7, selection: "Why Northwind?" });
  await drawn();
  for (const said of OF_A_TEXT) {
    tab.pick(BUTTONS[language].write);
    await drawn();
    expect(notes(tab.view)).toContain(said[at]);
  }
});

const OF_THE_CV = (codes: string[]) => OF_A_TEXT.filter(([code]) => codes.includes(code));
const OF_ANY_CV_CHANGE = OF_THE_CV(["refused_drafting", "refused_texts_closed", "refused_retry"]);
const OF_A_TITLE: typeof SAID = [
  ...OF_ANY_CV_CHANGE,
  ["refused_headline_empty", "Le titre du CV est vide : écris-en un, puis clique sur « Modifier ».", "The CV's title line is empty: write one, then click “Edit”."],
  ["refused_headline_contract", "Le titre du CV contient un type de contrat (stage, CDI, alternance…) : retire-le, puis clique sur « Modifier ».", "The CV's title line holds a contract word (internship, CDI…): remove it, then click “Edit”."],
  ["refused_headline_company", "Le titre du CV contient le nom de l'entreprise : retire-le, puis clique sur « Modifier ».", "The CV's title line holds the company's name: remove it, then click “Edit”."],
  ["refused_headline_long", "Le titre du CV dépasse 45 caractères : raccourcis-le, puis clique sur « Modifier ».", "The CV's title line is over 45 characters: shorten it, then click “Edit”."],
  ["refused_headline_two_forms", "Le titre du CV contient « / », H/F, (e) ou un point médian : garde une seule forme, ou mets « & » entre deux mots, puis clique sur « Modifier ».", "The CV's title line holds “/”, H/F, (e) or a middle dot: keep one form, or put “&” between two words, then click “Edit”."],
  ["refused_headline_ia", "Le titre du CV met « IA » à côté d'un mot anglais : écris « AI » à la place, puis clique sur « Modifier ».", "The CV's title line puts “IA” next to an English word: write “AI” instead, then click “Edit”."],
  ["refused_headline_two_lines", "Avec le contrat, le titre prend deux lignes sur le CV : raccourcis-le, puis clique sur « Modifier ».", "With the contract, the title line takes two lines on the CV: shorten it, then click “Edit”."],
];
const OF_AN_INTRO: typeof SAID = [
  ...OF_ANY_CV_CHANGE,
  ["refused_intro_empty", "L'intro est vide : écris-la, puis clique sur « Modifier ».", "The intro is empty: write it, then click “Edit”."],
  ["refused_intro_long", "Avec cette intro, le CV dépasse une page : raccourcis-la, puis clique sur « Modifier ».", "With this intro the CV is over one page: shorten it, then click “Edit”."],
];

test.each(LANGUAGES)("in %s, the CV's screen words each code of a refused title line, keep and intro, and the next click goes through", async (language, at) => {
  const modify = language === "fr" ? "Modifier" : "Edit", keep = language === "fr" ? "Garder" : "Keep";
  for (const [box, codes, press, done] of [
    ["input.title", OF_A_TITLE, modify, ["Titre modifié", "Title changed"]],
    ["input.title", OF_ANY_CV_CHANGE, keep, ["Titre gardé", "Title kept"]],
    ["textarea.intro", OF_AN_INTRO, modify, ["Intro modifiée", "Intro changed"]],
  ] as const) {
    const tab = setup({ titles: codes.map(([code]) => ({ status: 409, body: { detail: code } })) });
    await tab.chrome.storage.local.set({ language });
    await openPanel(tab.view);
    await drawn();
    tab.view.querySelector<HTMLButtonElement>(".files .name button")?.click();
    await drawn();
    if (press === modify) {
      const typed = tab.view.querySelector(box) as HTMLInputElement;
      typed.value = "Chargée des flux";
      typed.dispatchEvent(new Event("input"));
    }
    for (const said of codes) {
      tab.pick(press);
      await drawn();
      expect(notes(tab.view)).toContain(said[at]);
    }
    tab.pick(press); // the next step each sentence names
    await drawn();
    expect(notes(tab.view).join()).toContain(done[at - 1]);
    expect(tab.titled).toHaveLength(codes.length + 1);
  }
});

test.each(LANGUAGES)("in %s, after a changed text the new one shows to be read, and asking again rewrites it", async (language, at) => {
  const NEW = "Northwind m'attire pour ses entrepôts.";
  let draft = DRAFT;
  const [code, ...words] = OF_A_TEXT.find(([known]) => known === "refused_changed") as (typeof SAID)[number];
  const { tab, press } = await onAnswer(language, { draft: () => draft, rewrites: [{ status: 502, body: { detail: code } }] });
  draft = { ...DRAFT, answers: [answer(0, "question", "Pourquoi Northwind ?", NEW), answer(1, "question", "Une réussite en équipe ?", TEAM)] };
  await press(BUTTONS[language].shorter);
  expect(tab.view.querySelector(".current")?.textContent).toBe(NEW);
  expect(notes(tab.view)).toContain(words[at - 1]);
  tab.field("why").value = NEW; // the page holds it too
  await press(BUTTONS[language].shorter);
  expect((tab.posted[1] as { remarks: { passage: string }[] }).remarks[0]?.passage).toBe(NEW);
});

test.each(LANGUAGES)("in %s, after a variant no longer there, asking again shows three", async (language) => {
  const { tab, press } = await onAnswer(language, { picks: [{ status: 409, body: { detail: "refused_no_variant" } }] });
  await press(BUTTONS[language].variants);
  await press(BUTTONS[language].choose);
  await press(BUTTONS[language].variants);
  expect([tab.asked.length, tab.view.querySelectorAll(".variants .text").length]).toEqual([2, 3]);
});

test.each(LANGUAGES)("in %s, the window words each code of a refused offer", async (language, at) => {
  for (const said of SAID) {
    await inWindow(language, previewed({ status: 409, detail: said[0] }));
    expect(text(".refusal p")).toBe(said[at]);
  }
});

test.each(LANGUAGES)("in %s, the window words the code of a click, of a page with no offer and of a failed scan", async (language, at) => {
  const [code, fr, en] = SAID.find(([known]) => known === "refused_demo") as (typeof SAID)[number];
  const words = [code, fr, en][at] as string;
  const press = async () => { document.querySelector<HTMLButtonElement>("#view button")?.click(); await drawn(); };

  await inWindow(language, (path) => (path === "/api/browser/copilot" ? { status: 403, body: { detail: code } } : previewed(null)(path)));
  document.querySelector<HTMLButtonElement>("#view .start")?.click();
  await drawn();
  expect(text(".refusal p")).toBe(words);

  const scans: Reply[] = [{ status: 403, body: { detail: code } }, { status: 422, body: { detail: [{ msg: "html" }] } }];
  await inWindow(language, (path) => (path === "/api/browser/copilot/read-offer" ? scans.shift() : previewed({ status: 404, detail: "refused_no_offer" })(path)));
  expect(text(".refusal p")).toBe(SAID.find(([known]) => known === "refused_no_offer")?.[at]);
  await press();
  expect(text("#view > .note")).toContain(words);
  await press();
  expect(text("#view > .note")).toContain("422");
});

test.each(LANGUAGES)("in %s, the panel words each code of a refused Take over and of a send recorded by hand", async (language, at) => {
  const entry = { applicationId: 42, reads: false, allowedHosts: ["jobs.example.org"] };
  const review = { title: PREVIEW.title, company: PREVIEW.company, url: "https://jobs.example.org/northwind", state: "filled", problems: [], review_error: null, fill_error: null, fill_again: false };
  const replies: Reply[] = SAID.map(([code]) => ({ status: 409, body: { detail: code } }));
  replies.push({ status: 422, body: { detail: [{ msg: "tab_id" }] } });
  const panel = async (status: object, path: string, lock: object) => {
    const answers = [...replies];
    const tab = setup({
      lock, status: { ...STATUS, ...status },
      route: (asked) => (asked === "/api/applications/42/review" ? { status: 200, body: review }
        : asked === "/api/browser/locks/42" ? { status: 200, body: { status: "set", tab_id: 7 } }
        : asked === path ? answers.shift() : undefined),
    });
    await tab.chrome.storage.local.set({ language });
    await openPanel(tab.view);
    await drawn();
    return tab;
  };
  const each = async (tab: Awaited<ReturnType<typeof panel>>, press: string) => {
    for (const said of SAID) {
      tab.pick(press);
      await drawn();
      expect([...tab.view.querySelectorAll("p.note")].map((p) => p.textContent)).toContain(said[at]);
    }
    tab.pick(press);
    await drawn();
    expect(tab.view.textContent).toContain("(422)");
  };

  const agents = await panel({ language: null, state: "filled" }, "/api/browser/copilot/42/take-over", entry);
  await each(agents, language === "fr" ? "Reprendre la main" : "Take over");

  const copilot = await panel({ send_unconfirmed: true }, "/api/browser/copilot/42/sent-by-hand", { ...entry, reads: true, copilot: true });
  await each(copilot, language === "fr" ? "Je l'ai envoyée" : "I sent it");
});

test.each(LANGUAGES)("in %s, the window's Retry and I sent it word each code of their refusal", async (language, at) => {
  for (const [state, path, label] of [
    [{ failed: "draft", state: "form_captured" }, "/api/browser/copilot", language === "fr" ? "Réessayer" : "Retry"],
    [{ send_unconfirmed: true }, "/api/browser/copilot/42/sent-by-hand", language === "fr" ? "Je l'ai envoyée" : "I sent it"],
  ] as const) {
    const replies: Reply[] = SAID.map(([code]) => ({ status: 409, body: { detail: code } }));
    replies.push({ status: 422, body: { detail: [{ msg: "url" }] } });
    const tab = setup({ lock: null, status: { ...STATUS, problems: [], ...state }, route: (asked) => (asked === path ? replies.shift() : undefined) });
    tab.session["copilot-tab:7"] = { url: "https://jobs.example.org/northwind", card: { title: PREVIEW.title, company: PREVIEW.company } };
    await tab.chrome.storage.local.set({ language });
    await openWindow();
    const press = async () => { [...document.querySelectorAll("button")].find((b) => b.textContent === label)?.click(); await drawn(); };
    for (const said of SAID) {
      await press();
      expect(text("#view > .note")).toBe(said[at]);
    }
    await press();
    expect(text("#view > .note")).toContain("(422)");
  }
});
