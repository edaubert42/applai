// The side panel's files, preview and CV screen (extension/panel/files.js, preview.js, cv.js) in the
// language applAI's settings chose, on Northwind.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { attachables, DRAFT, FILE_PAGE, FILES, INTRO, PAGE, settle, setup, STATUS, TITLE } from "./tests/extension-panel-fakes";

afterEach(() => vi.unstubAllGlobals());

const drawn = async () => { for (let n = 0; n < 12; n++) await settle(); };
const texts = (root: ParentNode, selector: string) => [...root.querySelectorAll(selector)].map((e) => e.textContent);
const LANGUAGES = ["fr", "en"] as const;
type Language = (typeof LANGUAGES)[number];
type Tab = ReturnType<typeof setup>;

async function opened(language: Language, more: Parameters<typeof setup>[0], before: (tab: Tab) => void = () => {}) {
  const tab = setup(more);
  await tab.chrome.storage.local.set({ language });
  before(tab);
  await openPanel(tab.view);
  await drawn();
  return tab;
}
const holds = (tab: Tab) => Object.defineProperty(attachables(tab)[0], "files", { value: [new File(["cv"], "CV_Camille_Martin.pdf")] });
const unattached = FILES.map((f) => ({ ...f, attached: false }));
const untailored = FILES.map((f) => ({ ...f, warning: "cv_untailored" }));
const together = { by_code: false, letter_with_cv: true };

test.each(LANGUAGES)("in %s, each state of a file, its button, and the section's words", async (language) => {
  const w = {
    fr: { files: "Fichiers", joined: "CV · joint", old: "CV · ancienne version dans la page", out: "Lettre · pas dans la page",
      kept: ["CV · non joint, le site garde le sien", "Lettre · non joint, le site garde le sien"], none: ["CV non adapté · aucun emplacement dans la page", "Lettre · aucun emplacement dans la page"],
      attach: "Joindre ici", preview: "Aperçu", link: "Ouvrir le PDF", slot: "Emplacement dans la page", later: "Les fichiers ne sont pas encore prêts.", error: "CV : boom" },
    en: { files: "Files", joined: "CV · attached", old: "CV · older version on the page", out: "Letter · not on the page",
      kept: ["CV · not attached, the site keeps its own", "Letter · not attached, the site keeps its own"], none: ["Untailored CV · no slot on the page", "Letter · no slot on the page"],
      attach: "Attach here", preview: "Preview", link: "Open the PDF", slot: "Slot on the page", later: "The files are not ready yet.", error: "CV: boom" },
  }[language];
  const rows = (tab: Tab) => [texts(tab.view, ".file .kind"), texts(tab.view, ".file > button, .file > a")];

  const held = await opened(language, { html: FILE_PAGE("CV", "Portfolio") }, holds);
  expect(rows(held)).toEqual([[w.joined, w.out], [w.preview, w.attach]]);
  expect([texts(held.view, "h2"), held.view.querySelector(".slots .note")?.textContent]).toEqual([expect.arrayContaining([w.files]), w.slot]);
  const linked = await opened(language, { html: FILE_PAGE("CV"), draft: { ...DRAFT, answers: [] }, status: { ...STATUS, files: FILES.slice(1) } },
    (tab) => Object.defineProperty(attachables(tab)[0], "files", { value: [new File(["letter"], "Lettre Northwind.pdf")] }));
  expect(rows(linked)[1]).toEqual([w.link]);

  const old = await opened(language, { html: FILE_PAGE("CV") }, (tab) => { holds(tab); tab.session["copilot-renewed:7:42:cv"] = { fills: 0 }; });
  expect(texts(old.view, ".file .kind")[0]).toBe(w.old);
  const kept = await opened(language, { html: FILE_PAGE("CV"), status: { ...STATUS, files: unattached } });
  expect(texts(kept.view, ".file .kind")).toEqual(w.kept);
  const none = await opened(language, { status: { ...STATUS, state: "reviewed", files: untailored.map((f) => (f.slot === "cv" ? f : { ...f, warning: null })) } });
  expect(texts(none.view, ".file .kind")).toEqual(w.none);

  expect((await opened(language, { status: { ...STATUS, files: [] } })).view.textContent).toContain(w.later);
  const failed = await opened(language, { status: { ...STATUS, files: [], cv_error: "boom" } });
  expect(texts(failed.view, "p.note")).toContain(w.error);
});

test.each(LANGUAGES)("in %s, each answer to an attach", async (language) => {
  const w = {
    fr: { attach: "Joindre ici", replies: [["attached", "Joint."], ["refused", "Pas maintenant : applAI remplit cet onglet, ou ce n'est plus celui de la candidature."],
        ["file_not_served", "Pas joint : fichier indisponible."], ["not_held", "La page n'a pas pris le fichier : choisis l'emplacement de nouveau."],
        [null, "applAI ne répond pas : rien n'a été joint."]],
      pick: "Choisis un emplacement", noSlot: "Aucun emplacement de fichier dans la page",
      hidden: "Ce site cache sa case : ouvre l'aperçu, enregistre le PDF, puis choisis-le avec le bouton du site.", preview: "Aperçu",
      alone: "Pas joint : cette case prend le CV et la lettre, « Joindre ici » n'y laisserait que l'un des deux. Relance le remplissage dans applAI : il y met les deux." },
    en: { attach: "Attach here", replies: [["attached", "Attached."], ["refused", "Not now: applAI is filling this tab, or it is no longer the application's."],
        ["file_not_served", "Not attached: file unavailable."], ["not_held", "The page did not take the file: pick the slot again."],
        [null, "applAI is not answering: nothing was attached."]],
      pick: "Pick a slot", noSlot: "No file slot on the page",
      hidden: "This site hides its slot: open the preview, save the PDF, then pick it with the site's button.", preview: "Preview",
      alone: "Not attached: this box takes the CV and the letter, “Attach here” would leave only one of the two there. Resume the application in applAI: it puts both." },
  }[language];
  const said = async (tab: Tab) => {
    tab.pick(w.attach);
    await drawn();
    return tab.view.querySelector(".file .note")?.textContent;
  };

  const tab = await opened(language, { html: FILE_PAGE("CV") });
  for (const [reply, sentence] of w.replies) {
    tab.chrome.runtime.sendMessage.mockImplementationOnce(async () => reply);
    expect(await said(tab)).toBe(sentence);
  }
  expect(await said(await opened(language, { html: FILE_PAGE("A", "B") }))).toBe(w.pick);
  expect(await said(await opened(language, { html: PAGE, status: { ...STATUS, state: "reviewed" } }))).toBe(w.noSlot);
  const byHand = await opened(language, { html: '<form><div><input type="file" hidden><button type="button">Parcourir…</button></div></form>' });
  expect([await said(byHand), texts(byHand.view, ".file .note.actions button")]).toEqual([w.hidden, [w.preview]]);
  const one = (state: string) => opened(language, { html: FILE_PAGE("CV"), status: { ...STATUS, ...together, state } });
  expect(await said(await one("filled"))).toBe(w.alone);
  expect(await said(await one("answers_checked"))).toBe(w.replies[1]?.[1]); // the agent has the tab
});

test.each(LANGUAGES)("in %s, the preview loading, gone and not reached", async (language) => {
  const w = {
    fr: ["Chargement de l'aperçu…", "Fichier indisponible", "applAI ne répond pas : l'aperçu n'est pas chargé."],
    en: ["Loading the preview…", "File unavailable", "applAI is not answering: the preview is not loaded."],
  }[language];
  const note = (tab: Tab) => tab.view.querySelector("p.note")?.textContent;
  for (const [n, letter] of (["gone", "unreachable"] as const).entries()) {
    const tab = await opened(language, { letters: [letter] });
    tab.view.querySelectorAll<HTMLButtonElement>(".files .name button")[1]?.click(); // the letter's PDF
    expect(note(tab)).toBe(w[0]);
    await drawn();
    expect(note(tab)).toBe(w[n + 1]);
  }
});

const openCv = async (tab: Tab) => {
  tab.view.querySelector<HTMLButtonElement>(".files .name button")?.click();
  await drawn();
  return tab;
};
const changes = ["reorder", "reword", "drop", "intro"].map((op) => ({ op, status: "accepted" }));
const CV = {
  fr: { of: "adapté à l'offre", not: "non adapté à l'offre", boxes: ["Titre · repris de l'offre", "Intro · adaptée à l'offre"], plain: ["Titre", "Intro"],
    labels: ["Titre du CV", "Intro du CV"], keep: "Garder", modify: "Modifier", link: "Ouvrir le PDF", attach: "Joindre ici", changed: "Ce qui a changé pour cette offre",
    changes: ["Compétences réordonnées", "Point reformulé", "Point retiré", "Intro adaptée"],
    after: "Après un changement, le CV est refait en PDF et rejoint dans la page.", alone: "Après un changement, le CV est refait en PDF." },
  en: { of: "tailored to the offer", not: "not tailored to the offer", boxes: ["Title · taken from the offer", "Intro · tailored to the offer"], plain: ["Title", "Intro"],
    labels: ["CV title line", "CV intro"], keep: "Keep", modify: "Edit", link: "Open the PDF", attach: "Attach here", changed: "What changed for this offer",
    changes: ["Skills reordered", "Line reworded", "Line dropped", "Intro fitted to the offer"],
    after: "After a change, the CV is made again as a PDF and attached to the page again.", alone: "After a change, the CV is made again as a PDF." },
};

test.each(LANGUAGES)("in %s, the CV's screen: its words and each kind of change", async (language) => {
  const w = CV[language];
  const tab = await openCv(await opened(language, { draft: { ...DRAFT, cv_headline: TITLE, cv_changes: changes } }));
  expect(tab.view.querySelector(".head .note")?.textContent).toBe(w.of);
  expect(texts(tab.view, ".box .note")).toEqual(w.boxes);
  expect([...tab.view.querySelectorAll(".box input, .box textarea")].map((e) => e.getAttribute("aria-label"))).toEqual(w.labels);
  expect([texts(tab.view, ".box button"), texts(tab.view, ".actions button, .actions a")]).toEqual([[w.keep], [w.link, w.attach]]);
  expect([texts(tab.view, "h2"), texts(tab.view, ".changes li")]).toEqual([["CV", w.changed], w.changes]);
  expect(tab.view.lastElementChild?.textContent).toBe(w.after);

  const other = await openCv(await opened(language, { status: { ...STATUS, ...together, files: untailored } }));
  expect([other.view.querySelector(".head .note")?.textContent, texts(other.view, ".box .note")]).toEqual([w.not, w.plain]);
  expect(other.view.lastElementChild?.textContent).toBe(w.alone);
});

const REFUSED_INTRO = {
  fr: "L'intro écrite pour cette offre contenait un mot ou un nombre absent du CV et des faits qu'elle cite : le CV garde l'intro habituelle de son contrat.",
  en: "The intro written for this offer held a word or a number found neither in the CV nor in the facts it cites: the CV keeps its contract's usual intro.",
};

test.each(LANGUAGES)("in %s, a tailored intro refused for its words is said, beside another warning too, till the candidate writes theirs", async (language) => {
  let lost = false;
  for (const warning of ["cv_intro_refused", "cv_change_left_out: cv_intro_refused: cv_no_photo"]) {
    const tab = await openCv(await opened(language, { draft: () => { if (lost) throw new TypeError("Failed to fetch"); return { ...DRAFT, cv_warning: warning }; } }));
    expect(tab.view.textContent).toContain(REFUSED_INTRO[language]);
    lost = true; // the draft is not read again after the edit
    const box = tab.view.querySelector("textarea.intro") as HTMLTextAreaElement;
    box.value = "Mon intro.";
    box.dispatchEvent(new Event("input"));
    [...tab.view.querySelectorAll("button")].find((b) => b.textContent === CV[language].modify)?.click();
    await drawn();
    await drawn();
    expect(tab.titled).toHaveLength(1);
    expect(tab.view.textContent).not.toContain(REFUSED_INTRO[language]);
    lost = false;
  }

  const other = await openCv(await opened(language, { draft: { ...DRAFT, cv_warning: "cv_intro_over_one_page" } }));
  expect(other.view.textContent).not.toContain(REFUSED_INTRO[language]);
});

test.each(LANGUAGES)("in %s, each answer to a title or an intro posted", async (language) => {
  const w = CV[language];
  const said = {
    fr: ["Envoi à applAI…", "Titre gardé.", "Titre modifié : le CV est refait.", "Intro modifiée : le CV est refait.", "applAI a refusé (500).",
      "applAI ne répond pas : le titre n'a pas changé.", "applAI ne répond pas : l'intro n'a pas changé.", "Intro modifiée : le CV est refait. Changements non relus : rouvre ce panneau."],
    en: ["Sending to applAI…", "Title kept.", "Title changed: the CV is made again.", "Intro changed: the CV is made again.", "applAI refused (500).",
      "applAI is not answering: the title did not change.", "applAI is not answering: the intro did not change.", "Intro changed: the CV is made again. Changes not read again: reopen this panel."],
  }[language];
  let answer: (reply: { status: number; body: unknown }) => void = () => {};
  const held = new Promise<{ status: number; body: unknown }>((resolve) => { answer = resolve; });
  const ok = { status: 200, body: DRAFT };
  let lost = false;
  const tab = await openCv(await opened(language, { titles: [held, ok, ok, { status: 500, body: {} }, "unreachable", "unreachable", ok],
    draft: () => { if (lost) throw new TypeError("Failed to fetch"); return DRAFT; } }));
  const notes = () => texts(tab.view, "#view > p.note");
  const post = async (box: string, value: string) => {
    const input = tab.view.querySelector(box) as HTMLInputElement;
    input.value = value;
    input.dispatchEvent(new Event("input"));
    const buttons = tab.buttons(w.modify);
    buttons[box === "input.title" ? 0 : buttons.length - 1]?.click();
    await drawn();
    return notes();
  };

  tab.pick(w.keep);
  expect(notes()).toContain(said[0]);
  answer({ status: 204, body: null });
  await drawn();
  expect(notes()).toContain(said[1]);
  expect(await post("input.title", TITLE)).toContain(said[2]);
  expect(await post("textarea.intro", INTRO)).toContain(said[3]);
  expect(await post("input.title", TITLE)).toContain(said[4]);
  expect(await post("input.title", TITLE)).toContain(said[5]);
  expect(await post("textarea.intro", INTRO)).toContain(said[6]);
  lost = true;
  expect(await post("textarea.intro", INTRO)).toContain(said[7]);
});
