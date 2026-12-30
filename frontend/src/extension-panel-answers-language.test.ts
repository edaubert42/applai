// The side panel's answers (extension/panel/answers.js) in the language applAI's settings chose,
// on Northwind.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { answer, DRAFT, LETTER, SECOND, settle, setup, STATUS, TEAM, variant, VARIANTS, WHY } from "./tests/extension-panel-fakes";

afterEach(() => vi.unstubAllGlobals());

const drawn = async () => { for (let n = 0; n < 12; n++) await settle(); };
const texts = (root: ParentNode, selector: string) => [...root.querySelectorAll(selector)].map((e) => e.textContent);
// Every word the panel shows or reads aloud, the answer's and the offer's own included.
const words = (view: HTMLElement) => [...new Set([...view.querySelectorAll("*")].flatMap((element) => [
  ...["title", "aria-label", "placeholder"].map((name) => element.getAttribute(name)),
  ...[...element.childNodes].filter((node) => node.nodeType === 3).map((node) => node.textContent),
]).filter(Boolean))];
const LANGUAGES = ["fr", "en"] as const;
type Language = (typeof LANGUAGES)[number];
type Tab = ReturnType<typeof setup>;
const [WHY_LABEL, LETTER_LABEL] = ["Pourquoi Northwind ?", "Lettre de motivation"];

const W = {
  fr: {
    back: "‹ Tout", copy: "Copier", variants: "3 variantes", change: "Ce que tu veux changer", ask: "Demande un changement…", adjust: "Ajuster",
    hint: "Surligne un passage au-dessus pour ne changer que lui.", keep: "Retenir pour la suite", same: "Identique à la page", edited: "Modifiée dans la page",
    quick: ["Plus court", "Plus concret", "Plus personnel"], letterQuick: ["Plus court", "Plus concret", "Moins formel"],
    whole: "Retour sur toute la lettre (facultatif)", all: "Réécrire toute la lettre", sides: ["Aperçu", "Paragraphes"], link: "Ouvrir le PDF", attach: "Joindre ici",
    counts: ["1 caractère · 1 paragraphe", "2 caractères · 1 paragraphe", "4 caractères · 2 paragraphes"], letterCount: "3 paragraphes", unit: "caractères",
    only: "Seulement ce passage", drafting: "Rédaction en cours…",
  },
  en: {
    back: "‹ All", copy: "Copy", variants: "3 variants", change: "What you want to change", ask: "Ask for a change…", adjust: "Adjust",
    hint: "Highlight a passage above to change only that one.", keep: "Keep for next time", same: "Same as on the page", edited: "Edited in the page",
    quick: ["Shorter", "More concrete", "More personal"], letterQuick: ["Shorter", "More concrete", "Less formal"],
    whole: "Feedback on the whole letter (optional)", all: "Rewrite the whole letter", sides: ["Preview", "Paragraphs"], link: "Open the PDF", attach: "Attach here",
    counts: ["1 character · 1 paragraph", "2 characters · 1 paragraph", "4 characters · 2 paragraphs"], letterCount: "3 paragraphs", unit: "characters",
    only: "Only this passage", drafting: "Drafting…",
  },
};

async function opened(language: Language, label: string, more: Parameters<typeof setup>[0] = {}, before: (tab: Tab) => void = () => {}) {
  const tab = setup(more);
  await tab.chrome.storage.local.set({ language });
  before(tab);
  await openPanel(tab.view);
  await drawn();
  tab.pick(label);
  await drawn();
  return tab;
}
const click = async (tab: Tab, label: string) => { tab.pick(label); await drawn(); };
const notes = (tab: Tab) => texts(tab.view, ".ask > p.note:not(.meta, .hint)");
const said = (tab: Tab) => notes(tab).at(-1);

test.each(LANGUAGES)("in %s, an answer and a letter shown as cards: every word", async (language) => {
  const w = W[language];
  const question = await opened(language, WHY_LABEL);
  expect(words(question.view)).toEqual([w.back, WHY_LABEL, WHY, `${WHY.length} ${w.unit} · ${w.counts[0]?.split(" · ")[1]}`, w.same,
    w.copy, w.variants, ...w.quick, w.change, w.ask, w.adjust, w.hint, w.keep]);

  const letter = await opened(language, LETTER_LABEL);
  expect(words(letter.view)).toEqual([w.back, LETTER_LABEL, w.copy, ...w.sides, "§ 1", "Madame, Monsieur,", "§ 2", SECOND, "§ 3", "Cordialement.",
    `${LETTER.length} ${w.unit} · ${w.letterCount}`, w.same, w.whole, w.ask, ...w.letterQuick, w.keep, w.all, w.variants]);

  letter.side(w.sides[0] as string);
  await drawn();
  expect(texts(letter.view, ".seg label")).toEqual(w.sides);
  expect(texts(letter.view, "#view > .actions > *")).toEqual([w.link, "", w.adjust, w.attach]);
  expect(letter.buttons(w.copy)).toHaveLength(1);
});

test.each(LANGUAGES)("in %s, the counts read right for 1 and 2, a field of another text, a passage selected", async (language) => {
  const w = W[language];
  for (const [n, text] of ["a", "ab", "a\n\nb"].entries()) {
    const tab = await opened(language, WHY_LABEL, { draft: { ...DRAFT, answers: [answer(0, "question", WHY_LABEL, text)] } });
    expect(texts(tab.view, ".meta span")).toEqual([w.counts[n], w.edited]);
  }
  const tab = await opened(language, WHY_LABEL);
  tab.select("logistique");
  expect(tab.view.querySelector("label.keep")?.textContent).toBe(w.only);
});

test.each(LANGUAGES)("in %s, what is said of a text adjusted or picked, for each value of putBy", async (language) => {
  const w = {
    fr: { said: ["Réponse ajustée : ", "Variante choisie : "], choose: "Choisir",
      put: ["applAI la met dans la page.", "applAI la met dans la page.", "copie-la dans la page.", "elle ira dans la page quand tu relanceras le remplissage dans applAI."] },
    en: { said: ["Answer adjusted: ", "Variant chosen: "], choose: "Choose",
      put: ["applAI puts it in the page.", "applAI puts it in the page.", "copy it into the page.", "it will go into the page when you resume the application in applAI."] },
  }[language];
  const states = [ // applai, agent, candidate, stopped
    {}, { by_code: false, state: "answers_checked" }, { by_code: false }, { by_code: false, state: "answers_checked", fill_error: "boom" },
  ];
  for (const [n, more] of states.entries()) {
    const tab = await opened(language, WHY_LABEL, { status: { ...STATUS, ...more } });
    tab.remark("Plus direct.");
    await click(tab, W[language].adjust);
    expect(said(tab)).toBe(`${w.said[0]}${w.put[n]}`);
    await click(tab, W[language].variants);
    await click(tab, w.choose);
    expect(said(tab)).toBe(`${w.said[1]}${w.put[n]}`);
  }
});

test.each(LANGUAGES)("in %s, a letter the candidate has to attach again, alone or with the CV", async (language) => {
  const w = {
    fr: ["Lettre ajustée : remplace-la dans la page avec « Joindre ici ».",
      "Lettre ajustée : sa case prend aussi le CV, ne la remplace pas seule. Relance le remplissage dans applAI : il y met les deux."],
    en: ["Letter adjusted: replace it in the page with “Attach here”.",
      "Letter adjusted: its box also takes the CV, do not replace the letter alone. Resume the application in applAI: it puts both."],
  }[language];
  for (const [n, letter_with_cv] of [false, true].entries()) {
    const tab = await opened(language, LETTER_LABEL, { status: { ...STATUS, by_code: false, letter_with_cv } });
    tab.remark("Plus direct.");
    await click(tab, W[language].all);
    expect(notes(tab)).toEqual([w[n]]);
    expect(tab.buttons(W[language].attach)).toHaveLength(letter_with_cv ? 0 : 1);
  }
});

test.each(LANGUAGES)("in %s, one and several paragraphs ticked, and a remark missing", async (language) => {
  const w = {
    fr: { one: "Réécrire § 2", two: "Réécrire § 2 et § 3", three: "Réécrire § 1, § 2 et § 3", remark: "Remarque sur le § 2", ask: "Écris ce que tu veux changer", at: " au § 2" },
    en: { one: "Rewrite § 2", two: "Rewrite § 2 and § 3", three: "Rewrite § 1, § 2 and § 3", remark: "Remark on § 2", ask: "Write what you want to change", at: " in § 2" },
  }[language];
  const tab = await opened(language, LETTER_LABEL);
  const tick = async (n: number) => { tab.view.querySelectorAll<HTMLInputElement>(".tick input")[n]?.click(); await drawn(); };
  const button = () => tab.view.querySelector(".ask > button.start")?.textContent;

  await click(tab, W[language].all);
  expect(said(tab)).toBe(w.ask);
  await tick(1);
  const note = tab.view.querySelector(".card textarea");
  expect([button(), note?.getAttribute("aria-label"), note?.getAttribute("placeholder")]).toEqual([w.one, w.remark, W[language].ask]);
  await click(tab, w.one);
  expect(notes(tab)).toEqual([`${w.ask}${w.at}`]);
  await tick(2);
  expect(button()).toBe(w.two);
  await tick(0);
  expect(button()).toBe(w.three);
  expect(tab.posted).toEqual([]);
});

test.each(LANGUAGES)("in %s, a field edited by hand", async (language) => {
  const w = {
    fr: { title: "Tu as modifié ce champ dans la page", page: "Dans la page :", applai: "Rédigé par applAI :",
      help: "« Remplacer » remplace le texte de la page par celui d'applAI, ajusté ou choisi.", replace: "Remplacer" },
    en: { title: "You edited this field in the page", page: "In the page:", applai: "Drafted by applAI:",
      help: "“Replace” swaps the page's text for applAI's, adjusted or chosen.", replace: "Replace" },
  }[language];
  const tab = await opened(language, WHY_LABEL, {}, (t) => { t.field("why").value = "Mon texte."; });
  tab.remark("Plus direct.");
  await click(tab, W[language].adjust);
  expect(words(tab.view.querySelector(".block.warn") as HTMLElement)).toEqual([w.title, w.page, "Mon texte.", w.applai, WHY, w.help, w.replace]);
  expect(tab.posted).toEqual([]);
  await click(tab, w.replace);
  expect(tab.posted).toHaveLength(1);
});

test.each(LANGUAGES)("in %s, the variants", async (language) => {
  const w = { fr: ["Choisir", "Garder l'actuelle"], en: ["Choose", "Keep the current one"] }[language];
  const tab = await opened(language, WHY_LABEL);
  await click(tab, W[language].variants);
  const [short, warm, exact] = VARIANTS.map((v) => v.text);
  expect(words(tab.view.querySelector(".variants") as HTMLElement)).toEqual([short, w[0], warm, VARIANTS[1]?.warnings[0], exact, w[1]]);
});

test.each(LANGUAGES)("in %s, a variant's warnings read as sentences, an agent's own words as they are", async (language) => {
  const w = {
    fr: ["l'ouverture ne cite aucun des faits trouvés sur l'entreprise.", "rien de solide trouvé sur l'entreprise : l'ouverture part de l'offre seule, elle est plus faible.", "la lettre commence comme une autre de vos lettres.", "la lettre ou le message ne nomme pas l'entreprise.", "phrase 2 — « $&, $', $$ »", "le contrôle de la rédaction n'a pas relu cette réponse."],
    en: ["the opening cites none of the facts found about the company.", "nothing solid was found about the company: the opening relies on the offer alone and is weaker.", "the letter opens like another of your letters.", "the letter or message does not name the company.", "sentence 2 — « $&, $', $$ »", "the drafting check did not read this answer."],
  }[language];
  const warnings = ["judge_answer:opening_without_company_fact", "judge_answer:opening_from_offer", "judge_answer:opening_reused", "judge_answer:company_not_named", "judge_sentence:2 — « $&, $', $$ »", "not_judged", "Un chiffre : sans source."];
  const tab = await opened(language, LETTER_LABEL, { asks: [{ status: 200, body: [variant("Une autre lettre.", warnings), variant("Une lettre.")] }] });
  await click(tab, W[language].variants);
  expect(texts(tab.view, ".variants .note")).toEqual([...w, "Un chiffre : sans source."]);
});

test.each(LANGUAGES)("in %s, a quick remark is posted as its button reads, once", async (language) => {
  for (const [n, label] of W[language].quick.entries()) {
    const tab = await opened(language, WHY_LABEL);
    tab.pick(label);
    tab.pick(label); // a second click while the page is read
    await drawn();
    expect(tab.posted).toEqual([{ remarks: [{ answer_id: 0, passage: WHY, text: W[language].quick[n], keep: false, only_passage: false }] }]);
  }
  const letter = await opened(language, LETTER_LABEL);
  await click(letter, W[language].letterQuick[2] as string);
  expect(letter.posted).toMatchObject([{ remarks: [{ text: W[language].letterQuick[2] }] }]);
});

test.each(LANGUAGES)("in %s, a rewrite running, refused and unreached, and a copy Chrome refuses", async (language) => {
  const w = {
    fr: ["applAI a refusé (500).", "applAI ne répond pas : rien n'a changé dans la page.", "Chrome a refusé la copie"],
    en: ["applAI refused (500).", "applAI is not answering: nothing changed in the page.", "Chrome refused the copy"],
  }[language];
  let answered: (reply: { status: number; body: unknown }) => void = () => {};
  const held = new Promise<{ status: number; body: unknown }>((resolve) => { answered = resolve; });
  const tab = await opened(language, WHY_LABEL, { rewrites: [held, "unreachable"] }, (t) => { t.field("team").value = TEAM; });
  const [shorter] = W[language].quick as [string];
  await click(tab, shorter);
  expect(notes(tab)).toEqual([W[language].drafting]);
  answered({ status: 500, body: {} });
  await drawn();
  expect(said(tab)).toBe(w[0]);
  await click(tab, shorter);
  expect(said(tab)).toBe(w[1]);
  expect(tab.woken()).toEqual([]);
  await click(tab, shorter);
  expect([tab.posted.length, tab.woken().length]).toEqual([3, 1]);
  await click(tab, W[language].copy);
  expect(said(tab)).toBe(w[2]);
});
