// The side panel's « Nouvelle réponse » (extension/panel/question.js) beside a fictional Northwind
// copilot tab: the menu's click on a box of the page (background/menu.js), then the panel.
import { afterEach, expect, test, vi } from "vitest";

// @ts-expect-error menu.js has no .d.ts, as code_fill.js
import { addMenu, menuClicked } from "../../extension/background/menu.js";
import { onAsk, onKept, openPanel } from "../../extension/panel.js";
import { markSlot } from "../../extension/panel/page.js";
import { readForm } from "../../extension/forms.js";
import { answer, DRAFT, setup, settle, STATUS } from "./tests/extension-panel-fakes";

afterEach(() => {
  vi.unstubAllGlobals();
});

const QUESTIONS = `<form>
  <label for="name">Nom</label><input id="name" name="name" value="Martin">
  <p>Pourquoi nous ?</p><textarea id="q1" name="question_111"></textarea>
  <p>What would you improve first?</p><textarea id="q2" name="question_222"></textarea>
  <div id="rich" contenteditable="true" tabindex="0"></div>
  <label for="cv">CV</label><input type="file" id="cv" name="cv">
  <button type="submit">Envoyer</button></form>`;
const labels = (tab: ReturnType<typeof setup>) => [...tab.view.querySelectorAll(".answers > li > button")].map((b) => b.textContent);
const IMPROVE = "What would you improve first?";
const ASKED = { ...DRAFT, answers: [...DRAFT.answers, answer(3, "question", IMPROVE, "Le suivi des délais de livraison.")] };
const UNLISTED = "applAI ne lit pas cette case : écris ta réponse dans la page.";
const rightClick = async (tab: ReturnType<typeof setup>, id: string, selectionText?: string) => {
  // Chrome's right click focuses the box; a document with no window keeps no focus of its own.
  Object.defineProperty(tab.page, "activeElement", { value: tab.page.getElementById(id), configurable: true });
  menuClicked({ menuItemId: "applai-question", editable: true, ...(selectionText ? { selectionText } : {}) }, { id: 7, windowId: 1 }, tab.chrome);
  await settle();
};
const opened = async (tab: ReturnType<typeof setup>) => {
  await openPanel(tab.view);
  for (let n = 0; n < 3; n++) await settle();
};
const boxes = (tab: ReturnType<typeof setup>) => [...tab.view.querySelectorAll("textarea")];
const write = async (tab: ReturnType<typeof setup>, question: string, instruction = "") => {
  const [asked, more] = boxes(tab) as HTMLTextAreaElement[];
  [asked!.value, more!.value] = [question, instruction];
  tab.buttons("Rédiger et remplir")[0]?.click();
  await settle();
};

test("the menu's click on the second box, its question selected, opens the panel on « Nouvelle réponse », that question in its box", async () => {
  const tab = setup({ html: QUESTIONS });
  addMenu(tab.chrome);
  await settle();
  expect(tab.chrome.contextMenus.create).toHaveBeenCalledWith({ id: "applai-question", title: "applAI : rédiger la réponse", contexts: ["editable"] });

  await rightClick(tab, "q2", IMPROVE);
  expect(tab.chrome.sidePanel.open).toHaveBeenCalledWith({ tabId: 7 });
  await opened(tab);
  expect(tab.view.querySelector("h2")?.textContent).toBe("Nouvelle réponse");
  expect(boxes(tab)[0]?.value).toBe(IMPROVE);
  expect([tab.questioned, tab.woken()]).toEqual([[], []]);
});

test("with nothing selected, the question's box holds the field's label as readForm gives it", async () => {
  const tab = setup({ html: QUESTIONS });
  await rightClick(tab, "q2");
  await opened(tab);

  expect(boxes(tab)[0]?.value).toBe("question_222");
});

test("« Rédiger et remplir » posts the field's index and the question as corrected, shows Drafting runs, wakes the loop; the overview lists the answer", async () => {
  let answered: (reply: { status: number; body: unknown }) => void = () => {};
  const tab = setup({ html: QUESTIONS, questions: [new Promise((resolve) => { answered = resolve; })] });
  await rightClick(tab, "q2", "What would you improve");
  await opened(tab);
  await write(tab, `  ${IMPROVE}  `, "Cite le suivi des délais.");

  expect(tab.questioned).toEqual([{ field: 2, label: IMPROVE, instruction: "Cite le suivi des délais." }]);
  expect(tab.view.textContent).toContain("Rédaction en cours");
  expect(tab.woken()).toEqual([]);
  answered({ status: 200, body: ASKED });
  await settle();
  await settle();
  expect(tab.woken()).toEqual([{ type: "applai-code-fill", applicationId: 42, tabId: 7 }]);
  expect(labels(tab)).toContain(IMPROVE);
  expect(tab.view.textContent).not.toContain("Nouvelle réponse");
});

test("an empty question says « Écris la question » and posts nothing", async () => {
  const tab = setup({ html: QUESTIONS });
  await rightClick(tab, "q2");
  await opened(tab);
  await write(tab, "   ");

  expect(tab.view.textContent).toContain("Écris la question");
  expect([tab.questioned, tab.woken()]).toEqual([[], []]);
});

test("applAI refusing (409, 422) or failing (502) shows its message, the page unchanged; a second click while Drafting runs posts nothing", async () => {
  let answered: (reply: { status: number; body: unknown }) => void = () => {};
  const tab = setup({ html: QUESTIONS, questions: [
    { status: 409, body: { detail: "Drafting runs on application 42." } },
    { status: 422, body: { detail: "Field 2 is no text field of the page." } },
    { status: 502, body: { detail: "Drafting found no fact to answer it." } },
    new Promise((resolve) => { answered = resolve; }),
  ] });
  await rightClick(tab, "q2", IMPROVE);
  await opened(tab);
  for (const said of ["Drafting runs on application 42.", "Field 2 is no text field of the page.", "Drafting found no fact to answer it."]) {
    await write(tab, IMPROVE);
    await settle();
    expect(tab.view.textContent).toContain(said);
    expect(tab.view.textContent).toContain("Nouvelle réponse");
    expect([(tab.page.getElementById("q2") as HTMLTextAreaElement).value, tab.woken()]).toEqual(["", []]);
  }

  const rediger = tab.buttons("Rédiger et remplir")[0];
  rediger?.click();
  rediger?.click(); // Drafting runs: posted once
  await settle();
  expect(tab.questioned).toHaveLength(4);
  answered({ status: 200, body: ASKED });
  await settle();
  await settle();
  expect(tab.woken()).toHaveLength(1);
});

test("a tab that is no copilot tab, a box the read does not list, a file field: the panel says why and posts nothing", async () => {
  const none = setup({ html: QUESTIONS, status: null });
  await rightClick(none, "q2", IMPROVE);
  await opened(none);
  expect(none.view.textContent).toContain("Aucune candidature d'applAI dans cet onglet.");

  const rich = setup({ html: QUESTIONS });
  await rightClick(rich, "rich", IMPROVE);
  await opened(rich);
  expect(rich.view.textContent).toContain(UNLISTED);
  expect(rich.buttons("Rédiger et remplir")).toHaveLength(0);

  const file = setup({ html: QUESTIONS });
  await rightClick(file, "cv");
  await opened(file);
  expect(file.view.textContent).toContain("champ de fichier");
  expect(file.buttons("Rédiger et remplir")).toHaveLength(0);
  expect([none.questioned, rich.questioned, file.questioned]).toEqual([[], [], []]);
});

test("the panel already open on the tab: the menu's click shows « Nouvelle réponse »; the panel opened again shows the overview", async () => {
  const tab = setup({ html: QUESTIONS });
  tab.chrome.storage.onChanged.addListener(onAsk(tab.view));
  await opened(tab);
  expect(tab.view.textContent).not.toContain("Nouvelle réponse");

  await rightClick(tab, "q1");
  for (let n = 0; n < 4; n++) await settle();
  expect(boxes(tab)[0]?.value).toBe("question_111");
  await opened(tab); // the window's tab shown again: the ask was taken once
  expect(tab.view.textContent).not.toContain("Nouvelle réponse");
  expect(tab.view.textContent).toContain("Réponses");
});

const OFFER = "https://jobs.example.org/northwind";
const NORTHWIND = { title: DRAFT.title, company: DRAFT.company };

test("the menu's ask on a copilot tab with no kept offer stays on « Nouvelle réponse » when the panel keeps the offer itself", async () => {
  const tab = setup({ html: QUESTIONS, route: (path) => {
    if (path === `/api/browser/copilot?${new URLSearchParams({ url: `${OFFER}/apply` })}`) return { status: 404, body: { detail: "Aucune candidature." } };
    if (path === "/api/browser/locks/42") return { status: 200, body: { status: "set", tab_id: 7 } };
    if (path === "/api/applications/42/review") return { status: 200, body: { ...NORTHWIND, url: OFFER, state: "answers_checked", fill_again: false, fill_error: null } };
    return undefined;
  } });
  tab.chrome.storage.onChanged.addListener(onKept(tab.view));
  await rightClick(tab, "q2", IMPROVE);
  await opened(tab);
  for (let n = 0; n < 12; n++) await settle();

  expect(tab.session["copilot-tab:7"]).toMatchObject({ url: OFFER }); // the panel's own write
  expect(tab.view.querySelector("h2")?.textContent).toBe("Nouvelle réponse");
  expect(boxes(tab)[0]?.value).toBe(IMPROVE);
  expect(tab.fetch.mock.calls.filter(([url]) => url.endsWith("/draft"))).toHaveLength(1); // opened once
});

test("the menu's ask made before the window records the tab's application is shown once it does", async () => {
  let status: unknown = null;
  const tab = setup({ html: QUESTIONS, lock: null, status: () => status });
  tab.chrome.storage.onChanged.addListener(onKept(tab.view));
  await rightClick(tab, "q2", IMPROVE);
  await opened(tab);
  expect(tab.view.textContent).toContain("Aucune candidature d'applAI dans cet onglet.");

  status = STATUS;
  await tab.chrome.storage.session.set({ "copilot-tab:7": { url: OFFER, card: NORTHWIND } }); // as the window keeps it
  for (let n = 0; n < 12; n++) await settle();
  expect(tab.view.querySelector("h2")?.textContent).toBe("Nouvelle réponse");
  expect(boxes(tab)[0]?.value).toBe(IMPROVE);
});

test("the box's index is readForm's when two Workday blocks share a checkbox name", async () => {
  const block = (n: number) => `<div data-automation-id="formField-b${n}"><label><input type="checkbox" name="current">Oui</label>
    <label><input type="checkbox" name="current">Non</label></div>`;
  const tab = setup({ html: `<form>${block(1)}${block(2)}<label for="q">Why?</label><textarea id="q"></textarea></form>` });
  Object.defineProperty(tab.page, "activeElement", { value: tab.page.getElementById("q"), configurable: true });

  const fields = await readForm(tab.page, false, false);
  expect(markSlot(tab.page, null, false, true)).toBe(fields.findIndex((f) => f.label === "Why?"));
});

test("the box's index is readForm's when a Workday search list, which has no role, comes before it", async () => {
  const tab = setup({ html: `<form><input data-uxi-widget-type="selectinput" type="button" name="skills">
    <label for="q">Why?</label><textarea id="q"></textarea></form>` });
  Object.defineProperty(tab.page, "activeElement", { value: tab.page.getElementById("q"), configurable: true });

  const fields = await readForm(tab.page, false, false);
  expect(markSlot(tab.page, null, false, true)).toBe(fields.findIndex((f) => f.label === "Why?"));
});

test("the new answer's row finds its field by the field's own label, and « Ajuster » keeps what the candidate typed there", async () => {
  const added = { ...answer(3, "question", IMPROVE, "Le suivi des délais de livraison."), field_label: "question_222" };
  const tab = setup({ html: QUESTIONS, questions: [{ status: 200, body: { ...DRAFT, answers: [...DRAFT.answers, added] } }] });
  const box = tab.page.getElementById("q2") as HTMLTextAreaElement;
  await rightClick(tab, "q2", IMPROVE);
  await opened(tab);
  box.value = added.text; // as the code-fill loop puts it
  await write(tab, IMPROVE);
  for (let n = 0; n < 3; n++) await settle();
  expect(tab.view.querySelector(".answers li:last-child .note")?.textContent).toBe("Dans la page");

  box.value = "Ma propre phrase.";
  tab.pick(IMPROVE);
  await settle();
  tab.remark("Plus court");
  tab.buttons("Ajuster")[0]?.click();
  await settle();
  expect(tab.buttons("Remplacer")).toHaveLength(1);
  expect(tab.posted).toEqual([]);
});

test("two boxes under one label: the second's answer is read, outlined and kept from its own box, not the first's", async () => {
  const PLACE = "Votre réponse";
  const own = (id: number, label: string, text: string, nth: number) => ({ ...answer(id, "question", label, text), field_label: PLACE, field_nth: nth });
  const [first, second] = [own(0, PLACE, "Pour vos entrepôts.", 0), own(1, IMPROVE, "Le suivi des délais de livraison.", 1)];
  // The hidden box is none of readForm's fields: it does not count.
  const html = `<form><textarea placeholder="${PLACE}" hidden></textarea>
    <textarea id="q1" placeholder="${PLACE}"></textarea><textarea id="q2" placeholder="${PLACE}"></textarea></form>`;
  const tab = setup({ html, draft: { ...DRAFT, answers: [first] }, questions: [{ status: 200, body: { ...DRAFT, answers: [first, second] } }] });
  const [q1, q2] = ["q1", "q2"].map((id) => tab.page.getElementById(id) as HTMLTextAreaElement) as [HTMLTextAreaElement, HTMLTextAreaElement];
  await rightClick(tab, "q2", IMPROVE);
  await opened(tab);
  [q1.value, q2.value] = [first.text, second.text]; // as the code-fill loop puts them
  await write(tab, IMPROVE);
  for (let n = 0; n < 3; n++) await settle();
  expect(tab.questioned).toEqual([{ field: 1, label: IMPROVE }]);
  expect([...tab.view.querySelectorAll(".answers .note")].map((n) => n.textContent)).toEqual(["Dans la page", "Dans la page"]);

  q2.value = "Ma propre phrase.";
  tab.pick(IMPROVE);
  await settle();
  expect([q1.style.outline, q2.style.outline === ""]).toEqual(["", false]);
  tab.remark("Plus court");
  tab.buttons("Ajuster")[0]?.click();
  await settle();
  expect(tab.view.textContent).toContain("Ma propre phrase.");
  expect(tab.buttons("Remplacer")).toHaveLength(1);
  expect(tab.posted).toEqual([]);
});

test("a failure after « ‹ Tout » during Drafting brings « Nouvelle réponse » back with its message", async () => {
  let answered: (reply: { status: number; body: unknown }) => void = () => {};
  const tab = setup({ html: QUESTIONS, questions: [new Promise((resolve) => { answered = resolve; })] });
  await rightClick(tab, "q2", IMPROVE);
  await opened(tab);
  await write(tab, IMPROVE);
  tab.buttons("‹ Tout")[0]?.click();
  await settle();
  expect(tab.view.textContent).not.toContain("Nouvelle réponse");

  answered({ status: 502, body: { detail: "Drafting found no fact to answer it." } });
  await settle();
  await settle();
  expect(tab.view.textContent).toContain("Drafting found no fact to answer it.");
  expect(boxes(tab)[0]?.value).toBe(IMPROVE);
  expect(tab.woken()).toEqual([]);
  await write(tab, IMPROVE); // the retry posts again, once
  expect(tab.questioned).toHaveLength(2);
});
