// The side panel's new answer (extension/panel/question.js) and the profile's values
// (panel/infos.js) in the language applAI's settings chose, on Northwind.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { markSlot } from "../../extension/panel/page.js";
import { DRAFT, type Reply, settle, setup, STATUS } from "./tests/extension-panel-fakes";

afterEach(() => vi.unstubAllGlobals());

const drawn = async () => { for (let n = 0; n < 12; n++) await settle(); };
// Every word the panel shows or reads aloud, the candidate's own included.
const words = (view: HTMLElement) => [...new Set([...view.querySelectorAll("*")].flatMap((element) => [
  ...["title", "aria-label", "placeholder"].map((name) => element.getAttribute(name)),
  ...[...element.childNodes].filter((node) => node.nodeType === 3).map((node) => node.textContent),
]).filter(Boolean))];
const LANGUAGES = ["fr", "en"] as const;
type Language = (typeof LANGUAGES)[number];
type Tab = ReturnType<typeof setup>;

const HTML = `<form><textarea id="q" name="question_111"></textarea>
  <div id="rich" contenteditable="true" tabindex="0"></div><input type="file" id="cv" name="cv"></form>`;
const QUESTION = "Why Northwind?";

const W = {
  fr: {
    back: "‹ Tout", title: "Nouvelle réponse", reading: "Lecture de la page…", label: "Question comprise · corrige-la si besoin",
    instruction: "Une consigne ? (facultatif)", write: "Rédiger et remplir",
    added: "Ajoutée à la candidature : elle reste dans « Réponses », même si tu recharges la page.",
    missing: "Écris la question", drafting: "Rédaction en cours…", refused: "applAI a refusé (500).",
    unreached: "applAI ne répond pas : rien n'a changé dans la page.",
    notWritten: "applAI n'écrit pas dans cette page : écris ta réponse toi-même.",
    unlisted: "applAI ne lit pas cette case : écris ta réponse dans la page.",
    file: "C'est un champ de fichier : applAI n'y écrit pas de réponse.",
  },
  en: {
    back: "‹ All", title: "New answer", reading: "Reading the page…", label: "Question understood · correct it if needed",
    instruction: "An instruction? (optional)", write: "Draft and fill",
    added: "Added to the application: it stays in “Answers”, even if you reload the page.",
    missing: "Write the question", drafting: "Drafting…", refused: "applAI refused (500).",
    unreached: "applAI is not answering: nothing changed in the page.",
    notWritten: "applAI does not write in this page: write your answer yourself.",
    unlisted: "applAI does not read this box: write your answer in the page.",
    file: "This is a file field: applAI writes no answer in it.",
  },
};

// The panel opened by the menu's click on a box of the page.
async function asked(language: Language, box: string, more: Parameters<typeof setup>[0] = {}, before: (tab: Tab) => void = () => {}) {
  const tab = setup({ html: HTML, ...more });
  await tab.chrome.storage.local.set({ language });
  Object.defineProperty(tab.page, "activeElement", { value: tab.page.getElementById(box), configurable: true });
  before(tab);
  await openPanel(tab.view, { tabId: 7, selection: QUESTION });
  await drawn();
  return tab;
}

test.each(LANGUAGES)("in %s, a new answer: each refusal of a box", async (language) => {
  const w = W[language];
  for (const [box, status, why] of [["q", { ...STATUS, by_code: false }, w.notWritten], ["rich", STATUS, w.unlisted], ["cv", STATUS, w.file]] as const) {
    const tab = await asked(language, box, { status });
    expect(words(tab.view)).toEqual([w.back, w.title, why]);
    expect(tab.questioned).toEqual([]);
  }
});

test.each(LANGUAGES)("in %s, a new answer: the page read, the question missing, Drafting run, refused and unreached", async (language) => {
  const w = W[language];
  const reading = await asked(language, "q", {}, (tab) => {
    const run = tab.chrome.scripting.executeScript;
    tab.chrome.scripting.executeScript = vi.fn((call) => (call.func === markSlot ? new Promise<never>(() => {}) : run(call)));
  });
  expect(words(reading.view)).toEqual([w.back, w.title, w.reading]);

  let answered: (reply: { status: number; body: unknown }) => void = () => {};
  const held: Reply = new Promise((resolve) => { answered = resolve; });
  const tab = await asked(language, "q", { questions: [held, "unreachable", { status: 409, body: { detail: "Drafting runs on application 42." } }] });
  const screen = [w.back, w.title, w.label, w.instruction, w.write, w.added];
  expect(words(tab.view)).toEqual(screen);

  const question = tab.view.querySelector("textarea") as HTMLTextAreaElement;
  const write = async () => { tab.pick(w.write); await drawn(); };
  const said = () => [...tab.view.querySelectorAll(".ask > p.note")].at(-1)?.textContent;
  question.value = " ";
  await write();
  expect([said(), tab.questioned]).toEqual([w.missing, []]);

  question.value = QUESTION;
  await write();
  expect(words(tab.view)).toEqual([w.back, w.title, w.label, w.instruction, w.drafting, w.added]);
  answered({ status: 500, body: {} });
  await drawn();
  expect(said()).toBe(w.refused);
  await write();
  expect(said()).toBe(w.unreached);
  await write();
  expect(said()).toBe("Drafting runs on application 42."); // applAI's own words, as answered
  expect([tab.questioned.length, tab.woken()]).toEqual([3, []]);
  await write(); // the retry
  expect([tab.questioned.length, tab.woken().length, tab.view.textContent?.includes(w.title)]).toEqual([4, 1, false]);
});

const ROWS = [
  ["identity", "first_name", "Camille"], ["identity", "last_name", "Martin"], ["identity", "email", "camille.martin@example.org"],
  ["identity", "phone", "+33 6 00 00 00 00"], ["identity", "city", "Lyon"], ["identity", "street", "1 rue des Exemples"],
  ["identity", "postal_code", "69003"], ["identity", "country", "France"],
  ["base_answers", "linkedin", "https://linkedin.example.org/in/camille-martin"],
  ["application", "salary", "42000"], ["application", "cv_title_line", DRAFT.title],
].map(([group, key, value]) => ({ group, key, value }));

const INFOS = {
  fr: {
    open: "Mes infos", search: ["Chercher", "Chercher : « linkedin », « salaire »…"], copy: "Copier",
    groups: ["Contact", "Candidature", "Cette candidature"],
    labels: ["Prénom", "Nom", "E-mail", "Téléphone", "Ville", "Rue", "Code postal", "Pays", "linkedin", "Prétentions", "Titre du CV"],
    failed: ["Chrome a refusé la copie", "applAI a répondu 500 : réessaie dans un instant.", "applAI ne répond pas : réessaie dans un instant."],
  },
  en: {
    open: "My details", search: ["Search", "Search: “linkedin”, “salary”…"], copy: "Copy",
    groups: ["Contact", "Application", "This application"],
    labels: ["First name", "Last name", "E-mail", "Phone", "City", "Street", "Postal code", "Country", "linkedin", "Expected salary", "CV title line"],
    failed: ["Chrome refused the copy", "applAI answered 500: try again in a moment.", "applAI is not answering: try again in a moment."],
  },
};

async function details(language: Language, reply: Reply = { status: 200, body: ROWS }) {
  const tab = setup({ route: (path) => (path === "/api/browser/copilot/42/infos" ? reply : undefined) });
  await tab.chrome.storage.local.set({ language });
  await openPanel(tab.view);
  await drawn();
  tab.view.querySelector<HTMLButtonElement>(".entry button")?.click();
  await drawn();
  return tab;
}

test.each(LANGUAGES)("in %s, the profile's values: every word, a copy refused, applAI failing and unreached", async (language) => {
  const w = INFOS[language];
  vi.stubGlobal("navigator", { clipboard: { writeText: async () => { throw new DOMException("denied", "NotAllowedError"); } } });
  const tab = await details(language);
  const row = (n: number) => [w.labels[n], ROWS[n]?.value];
  expect(words(tab.view)).toEqual([W[language].back, w.open, ...w.search, w.groups[0], ...row(0), w.copy,
    ...[1, 2, 3, 4, 5, 6, 7].flatMap(row), w.groups[1], ...row(8), w.groups[2], ...row(9), ...row(10)]);
  tab.view.querySelector<HTMLButtonElement>("button.copy")?.click();
  await drawn();
  expect(words(tab.view).at(-1)).toBe(w.failed[0]);

  for (const [n, reply] of [{ status: 500, body: {} }, "unreachable" as const].entries()) {
    const failed = await details(language, reply);
    expect(words(failed.view)).toEqual([W[language].back, w.open, ...w.search, w.failed[n + 1]]);
  }
});

test.each([
  ["fr", "PRENOM", "Camille"], ["fr", "pretentions", "42000"], ["fr", "télephone", "+33 6 00 00 00 00"],
  ["en", "FIRST NAME", "Camille"], ["en", "expected salary", "42000"], ["en", "phóne", "+33 6 00 00 00 00"],
  ["en", "prenom", null], ["fr", "first name", null],
] as const)("in %s, searching « %s » finds the row by its label as shown", async (language, typed, value) => {
  const tab = await details(language);
  const box = tab.view.querySelector("input[type=search]") as HTMLInputElement;
  box.value = typed;
  box.dispatchEvent(new Event("input"));
  expect([...tab.view.querySelectorAll("li .value")].map((node) => node.textContent)).toEqual(value ? [value] : []);
});
