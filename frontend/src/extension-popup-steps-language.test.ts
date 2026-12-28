// The extension's window (extension/popup.js) once an application started, in the language applAI's
// settings chose: steps, failures, Review, files, on Northwind.
import { afterEach, expect, test, vi } from "vitest";

import extensionEn from "../../extension/locales/en.json";
import extensionFr from "../../extension/locales/fr.json";
import webEn from "./locales/en.json";
import webFr from "./locales/fr.json";
import { FILES, openWindow, type Reply, settle, setup, STATUS } from "./tests/extension-panel-fakes";

afterEach(() => {
  vi.unstubAllGlobals();
  document.documentElement.lang = "";
});

const LANGUAGES = ["fr", "en"] as const;
type Language = (typeof LANGUAGES)[number];

const W = {
  fr: {
    open: "Ouvrir le panneau", connected: "Connecté", chosen: "Français · Photo auto",
    steps: ["Lecture du formulaire", "Rédaction", "Remplissage", "Prêt : vérifie et envoie"],
    adjust: "Ajuster les réponses", retry: "Réessayer", fill: "Remplir avec applAI", byHand: "Je finis à la main",
    byHandNote: "Tu finis à la main : applAI enregistrera ton envoi.", closed: "L'onglet du formulaire est fermé",
    failed: { read: "La lecture du formulaire a échoué", draft: "La rédaction a échoué", fill: "Le remplissage a échoué" },
    signIn: ["Connecte-toi dans cet onglet", "applAI reprend le remplissage après la connexion."],
    nothing: ["Rien n'a été rempli", "applAI n'a trouvé aucun champ à remplir dans ce formulaire : remplis-le à la main."],
    unconfirmed: ["Envoi non confirmé", "applAI n'a pas vu la confirmation de l'envoi.", "Je l'ai envoyée"], sent: "Envoyée",
    running: "Relecture en cours", reviewFailed: ["La relecture a échoué", "Relancer la relecture"],
    reviewed: ["Relecture : rien à signaler", "Relecture : 1 problème", "Relecture : 2 problèmes"],
    problems: ["CV : CV manquant.", "Ville : Champ obligatoire vide."],
    missing: ["Absent de ce site", "École : aucun de « Northwind School », « NS » sur ce site"],
    refused: "applAI a refusé (409). Réessaie dans un instant.",
    attached: "Fichiers transmis", ownCv: "CV d'applAI", letter: "Lettre", view: "Voir",
    kept: "CV non joint : le site garde le sien", untailored: "CV non adapté",
  },
  en: {
    open: "Open the panel", connected: "Connected", chosen: "Français · Photo: auto",
    steps: ["Reading the form", "Drafting", "Filling", "Ready: check and send"],
    adjust: "Adjust the answers", retry: "Retry", fill: "Fill with applAI", byHand: "I'll finish by hand",
    byHandNote: "You finish by hand: applAI will record your send.", closed: "The form's tab is closed",
    failed: { read: "Reading the form failed", draft: "Drafting failed", fill: "Filling failed" },
    signIn: ["Sign in in this tab", "applAI goes on filling after you sign in."],
    nothing: ["Nothing was filled", "applAI found no field to fill in this form: fill it in by hand."],
    unconfirmed: ["Send not confirmed", "applAI did not see the confirmation of the send.", "I sent it"], sent: "Sent",
    running: "Review in progress", reviewFailed: ["The review failed", "Run the review again"],
    reviewed: ["Review: nothing to report", "Review: 1 problem", "Review: 2 problems"],
    problems: ["CV: CV missing.", "Ville: Required field left empty."],
    missing: ["Not on this site", "École: none of “Northwind School”, “NS” on this site"],
    refused: "applAI refused (409). Try again in a moment.",
    attached: "Attached files", ownCv: "applAI's CV", letter: "Letter", view: "View",
    kept: "CV not attached: the site keeps its own", untailored: "Untailored CV",
  },
};

const KEPT = { url: "https://jobs.example.org/northwind", card: { title: "Chargée de logistique", company: "Northwind" } };
const SHOWN = { ...STATUS, problems: [] }; // as the window reads it
const drawn = async () => { for (let n = 0; n < 12; n++) await settle(); };
const words = () => [...document.body.querySelectorAll("*")].flatMap((element) =>
  [...element.childNodes].filter((node) => node.nodeType === 3).map((node) => node.textContent?.trim()).filter(Boolean));
const press = async (label: string) => {
  [...document.querySelectorAll("button")].find((b) => b.textContent === label)?.click();
  await drawn();
};

// Every word of the window on Northwind's tab: its blocks between the steps and the files.
function framed(language: Language, blocks: string[], { adjust = true, files = true } = {}) {
  const w = W[language];
  return ["applAI", w.connected, "NO", KEPT.card.title, KEPT.card.company, w.chosen, ...w.steps, ...(adjust ? [w.adjust] : []), ...blocks,
    ...(files ? [w.attached, "PDF", "CV_Camille_Martin.pdf", "CV", w.view, "PDF", "Lettre Northwind.pdf", w.letter, w.view] : []), w.open];
}

async function open(language: Language, more: object, route?: (path: string) => Reply | undefined) {
  const shown = { now: { ...SHOWN, ...more } as object };
  const tab = setup({ lock: null, status: () => shown.now, route });
  tab.session["copilot-tab:7"] = KEPT;
  await tab.chrome.storage.local.set({ language });
  await openWindow();
  return shown;
}

test.each(LANGUAGES)("in %s, each step's failure", async (language) => {
  const w = W[language];
  for (const [failed, state] of [["read", "created"], ["draft", "form_captured"]] as const) {
    await open(language, { failed, state, files: [], filled: null });
    expect(words()).toEqual(framed(language, [w.failed[failed], w.retry], { adjust: false, files: false }));
  }

  const fill = { failed: "fill", state: "answers_checked", fill_error: "timeout" };
  await open(language, fill);
  expect(words()).toEqual(framed(language, [w.failed.fill, w.retry, w.byHand]));

  await open(language, { ...fill, by_hand: true });
  expect(words()).toEqual(framed(language, [w.failed.fill, w.byHandNote, w.retry]));
});

test.each(LANGUAGES)("in %s, the form's tab closed, the sign-in and nothing filled", async (language) => {
  const w = W[language];
  await open(language, { failed: "fill", state: "answers_checked", fill_error: "fill_lock_failed" });
  expect(words()).toEqual(framed(language, [w.closed, w.fill, w.byHand]));

  await open(language, { state: "answers_checked", sign_in: true });
  expect(words()).toEqual(framed(language, w.signIn));

  await open(language, { filled: 0 });
  expect(words()).toEqual(framed(language, w.nothing));
});

test.each(LANGUAGES)("in %s, a send not confirmed, then sent", async (language) => {
  const w = W[language];
  const shown = await open(language, { send_unconfirmed: true }, (path) =>
    (path === "/api/browser/copilot/42/sent-by-hand" ? { status: 200, body: {} } : undefined));
  expect(words()).toEqual(framed(language, w.unconfirmed));

  shown.now = { ...SHOWN, state: "sent" };
  await press(w.unconfirmed[2] as string);
  expect(words()).toEqual(framed(language, [w.sent], { adjust: false }));
});

test.each(LANGUAGES)("in %s, Review running, failed, and refused when run again", async (language) => {
  const w = W[language];
  await open(language, { review: "running" });
  expect(words()).toEqual(framed(language, [w.running]));

  await open(language, { review: "failed" }, (path) =>
    (path === "/api/browser/copilot/42/review" ? { status: 409, body: {} } : undefined));
  expect(words()).toEqual(framed(language, w.reviewFailed));

  await press(w.reviewFailed[1] as string);
  expect(words()).toEqual(framed(language, [...w.reviewFailed, w.refused]));
});

test.each(LANGUAGES.flatMap((language) => [0, 1, 2].map((n) => [language, n] as const)))("in %s, Review done with %i problems", async (language, n) => {
  const w = W[language];
  const problems = [{ severity: "blocking", field: "CV", message: "cv_missing" }, { severity: "warning", field: "Ville", message: "required_empty" }];
  await open(language, { review: "done", problems: problems.slice(0, n) });
  expect(words()).toEqual(framed(language, [w.reviewed[n] as string, ...w.problems.slice(0, n)]));
});

test.each(LANGUAGES)("in %s, the values the site does not offer, and the CV not attached or untailored", async (language) => {
  const w = W[language], [cv] = FILES;
  await open(language, { missing: [{ label: "École", tried: ["Northwind School", "NS"] }] });
  expect(words()).toEqual(framed(language, w.missing));

  for (const [file, title, kind] of [
    [{ ...cv, attached: false }, w.ownCv, w.kept],
    [{ ...cv, warning: "cv_untailored" }, w.attached, w.untailored],
  ] as const) {
    await open(language, { files: [file] });
    expect(words()).toEqual(framed(language, [title, "PDF", "CV_Camille_Martin.pdf", kind, w.view], { files: false }));
  }
});

test.each([["fr", extensionFr, webFr, "« ", " »"], ["en", extensionEn, webEn, "“", "”"]] as const)(
  "in %s, the web app's closed tab names the window's button", (_, extension, web, before, after) => {
    expect(web["validation.tab_lost_copilot"]).toContain(`${before}${extension["window.fill"]}${after}`);
  });
