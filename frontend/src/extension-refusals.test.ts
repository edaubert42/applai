// applAI's refusals are codes (the routes of copilot's start, Take over, the send recorded by hand):
// the extension's window and side panel word each in the language shown, on Northwind.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { openWindow, type Reply, settle, setup, STATUS } from "./tests/extension-panel-fakes";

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
