// The applAI extension's side panel (extension/panel.js) beside a fictional Northwind copilot tab
// (tests/extension-panel-fakes.ts); its CV screen is tested in extension-cv.test.ts.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { markField, markSlot } from "../../extension/panel/page.js";
import {
  APPLAI, attachables, DRAFT, FILE_PAGE, FILES, joindre, later, LETTER, LOCK, names, SECOND, settle, setup, STATUS, TEAM, VARIANTS, WHY,
} from "./tests/extension-panel-fakes";

test("on applAI's own page the panel says to open an application's tab, and asks applAI nothing", async () => {
  const tab = setup({ lock: null });
  tab.chrome.tabs.query = async () => [{ id: 7, url: "http://127.0.0.1:8000/review" }];

  await openPanel(tab.view);

  expect(tab.view.textContent).toBe("Ouvre l'onglet d'une candidature : ce panneau la suit.");
  expect(tab.fetch).not.toHaveBeenCalled();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  getSelection()?.removeAllRanges();
});

test("a copilot tab with two answers and a letter: three questions listed; a click outlines its field in the page", async () => {
  const tab = setup();
  await openPanel(tab.view);

  const listed = [...tab.view.querySelectorAll(".answers > li > button")].map((b) => b.textContent);
  expect(listed).toEqual(["Pourquoi Northwind ?", "Une réussite en équipe ?", "Lettre de motivation"]);
  tab.pick("Une réussite en équipe ?");
  await settle();
  expect(tab.field("team").style.outline).not.toBe("");
  expect([tab.field("why").style.outline, tab.field("letter").style.outline]).toEqual(["", ""]);
  tab.pick("‹ Tout"); // an answer is shown alone: back to the overview, then another
  await settle();
  tab.pick("Lettre de motivation");
  await settle();
  expect([tab.field("team").style.outline, tab.field("letter").style.outline === ""]).toEqual(["", false]);
});

test("« Ajuster » with an empty box says what to write and posts nothing", async () => {
  const tab = setup();
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  tab.remark("   ");
  tab.buttons("Ajuster")[0]?.click();
  await settle();

  expect(tab.view.textContent).toContain("Écris ce que tu veux changer");
  expect(tab.posted).toEqual([]);
  expect(tab.woken()).toEqual([]);
});

test("« Ajuster » posts one remark on the answer picked, keep as ticked, shows Drafting runs, then wakes the loop", async () => {
  let answered: (reply: { status: number; body: unknown }) => void = () => {};
  const tab = setup({ rewrites: [new Promise((resolve) => { answered = resolve; })] });
  await openPanel(tab.view);
  tab.pick("Une réussite en équipe ?");
  tab.remark("Plus court, et cite le délai.");
  (tab.view.querySelector('input[type="checkbox"]') as HTMLInputElement).click();
  const ajuster = tab.buttons("Ajuster")[0];
  ajuster?.click();
  ajuster?.click(); // a double click posts once
  await settle();

  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 1, passage: TEAM, text: "Plus court, et cite le délai.", keep: true, only_passage: false }] }]);
  expect(tab.view.textContent).toContain("Rédaction en cours");
  expect(tab.woken()).toEqual([]);
  answered({ status: 200, body: DRAFT });
  await settle();
  expect(tab.woken()).toEqual([{ type: "applai-code-fill", applicationId: 42, tabId: 7 }]);
  expect(tab.view.textContent).not.toContain("Rédaction en cours");
});

test("a rewrite refused, failed or unreached shows applAI's message, the page unchanged; a retry posts once more", async () => {
  const tab = setup({ rewrites: [
    { status: 409, body: { detail: "Application 42 is sent, not drafted." } },
    { status: 502, body: { detail: "Drafting found no fact to write answer 0." } },
    "unreachable",
  ] });
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  tab.remark("Parle de l'entrepôt de Lyon.");
  for (const said of ["Application 42 is sent, not drafted.", "Drafting found no fact to write answer 0.", "applAI ne répond pas"]) {
    tab.buttons("Ajuster")[0]?.click();
    await settle();
    expect(tab.view.textContent).toContain(said);
    expect(tab.field("why").value).toBe(WHY);
    expect(tab.woken()).toEqual([]);
  }

  tab.buttons("Ajuster")[0]?.click();
  await settle();
  expect(tab.posted).toHaveLength(4);
  expect(tab.woken()).toHaveLength(1);
});

test("a rewrite answered after the window changed tab draws nothing over the new tab's panel", async () => {
  let answered: (reply: { status: number; body: unknown }) => void = () => undefined;
  const tab = setup({ rewrites: [new Promise((resolve) => { answered = resolve; })] });
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  tab.remark("Parle de l'entrepôt de Lyon.");
  tab.buttons("Ajuster")[0]?.click();
  await settle();
  tab.chrome.tabs.query = async () => [{ id: 8, url: "chrome://newtab/" }];
  await openPanel(tab.view);
  answered({ status: 200, body: DRAFT });
  await settle();
  expect(tab.view.textContent).toContain("Aucune candidature d'applAI dans cet onglet.");
  expect(tab.view.textContent).not.toContain("Pourquoi Northwind ?");
});

test("a field typed in by hand: both texts shown, nothing posted; the page changes only after « Remplacer »", async () => {
  const tab = setup();
  await openPanel(tab.view);
  tab.field("why").value = "Ma propre réponse, tapée dans la page.";
  tab.pick("Pourquoi Northwind ?");
  tab.remark("Plus chaleureux.");
  tab.buttons("Ajuster")[0]?.click();
  await settle();

  expect(tab.view.textContent).toContain("Ma propre réponse, tapée dans la page.");
  expect(tab.view.textContent).toContain(WHY);
  expect([tab.posted, tab.woken()]).toEqual([[], []]);
  tab.buttons("Remplacer")[0]?.click();
  await settle();
  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 0, passage: WHY, text: "Plus chaleureux.", keep: false, only_passage: false }] }]);
  expect(tab.woken()).toEqual([{ type: "applai-code-fill", applicationId: 42, tabId: 7 }]);
});

test("the second paragraph selected: « Seulement ce passage » shows and « Réécrire toute la lettre » posts that passage alone; nothing selected, the whole text", async () => {
  const tab = setup();
  await openPanel(tab.view);
  tab.pick("Lettre de motivation");
  tab.remark("Plus chaleureux.");
  expect(tab.view.textContent).not.toContain("Seulement ce passage");
  tab.select(SECOND);
  expect(tab.view.textContent).toContain("Seulement ce passage");
  tab.buttons("Réécrire toute la lettre")[0]?.click();
  await settle();
  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 2, passage: SECOND, text: "Plus chaleureux.", keep: false, only_passage: true }] }]);
  expect(tab.woken()).toHaveLength(1);

  tab.remark("Plus court.");
  tab.buttons("Réécrire toute la lettre")[0]?.click();
  await settle();
  expect(tab.posted[1]).toEqual({ remarks: [{ answer_id: 2, passage: LETTER, text: "Plus court.", keep: false, only_passage: false }] });
});

test("a passage selected, then « Seulement ce passage » unticked: the whole text is adjusted", async () => {
  const tab = setup();
  await openPanel(tab.view);
  tab.pick("Lettre de motivation");
  tab.remark("Plus court.");
  tab.select(SECOND);
  const only = [...tab.view.querySelectorAll("label")].find((l) => l.textContent === "Seulement ce passage");
  (only?.querySelector("input") as HTMLInputElement).click();
  tab.buttons("Réécrire toute la lettre")[0]?.click();
  await settle();
  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 2, passage: LETTER, text: "Plus court.", keep: false, only_passage: false }] }]);
});

const THREE = `${"A".repeat(100)}\n\n${"B".repeat(100)}\n\n${"C".repeat(208)}`; // 412 characters, three paragraphs
const longer = (edited: string | null = null) => ({ ...DRAFT, answers: [{ ...DRAFT.answers[0], text: THREE, edited_text: edited }, ...DRAFT.answers.slice(1)] });

test("an answer of three paragraphs shows three paragraphs, its count, and whether the page shows it as it is", async () => {
  const tab = setup({ draft: longer() });
  await openPanel(tab.view);
  tab.field("why").value = THREE;
  tab.pick("Pourquoi Northwind ?");
  await settle();

  expect([...tab.view.querySelectorAll(".current p")].map((p) => p.textContent)).toEqual(THREE.split("\n\n"));
  expect(tab.view.textContent).toContain("412 caractères · 3 paragraphes");
  expect(tab.view.textContent).toContain("Identique à la page");
  tab.field("why").value = "Autre chose.";
  tab.pick("‹ Tout");
  await settle();
  tab.pick("Pourquoi Northwind ?");
  await settle();
  expect(tab.view.textContent).toContain("Modifiée dans la page");
  expect(tab.view.textContent).not.toContain("Identique à la page");
});

const clipboard = (writeText: (text: string) => Promise<void>) => vi.stubGlobal("navigator", { clipboard: { writeText } });
const icon = (tab: ReturnType<typeof setup>) => tab.view.querySelector<HTMLButtonElement>("button.copy")?.querySelector("svg")?.getAttribute("data-icon");

test("the copy button puts the text shown (the edited one first) in the clipboard, shows a check for 1.5 s, then the icon again", async () => {
  const written: string[] = [];
  clipboard(async (text) => { written.push(text); });
  const tab = setup({ draft: longer("Mon texte édité.") });
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  await settle();
  vi.useFakeTimers();
  const copy = tab.view.querySelector<HTMLButtonElement>("button.copy");
  expect([copy?.title, copy?.getAttribute("aria-label"), icon(tab)]).toEqual(["Copier", "Copier", "copy"]);
  copy?.click();
  await later(100);

  expect(written).toEqual(["Mon texte édité."]);
  expect(icon(tab)).toBe("check");
  await later(1500);
  expect(icon(tab)).toBe("copy");
});

test("a copy Chrome refuses says so and shows no check; a retry writes once more", async () => {
  const written: string[] = [];
  clipboard(async (text) => { written.push(text); if (written.length === 1) throw new DOMException("denied", "NotAllowedError"); });
  const tab = setup();
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  await settle();
  tab.view.querySelector<HTMLButtonElement>("button.copy")?.click();
  await settle();
  expect(tab.view.textContent).toContain("Chrome a refusé la copie");
  expect(icon(tab)).toBe("copy");

  tab.view.querySelector<HTMLButtonElement>("button.copy")?.click();
  await settle();
  expect(written).toEqual([WHY, WHY]);
  expect(icon(tab)).toBe("check");
  expect(tab.view.textContent).not.toContain("Chrome a refusé la copie");
});

test("« Plus court » posts one remark by that name on the whole text, on the passage selected, and posts nothing while Drafting runs", async () => {
  let answered: (reply: { status: number; body: unknown }) => void = () => {};
  const tab = setup({ rewrites: [new Promise((resolve) => { answered = resolve; })] });
  await openPanel(tab.view);
  tab.pick("Lettre de motivation");
  tab.remark("Un mot à moi.");
  const court = tab.buttons("Plus court")[0];
  court?.click();
  court?.click(); // a second click while Drafting runs posts nothing
  await settle();
  tab.buttons("Plus concret")[0]?.click();
  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 2, passage: LETTER, text: "Plus court", keep: false, only_passage: false }] }]);
  expect((tab.view.querySelector("textarea") as HTMLTextAreaElement).value).toBe("Un mot à moi.");
  answered({ status: 200, body: DRAFT });
  await settle();
  expect(tab.woken()).toHaveLength(1);

  tab.select(SECOND);
  tab.buttons("Moins formel")[0]?.click();
  await settle();
  expect(tab.posted[1]).toEqual({ remarks: [{ answer_id: 2, passage: SECOND, text: "Moins formel", keep: false, only_passage: true }] });
});

test("« Plus court » on a field typed in by hand shows both texts and posts nothing until « Remplacer »", async () => {
  const tab = setup();
  await openPanel(tab.view);
  tab.field("why").value = "Ma propre réponse, tapée dans la page.";
  tab.pick("Pourquoi Northwind ?");
  tab.buttons("Plus court")[0]?.click();
  await settle();
  expect(tab.view.textContent).toContain("Ma propre réponse, tapée dans la page.");
  expect([tab.posted, tab.woken()]).toEqual([[], []]);
  tab.buttons("Remplacer")[0]?.click();
  await settle();
  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 0, passage: WHY, text: "Plus court", keep: false, only_passage: false }] }]);
});

test("a quick remark refused shows applAI's message and posts again on a retry; the box keeps its text", async () => {
  const tab = setup({ rewrites: [{ status: 409, body: { detail: "Application 42 is sent, not drafted." } }] });
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  tab.remark("Un mot à moi.");
  tab.buttons("Plus concret")[0]?.click();
  await settle();
  expect(tab.view.textContent).toContain("Application 42 is sent, not drafted.");
  expect([tab.woken(), (tab.view.querySelector("textarea") as HTMLTextAreaElement).value]).toEqual([[], "Un mot à moi."]);
  tab.buttons("Plus concret")[0]?.click();
  await settle();
  expect(tab.posted).toHaveLength(2);
  expect(tab.woken()).toHaveLength(1);
});

test("« 3 variantes » asks with the box as instruction, shows three texts; « Choisir » on the second posts pick 1 and wakes the loop", async () => {
  const tab = setup();
  await openPanel(tab.view);
  tab.pick("Une réussite en équipe ?");
  tab.remark("Plus court.");
  tab.buttons("3 variantes")[0]?.click();
  await settle();

  expect(tab.asked).toEqual([["/api/applications/42/answers/1/variants", { instruction: "Plus court." }]]);
  expect([...tab.view.querySelectorAll(".variants .text")].map((t) => t.textContent)).toEqual(VARIANTS.map((v) => v.text));
  expect(tab.view.textContent).toContain("Un chiffre n'a pas de source.");
  tab.buttons("Choisir")[1]?.click();
  await settle();
  expect(tab.chosen).toEqual(["POST /api/applications/42/answers/1/variants/1"]);
  expect(tab.woken()).toEqual([{ type: "applai-code-fill", applicationId: 42, tabId: 7 }]);
  expect(tab.view.querySelectorAll(".variants")).toHaveLength(0);

  tab.pick("‹ Tout"); // an answer is shown alone: back to the overview, then another
  await settle();
  tab.pick("Pourquoi Northwind ?"); // an empty box asks with no instruction
  tab.remark("");
  tab.buttons("3 variantes")[0]?.click();
  await settle();
  expect(tab.asked[1]).toEqual(["/api/applications/42/answers/0/variants", {}]);
});

test("« Garder l'actuelle » closes the variants and posts nothing more", async () => {
  const tab = setup();
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  tab.buttons("3 variantes")[0]?.click();
  await settle();
  tab.buttons("Garder l'actuelle")[0]?.click();

  expect(tab.view.querySelectorAll(".variants")).toHaveLength(0);
  expect([tab.chosen, tab.posted, tab.woken()]).toEqual([[], [], []]);
});

test("variants refused, failed or unreached, or a pick refused: applAI's message shows, the answer and the page unchanged", async () => {
  const tab = setup({
    asks: [{ status: 409, body: { detail: "Application 42 is sent: texts closed." } }, { status: 502, body: { detail: "variant 1: no fact." } }, "unreachable"],
    picks: [{ status: 409, body: { detail: "Answer 0 has no variant 1: ask for them again." } }],
  });
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  for (const said of ["Application 42 is sent: texts closed.", "variant 1: no fact.", "applAI ne répond pas"]) {
    tab.buttons("3 variantes")[0]?.click();
    await settle();
    expect(tab.view.textContent).toContain(said);
    expect(tab.view.querySelectorAll(".variants")).toHaveLength(0);
  }
  tab.buttons("3 variantes")[0]?.click(); // a retry asks once more, and succeeds
  await settle();
  expect(tab.asked).toHaveLength(4);
  tab.buttons("Choisir")[1]?.click();
  await settle();
  expect(tab.view.textContent).toContain("Answer 0 has no variant 1");
  expect([tab.field("why").value, tab.woken()]).toEqual([WHY, []]);
});

test("a field typed in by hand: « Choisir » shows both texts and posts nothing until « Remplacer »", async () => {
  const tab = setup();
  await openPanel(tab.view);
  tab.field("why").value = "Ma propre réponse, tapée dans la page.";
  tab.pick("Pourquoi Northwind ?");
  tab.buttons("3 variantes")[0]?.click();
  await settle();
  tab.buttons("Choisir")[0]?.click();
  await settle();

  expect(tab.view.textContent).toContain("Ma propre réponse, tapée dans la page.");
  expect([tab.chosen, tab.woken()]).toEqual([[], []]);
  tab.buttons("Remplacer")[0]?.click();
  await settle();
  expect(tab.chosen).toEqual(["POST /api/applications/42/answers/0/variants/0"]);
  expect(tab.woken()).toHaveLength(1);
});

test("a CV and a letter in copilot's status: both listed by their file name, one button each; none yet: not ready", async () => {
  const tab = setup();
  await openPanel(tab.view);

  expect(fileNames(tab)).toEqual(FILES.map((f) => f.name));
  expect([...tab.view.querySelectorAll(".files .file")].map((file) => file.querySelectorAll(".file > button, a").length)).toEqual([1, 1]);

  const none = setup({ status: { ...STATUS, files: [] } });
  await openPanel(none.view);
  expect(none.view.querySelectorAll(".file")).toHaveLength(0);
  expect(none.view.textContent).toContain("Les fichiers ne sont pas encore prêts");
});

// Each file's line under its name, and its button.
const fileRows = (tab: ReturnType<typeof setup>) => [...tab.view.querySelectorAll(".files .file")].map((file) => [file.querySelector(".kind")?.textContent, file.querySelector(":scope > button")?.textContent]);
const holding = (input: HTMLInputElement | undefined, file: File) => Object.defineProperty(input, "files", { value: [file], configurable: true });

test("the overview shows the offer's card, and each file says whether the page holds it: « Aperçu » when it does, else « Joindre ici »", async () => {
  const tab = setup({ html: FILE_PAGE("CV", "Lettre jointe") });
  holding(attachables(tab)[0], new File(["cv"], "CV_Camille_Martin.pdf"));
  await openPanel(tab.view);
  await settle();

  expect(["title", "company", "tags"].map((name) => tab.view.querySelector(`.offer .${name}`)?.textContent)).toEqual(["Chargée de logistique", "Northwind", "Lyon · Hybride · CDI"]);
  expect(fileRows(tab)).toEqual([["CV · joint", "Aperçu"], ["Lettre · pas dans la page", "Joindre ici"]]);
  expect(tab.view.querySelector(".slots")).not.toBeNull(); // a file is left to attach, and two slots to pick from
  holding(attachables(tab)[1], new File(["letter"], "Lettre Northwind.pdf"));
  await focusing();
  expect(fileRows(tab)).toEqual([["CV · joint", "Aperçu"], ["Lettre · joint", "Aperçu"]]);
  expect(tab.view.querySelector(".slots")).toBeNull();
});

test("a slot holding another file whose name ends like the CV's: the CV is not said joined", async () => {
  const tab = setup({ html: FILE_PAGE("CV") });
  holding(attachables(tab)[0], new File(["cv"], "Mon_CV_Camille_Martin.pdf"));
  await openPanel(tab.view);
  await settle();
  expect(fileRows(tab)[0]).toEqual(["CV · pas dans la page", "Joindre ici"]);
});

test("a CV replaced goes in the slot that holds it, not in the one picked for the letter", async () => {
  const tab = setup({ html: FILE_PAGE("CV", "Lettre jointe") });
  const old = new File(["old"], "CV_Camille_Martin.pdf");
  holding(attachables(tab)[0], old);
  await openPanel(tab.view);
  await settle();
  tab.pick("Lettre jointe"); // the slot picked for the letter
  tab.pick("Aperçu");
  await settle();
  tab.pick("Joindre ici");
  await settle();
  await settle();
  expect([attachables(tab)[0]?.files?.[0] === old, names(attachables(tab)[1])]).toEqual([false, []]);
});

test("a page with no file slot: what the fill attached is said joined, the CV the site keeps its own of is not; an unread page says neither", async () => {
  const files = [{ ...FILES[0], attached: false }, FILES[1]];
  const tab = setup({ status: { ...STATUS, files } });
  await openPanel(tab.view);
  await settle();
  expect(fileRows(tab)).toEqual([["CV · non joint, le site garde le sien", "Joindre ici"], ["Lettre · joint", "Aperçu"]]);

  const filling = setup({ status: { ...STATUS, state: "answers_checked" } }); // planned, not attached yet
  await openPanel(filling.view);
  await settle();
  expect(fileRows(filling)).toEqual([["CV · aucun emplacement dans la page", "Joindre ici"], ["Lettre · aucun emplacement dans la page", "Joindre ici"]]);

  const unread = setup();
  unread.chrome.scripting.executeScript.mockRejectedValue(new Error("Cannot access"));
  await openPanel(unread.view);
  await settle();
  expect(fileRows(unread)).toEqual([["CV", "Joindre ici"], ["Lettre", "Joindre ici"]]);
});

test("a tab that is no copilot tab: the panel says so and lists nothing", async () => {
  const none = "Aucune candidature d'applAI dans cet onglet.";
  const said: [unknown, string][] = [[null, none], [{ ...STATUS, language: null }, none], [{ ...STATUS, state: "sent" }, "Candidature envoyée."]];
  for (const [status, sentence] of said) {
    const tab = setup({ status, lock: null });
    await openPanel(tab.view);

    expect(tab.view.textContent).toBe(sentence);
    expect(tab.view.querySelectorAll("button, .file")).toHaveLength(0);
    expect(tab.fetch.mock.calls.some(([url]) => url.includes("/draft"))).toBe(false);
  }
});

test("markField finds a field by its label, as readForm names it, and gives what it shows", () => {
  const page = document.implementation.createHTMLDocument("Northwind");
  page.body.innerHTML = '<label>Motivation * <textarea name="m">Bonjour</textarea></label><input aria-label="Ville" value="Lyon">';

  expect(markField(page, "Motivation", false)).toEqual({ value: "Bonjour" });
  expect(markField(page, "Ville", false)).toEqual({ value: "Lyon" });
  expect(markField(page, "Salaire", true)).toBeNull();
});

test("« Joindre ici » on the CV, one file slot in the page: it holds CV_Camille_Martin.pdf, nothing clicked, submitted or woken", async () => {
  const tab = setup({ html: FILE_PAGE("CV") });
  await openPanel(tab.view);
  joindre(tab, 0);
  await settle();

  expect(names(attachables(tab)[0])).toEqual(["CV_Camille_Martin.pdf"]);
  expect([tab.clicked, tab.submitted, tab.woken().map((m) => (m as { type: string }).type)]).toEqual([[], [], ["applai-attach"]]);
});

test("« Joindre ici » with several slots: none picked attaches nothing and says so; the one picked alone gets the file", async () => {
  const tab = setup({ html: FILE_PAGE("CV", "Lettre jointe") });
  await openPanel(tab.view);
  joindre(tab, 0);
  await settle();
  expect(tab.view.textContent).toContain("Choisis un emplacement");
  expect(attachables(tab).map(names)).toEqual([[], []]);

  tab.pick("Lettre jointe");
  await settle();
  expect(attachables(tab)[1]?.style.outline).not.toBe("");
  expect(attachables(tab)[0]?.style.outline).toBe("");
  joindre(tab, 0);
  await settle();
  expect(attachables(tab).map(names)).toEqual([[], ["CV_Camille_Martin.pdf"]]);
});

test("« Joindre ici » on the screen of a CV the page holds, other bytes: the new file replaces it in its slot, and the screen says so", async () => {
  const tab = setup({ html: FILE_PAGE("CV", "Lettre jointe") });
  const old = new File(["old"], "CV_Camille_Martin.pdf", { type: "application/pdf" });
  holding(attachables(tab)[0], old);
  await openPanel(tab.view);
  await settle();
  tab.pick("Aperçu");
  await settle();
  tab.pick("Joindre ici");
  await settle();
  await settle();

  expect(tab.view.textContent).toContain("Joint.");
  expect(names(attachables(tab)[1])).toEqual([]);

  expect(attachables(tab)[0]?.files?.[0]).not.toBe(old);
  expect(attachables(tab)[0]?.files?.[0]?.size).toBe(4); // "%PDF"
});

test("« Joindre ici » on a file applAI does not serve: « fichier indisponible », the slot as it was; a page with no file slot says so", async () => {
  const tab = setup({ html: FILE_PAGE("CV") });
  const old = new File(["old"], "Ancien.pdf");
  Object.defineProperty(attachables(tab)[0], "files", { value: [old], configurable: true });
  await openPanel(tab.view);
  joindre(tab, 1); // the letter
  await settle();
  expect(tab.view.textContent).toContain("fichier indisponible");
  expect(attachables(tab)[0]?.files?.[0]).toBe(old);

  const none = setup({ status: { ...STATUS, files: [{ ...FILES[0], attached: false }] } });
  await openPanel(none.view);
  joindre(none, 0);
  await settle();
  expect(none.view.textContent).toContain("Aucun emplacement");
});

test("« Joindre ici » in a tab another application holds, or with an agent working: refused, the slot as it was", async () => {
  for (const lock of [{ ...LOCK, applicationId: 43 }, { ...LOCK, working: true }, null]) {
    const tab = setup({ html: FILE_PAGE("CV"), lock });
    await openPanel(tab.view);
    joindre(tab, 0);
    await settle();
    expect(names(attachables(tab)[0])).toEqual([]);
    expect(tab.view.querySelector(".file .note")?.textContent).toMatch(/Pas maintenant/);
  }
});

test("markSlot outlines the file input at a read index of readForm, groups counted once, and nothing else", () => {
  const page = document.implementation.createHTMLDocument("Northwind");
  page.body.innerHTML = `<form><input type="radio" name="p" value="a"><input type="radio" name="p" value="b">
    <input type="text" name="t"><input type="file" name="cv"><input type="file" name="lettre"></form>`;
  const [cv, lettre] = [...page.querySelectorAll<HTMLInputElement>('input[type="file"]')];

  expect(markSlot(page, 3, true)).toBe(true); // radios 0, text 1, cv 2, lettre 3
  expect([cv?.style.outline, lettre?.style.outline === ""]).toEqual(["", false]);
  expect(markSlot(page, 1, true)).toBe(false); // a text field is no slot
  expect(lettre?.style.outline).toBe(""); // and the earlier outline is put back
});

const EARLY = { ...STATUS, state: "form_captured", files: [], filled: null }; // the click: nothing is ready yet
const fileNames = (tab: ReturnType<typeof setup>) => [...tab.view.querySelectorAll(".files .file .name")].map((n) => n.textContent);
const labels = (tab: ReturnType<typeof setup>) => [...tab.view.querySelectorAll(".answers > li > button")].map((b) => b.textContent);

test("a panel opened before the CV exists shows it once the status lists it, then the answers as they come, with no reopen", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  let status: unknown = EARLY, draft: unknown = { ...DRAFT, answers: [] };
  const tab = setup({ status: () => status, draft: () => draft });
  await openPanel(tab.view);
  expect(fileNames(tab)).toEqual([]);
  expect(labels(tab)).toEqual([]);

  status = { ...EARLY, files: FILES.slice(0, 1) }; // the CV, before the answers
  await later(2000);
  expect(fileNames(tab)).toEqual(["CV_Camille_Martin.pdf"]);
  expect(labels(tab)).toEqual([]);

  draft = DRAFT;
  status = { ...STATUS, files: FILES.slice(0, 1) };
  await later(2000);
  expect(fileNames(tab)).toEqual(["CV_Camille_Martin.pdf"]);
  expect(labels(tab)).toEqual(["Pourquoi Northwind ?", "Une réussite en équipe ?", "Lettre de motivation"]);
});

test("a status with cv_error shows that error where the files were not ready; the answers still show", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  let status: unknown = EARLY;
  const tab = setup({ status: () => status });
  await openPanel(tab.view);
  expect(tab.view.textContent).toContain("Les fichiers ne sont pas encore prêts");

  status = { ...EARLY, cv_error: "agent cv_tailoring failed: AgentError" };
  await later(2000);
  expect(tab.view.textContent).toContain("agent cv_tailoring failed: AgentError");
  expect(tab.view.textContent).not.toContain("Les fichiers ne sont pas encore prêts");
  expect(labels(tab)).toHaveLength(3);
});

test("the panel stops reading the status once the files and answers are all there, or the application is sent or dropped", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const done = setup();
  await openPanel(done.view);
  await later(10_000);
  expect(done.statusReads).toHaveLength(1);

  for (const ended of ["sent", "dropped"]) {
    let status: unknown = EARLY;
    const tab = setup({ status: () => status });
    await openPanel(tab.view);
    status = { ...STATUS, state: ended };
    await later(2000);
    const reads = tab.statusReads.length;
    await later(10_000);
    expect(tab.statusReads).toHaveLength(reads);
  }
});

test("an applAI that does not answer a read keeps the panel as it was, and the next read goes on; a panel opened again takes over", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  let status: unknown = EARLY;
  const tab = setup({ status: () => status });
  await openPanel(tab.view);

  status = "unreachable";
  await later(2000);
  expect(tab.view.textContent).toContain("Les fichiers ne sont pas encore prêts");
  status = STATUS;
  await later(2000);
  expect(fileNames(tab)).toHaveLength(2);

  status = EARLY;
  const again = setup({ status: () => status });
  await openPanel(again.view);
  await openPanel(again.view);
  const reads = again.statusReads.length;
  await later(2000);
  expect(again.statusReads.length - reads).toBe(1); // one loop, not two
});

test("an answer rewritten while the panel reads the draft is not put back by that older read", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const rewritten = { ...DRAFT, answers: DRAFT.answers.map((a) => (a.id === 0 ? { ...a, text: "Texte ajusté." } : a)) };
  let release: (draft: unknown) => void = () => {};
  const held = new Promise((resolve) => { release = resolve; });
  let reads = 0;
  const tab = setup({ status: () => EARLY, draft: () => (++reads === 2 ? held : DRAFT), rewrites: [{ status: 200, body: rewritten }] });
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  tab.remark("Plus court");
  await later(2000); // the panel's read of the draft is on its way
  tab.buttons("Ajuster")[0]?.click();
  await later(0);
  expect(tab.view.querySelector(".current")?.textContent).toBe("Texte ajusté.");
  release(DRAFT); // the older read arrives
  await later(0);
  expect(tab.view.querySelector(".current")?.textContent).toBe("Texte ajusté.");
});

// The overview: what the page shows, read in the page itself (readForm with values).
const FIVE = `<form>
  <label for="a">Prénom</label><input id="a" value="Camille">
  <label for="b">Nom</label><input id="b" value="Martin">
  <label for="c">Ville</label><input id="c" value="Lyon">
  <label for="d">Téléphone *</label><input id="d" required>
  <label for="e">Site web</label><input id="e">
  <button type="submit">Envoyer</button></form>`;
const rows = (tab: ReturnType<typeof setup>) => [...tab.view.querySelectorAll(".answers > li")].map((li) => li.textContent);
const focusing = async () => { window.dispatchEvent(new Event("focus")); await settle(); };

test("the overview counts what the page shows and lists the required field left empty; a click outlines it", async () => {
  const tab = setup({ html: FIVE });
  await openPanel(tab.view);
  await settle();

  expect(tab.view.querySelector(".count")?.textContent).toBe("3 champs remplis · 1 pour toi");
  const left = [...tab.view.querySelectorAll(".todo button")];
  expect(left.map((b) => b.textContent)).toEqual(["Téléphone"]);
  (left[0] as HTMLButtonElement).click();
  await settle();
  expect(tab.page.getElementById("d")?.style.outline).not.toBe("");
  expect(tab.page.getElementById("e")?.style.outline).toBe("");
});

test("the panel taking the focus reads the page again: the field filled drops out; a failed read shows no count, the next one the count", async () => {
  const tab = setup({ html: FIVE });
  await openPanel(tab.view);
  await settle();
  (tab.page.getElementById("d") as HTMLInputElement).value = "0600 00 00 00";
  await focusing();
  expect(tab.view.querySelector(".count")?.textContent).toBe("4 champs remplis");
  expect(tab.view.querySelector(".todo")).toBeNull();

  const run = tab.chrome.scripting.executeScript.getMockImplementation()!;
  tab.chrome.scripting.executeScript.mockRejectedValue(new Error("Cannot access"));
  await focusing();
  expect(tab.view.querySelector(".count")).toBeNull(); // not the stale count
  tab.chrome.scripting.executeScript.mockImplementation(run);
  await focusing();
  expect(tab.view.querySelector(".count")?.textContent).toBe("4 champs remplis");
});

test("two reads overlap: the older one, answered last, does not put its page back", async () => {
  const tab = setup({ html: FIVE });
  await openPanel(tab.view);
  await settle();
  const run = tab.chrome.scripting.executeScript.getMockImplementation()!;
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  let reads = 0;
  tab.chrome.scripting.executeScript.mockImplementation(async (call) => {
    const read = await run(call);
    if (call.func.name === "readForm" && reads++ === 0) await held; // the first read waits with its old page
    return read;
  });
  window.dispatchEvent(new Event("focus"));
  await settle();
  (tab.page.getElementById("d") as HTMLInputElement).value = "0600 00 00 00";
  await focusing();
  release();
  await settle();

  expect(tab.view.querySelector(".count")?.textContent).toBe("4 champs remplis");
});

test("each answer is a row, said in the page, modified in the page or not in the page; the letter has its own", async () => {
  const tab = setup();
  tab.field("team").value = "Autre texte.";
  tab.field("letter").value = "";
  await openPanel(tab.view);
  await settle();

  expect(rows(tab)).toEqual(["Pourquoi Northwind ?Dans la page", "Une réussite en équipe ?Modifiée dans la page", "Lettre de motivationPas dans la page"]);
  expect([...tab.view.querySelectorAll("h2")].map((h) => h.textContent)).toEqual(["Réponses", "Lettre", "Fichiers"]); // the title is on the CV's screen
});

test("a click on a row shows that answer alone, « Ajuster » works there, « ‹ Tout » shows the overview read again", async () => {
  const tab = setup();
  await openPanel(tab.view);
  await settle();
  tab.pick("Pourquoi Northwind ?");
  await settle();

  expect(tab.view.querySelector(".answers")).toBeNull();
  expect(tab.view.textContent).not.toContain("Une réussite en équipe ?");
  tab.remark("Plus court");
  tab.buttons("Ajuster")[0]?.click();
  await settle();
  expect(tab.posted).toHaveLength(1);

  tab.field("why").value = "Un autre texte.";
  tab.buttons("‹ Tout")[0]?.click();
  await settle();
  expect(rows(tab)[0]).toBe("Pourquoi Northwind ?Modifiée dans la page");
});

test("on a page Chrome does not script, the overview lists the answers and the files, and no count", async () => {
  const tab = setup({ html: FIVE });
  tab.chrome.scripting.executeScript.mockRejectedValue(new Error("Cannot access"));
  await openPanel(tab.view);
  await settle();

  expect(tab.view.querySelector(".count")).toBeNull();
  expect(rows(tab)).toEqual(["Pourquoi Northwind ?", "Une réussite en équipe ?", "Lettre de motivation"]);
  expect(fileNames(tab)).toEqual(["CV_Camille_Martin.pdf", "Lettre Northwind.pdf"]);
});

test("markSlot with any outlines the field at that index, whatever its type", () => {
  const page = document.implementation.createHTMLDocument("Northwind");
  page.body.innerHTML = `<form><input type="text" name="t"><input type="file" name="cv"></form>`;
  const [text] = [...page.querySelectorAll<HTMLInputElement>('input[type="text"]')];

  expect(markSlot(page, 0, true, true)).toBe(true);
  expect(text?.style.outline).not.toBe("");
});

// The preview: a file's PDF inside the panel, in place of the screen's content.
const frame = (tab: ReturnType<typeof setup>) => tab.view.querySelector("iframe");
const LETTER_URL = `${APPLAI}/api/applications/42/files/cover_letter`;
const FIT = "#toolbar=0&navpanes=0&view=FitH";

test("« Aperçu » on the letter's screen shows its PDF in place of the paragraphs; « Paragraphes » and « Ajuster » bring them back, the remark kept", async () => {
  const tab = setup({ letters: ["ok"] });
  await openPanel(tab.view);
  tab.pick("Lettre de motivation");
  tab.remark("Plus chaleureuse");
  tab.side("Aperçu");
  await settle();

  expect(frame(tab)?.getAttribute("src")).toBe(LETTER_URL + FIT);
  const open = tab.view.querySelector<HTMLAnchorElement>("a[target=_blank]");
  expect([open?.textContent, open?.href]).toEqual(["Ouvrir le PDF", LETTER_URL]);
  expect(tab.view.textContent).not.toContain(SECOND);
  const shown = frame(tab);
  await focusing(); // the page is read again: the frame keeps its place, or it would load again
  expect(frame(tab)).toBe(shown);
  tab.pick("Ajuster");

  expect(frame(tab)).toBeNull();
  expect(tab.view.textContent).toContain(SECOND);
  expect((tab.view.querySelector("textarea") as HTMLTextAreaElement).value).toBe("Plus chaleureuse");
  expect([tab.clicked, tab.submitted]).toEqual([[], []]);
});

test("each file joined has « Aperçu », which opens its screen on its PDF; no file yet, no preview", async () => {
  const tab = setup({ letters: ["ok"] });
  await openPanel(tab.view);
  await settle();
  expect(tab.buttons("Aperçu")).toHaveLength(2);
  tab.buttons("Aperçu")[0]?.click();
  await settle();

  expect(frame(tab)?.getAttribute("src")).toBe(`${APPLAI}/api/applications/42/files/cv${FIT}`);
  expect(tab.view.querySelector(".answers")).toBeNull();
  tab.pick("‹ Tout");
  await settle();
  expect([tab.view.querySelector(".answers"), frame(tab)].map((node) => node !== null)).toEqual([true, false]);
  tab.buttons("Aperçu")[1]?.click();
  await settle();
  expect([tab.view.querySelector("h2")?.textContent, frame(tab)?.getAttribute("src")]).toEqual(["Lettre de motivation", LETTER_URL + FIT]);
  tab.pick("‹ Tout");
  await settle();
  tab.pick("Lettre de motivation"); // the letter's own row opens it on its paragraphs
  expect([frame(tab), tab.view.querySelectorAll(".card").length]).toEqual([null, 3]);

  const none = setup({ status: { ...STATUS, files: [] } });
  await openPanel(none.view);
  await settle();
  none.pick("Lettre de motivation");
  expect([none.view.querySelector(".seg"), frame(none)]).toEqual([null, null]);
  none.pick("‹ Tout");
  await settle();
  expect([none.view.textContent?.includes("Les fichiers ne sont pas encore prêts."), none.buttons("Aperçu"), frame(none)]).toEqual([true, [], null]);
});

test("a file applAI no longer serves says « Fichier indisponible », a down applAI says so; neither shows a frame, and a retry loads it", async () => {
  const tab = setup({ letters: ["gone", "unreachable", "ok"] });
  await openPanel(tab.view);
  tab.pick("Lettre de motivation");
  for (const said of ["Fichier indisponible", "applAI ne répond pas"]) {
    tab.side("Aperçu");
    await settle();
    expect(tab.view.textContent).toContain(said);
    expect(frame(tab)).toBeNull();
    tab.side("Paragraphes");
    await settle();
  }

  tab.side("Aperçu");
  await settle();
  expect(frame(tab)?.getAttribute("src")).toBe(LETTER_URL + FIT);
});
