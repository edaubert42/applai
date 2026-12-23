// The side panel's paragraph cards (extension/panel/answers.js): a letter of three paragraphs at
// Northwind, a fake applAI that answers its draft and its rewrite.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";

const APPLAI = "http://127.0.0.1:8000";
const [FIRST, SECOND, THIRD] = ["Madame, Monsieur,", "Je souhaite rejoindre Northwind.", "Cordialement."];
const LETTER = `${FIRST}\n\n${SECOND}\n\n${THIRD}`;
const NEW_LETTER = "Bonjour,\n\nJe rejoins Northwind avec plaisir.\n\nBien cordialement.";
const letter = (text: string) => ({ id: 2, kind: "cover_letter", field_index: 2, label: "Lettre de motivation", text, edited_text: null, sentences: [], status: "accepted" });
const draft = (text: string) => ({ application_id: 42, title: "Chargée de logistique", company: "Northwind", state: "filled", answers: [letter(text)] });
const STATUS = { application_id: 42, state: "filled", language: "fr", photo: "auto", files: [], filled: 1, failed: null, cv_error: null, cv_title_line: null };

type Reply = { status: number; body: unknown } | Promise<{ status: number; body: unknown }> | "unreachable";

function setup(rewrites: Reply[] = [], typed = LETTER) {
  const page = document.implementation.createHTMLDocument("Northwind");
  page.body.innerHTML = '<form><label for="letter">Lettre de motivation</label><textarea id="letter"></textarea></form>';
  const field = page.getElementById("letter") as HTMLTextAreaElement;
  field.value = typed;
  const posted: unknown[] = [];
  const server = { text: LETTER, status: STATUS as unknown }; // what applAI reads out
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.replace(APPLAI, "");
    let reply: Reply = { status: 404, body: { detail: "no such route" } };
    if (path.startsWith("/api/browser/copilot?")) reply = { status: 200, body: server.status };
    if (path === "/api/applications/42/draft") reply = { status: 200, body: draft(server.text) };
    if (path === "/api/applications/42/rewrite") {
      posted.push(JSON.parse(String(init?.body)));
      reply = rewrites.shift() ?? { status: 200, body: draft(NEW_LETTER) };
    }
    if (reply === "unreachable") throw new TypeError("Failed to fetch");
    const { status, body } = await reply;
    return new Response(JSON.stringify(body), { status });
  });
  const chrome = {
    runtime: { getManifest: () => ({ version: "0.4.52" }), sendMessage: vi.fn(async () => undefined) },
    tabs: { query: async () => [{ id: 7, url: "https://jobs.example.org/northwind/apply" }] },
    storage: { session: { get: async () => ({}) }, local: { get: async () => ({}) } },
    scripting: { executeScript: vi.fn(async ({ func, args }: { func: (...a: unknown[]) => unknown; args: unknown[] }) => [{ result: await func(page, ...args.slice(1)) }]) },
  };
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("chrome", chrome);
  document.body.innerHTML = '<div id="view"></div>';
  const view = document.getElementById("view") as HTMLElement;
  const buttons = (text: string) => [...view.querySelectorAll("button")].filter((b) => b.textContent === text);
  const cards = () => [...view.querySelectorAll<HTMLElement>(".card")];
  const tick = (n: number) => (cards()[n]?.querySelector('input[type="checkbox"]') as HTMLInputElement).click();
  const note = (n: number, text: string) => { (cards()[n]?.querySelector("textarea") as HTMLTextAreaElement).value = text; };
  const whole = (text: string) => { (view.querySelector('textarea[aria-label="Retour sur toute la lettre (facultatif)"]') as HTMLTextAreaElement).value = text; };
  const click = async (text: string) => { buttons(text)[0]?.click(); await new Promise((resolve) => setTimeout(resolve, 0)); };
  const woken = () => chrome.runtime.sendMessage.mock.calls.length;
  return { view, posted, server, buttons, cards, tick, note, whole, click, woken };
}

const opened = async (tab: ReturnType<typeof setup>) => {
  await openPanel(tab.view);
  tab.buttons("Lettre de motivation")[0]?.click();
  await new Promise((resolve) => setTimeout(resolve, 0));
};

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("a ticked card is marked for its highlighted border", async () => {
  const tab = setup();
  await opened(tab);
  tab.tick(1);
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(tab.cards().map((card) => card.classList.contains("ticked"))).toEqual([false, true, false]);
});

test("a selection across two paragraphs is that passage, without the cards' « § n » labels", async () => {
  const tab = setup();
  await opened(tab);
  const [first, second] = tab.cards().map((card) => card.querySelector("p")?.firstChild);
  const range = document.createRange();
  range.setStart(first as Node, 8);
  range.setEnd(second as Node, 12);
  getSelection()?.removeAllRanges();
  getSelection()?.addRange(range);
  document.dispatchEvent(new Event("selectionchange"));
  tab.whole("Plus direct.");
  await tab.click("Réécrire toute la lettre");

  const passage = LETTER.slice(8, LETTER.indexOf(SECOND) + 12).trim();
  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 2, passage, text: "Plus direct.", keep: false, only_passage: true }] }]);
});

test("a refreshed draft with the same text keeps the ticks and remarks; with another text it drops them", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const tab = setup();
  const later = (ms: number) => vi.advanceTimersByTimeAsync(ms);
  tab.server.status = { ...STATUS, state: "form_captured", filled: null }; // not all ready: the panel reads again
  await openPanel(tab.view);
  tab.buttons("Lettre de motivation")[0]?.click();
  await later(0);
  tab.tick(1);
  tab.note(1, "Plus direct.");
  await later(2000);
  expect(tab.buttons("Réécrire § 2")).toHaveLength(1);

  tab.server.text = `${SECOND}\n\n${THIRD}`;
  await later(2000);
  expect(tab.cards()).toHaveLength(2);
  expect(tab.view.querySelectorAll(".card textarea")).toHaveLength(0);
  expect(tab.buttons("Réécrire toute la lettre")).toHaveLength(1);
  tab.tick(1);
  await later(0);
  expect((tab.cards()[1]?.querySelector("textarea") as HTMLTextAreaElement).value).toBe("");
});

test("a letter of three paragraphs shows three cards; ticking the second and the third names the button", async () => {
  const tab = setup();
  await opened(tab);

  expect(tab.cards().map((card) => card.querySelector("p")?.textContent)).toEqual([FIRST, SECOND, THIRD]);
  expect(tab.buttons("Réécrire toute la lettre")).toHaveLength(1);
  tab.tick(1);
  tab.tick(2);
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(tab.buttons("Réécrire § 2 et § 3")).toHaveLength(1);
  expect(tab.cards().map((card) => card.querySelector("textarea") !== null)).toEqual([false, true, true]);
});

test("a remark on each ticked paragraph and none on the whole: one post, two remarks only_passage, their passages; keep as ticked", async () => {
  const tab = setup();
  await opened(tab);
  tab.tick(1);
  tab.tick(2);
  tab.note(1, "Plus direct.");
  tab.note(2, "Moins formel.");
  (tab.view.querySelector(".keep input") as HTMLInputElement).click();
  await tab.click("Réécrire § 2 et § 3");

  expect(tab.posted).toEqual([{ remarks: [
    { answer_id: 2, passage: SECOND, text: "Plus direct.", keep: true, only_passage: true },
    { answer_id: 2, passage: THIRD, text: "Moins formel.", keep: true, only_passage: true },
  ] }]);
  expect(tab.woken()).toBe(1);
});

test("a remark on the whole too: one post, the remarks with only_passage false, and the instruction", async () => {
  const tab = setup();
  await opened(tab);
  tab.tick(1);
  tab.note(1, "Plus direct.");
  tab.whole("Ton plus chaleureux partout.");
  await tab.click("Réécrire § 2");

  expect(tab.posted).toEqual([{
    remarks: [{ answer_id: 2, passage: SECOND, text: "Plus direct.", keep: false, only_passage: false }],
    instruction: "Ton plus chaleureux partout.",
  }]);
});

test("the remark on the whole alone, no card ticked: one remark on the whole text, as today", async () => {
  const tab = setup();
  await opened(tab);
  tab.whole("Ton plus chaleureux.");
  await tab.click("Réécrire toute la lettre");

  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 2, passage: LETTER, text: "Ton plus chaleureux.", keep: false, only_passage: false }] }]);
});

test("a ticked paragraph with an empty box names it, and nothing is posted; no card ticked and no remark says what to write", async () => {
  const tab = setup();
  await opened(tab);
  tab.tick(1);
  tab.tick(2);
  tab.note(2, "Moins formel.");
  await tab.click("Réécrire § 2 et § 3");
  expect(tab.view.textContent).toContain("Écris ce que tu veux changer au § 2");

  tab.tick(1);
  tab.tick(2);
  await tab.click("Réécrire toute la lettre");
  expect(tab.view.textContent).toContain("Écris ce que tu veux changer");
  expect(tab.view.textContent).not.toContain("au § 2");
  expect([tab.posted, tab.woken()]).toEqual([[], 0]);
});

test("a rewrite refused or unreached shows applAI's message, the ticks and remarks kept; a retry posts once more", async () => {
  const tab = setup([{ status: 502, body: { detail: "Drafting found no fact for § 2." } }, "unreachable"]);
  await opened(tab);
  tab.tick(1);
  tab.note(1, "Plus direct.");
  for (const said of ["Drafting found no fact for § 2.", "applAI ne répond pas"]) {
    await tab.click("Réécrire § 2");
    expect(tab.view.textContent).toContain(said);
    expect(tab.buttons("Réécrire § 2")).toHaveLength(1);
    expect((tab.cards()[1]?.querySelector("textarea") as HTMLTextAreaElement).value).toBe("Plus direct.");
    expect(tab.woken()).toBe(0);
  }
  await tab.click("Réécrire § 2");
  expect(tab.posted).toHaveLength(3);
  expect(tab.woken()).toBe(1);
});

test("a second click while Drafting runs posts nothing; once rewritten the cards show the new text, unticked, and the loop is woken", async () => {
  let answered: (reply: { status: number; body: unknown }) => void = () => undefined;
  const tab = setup([new Promise((resolve) => { answered = resolve; })]);
  await opened(tab);
  tab.tick(1);
  tab.note(1, "Plus direct.");
  const button = tab.buttons("Réécrire § 2")[0];
  button?.click();
  button?.click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(tab.view.textContent).toContain("Rédaction en cours");
  expect(tab.posted).toHaveLength(1);

  answered({ status: 200, body: draft(NEW_LETTER) });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(tab.cards().map((card) => card.querySelector("p")?.textContent)).toEqual(["Bonjour,", "Je rejoins Northwind avec plaisir.", "Bien cordialement."]);
  expect(tab.view.querySelectorAll('.card input[type="checkbox"]:checked')).toHaveLength(0);
  expect(tab.view.querySelectorAll(".card textarea")).toHaveLength(0);
  expect(tab.woken()).toBe(1);
});

test("a field typed in by hand: nothing is posted until « Remplacer », then the ticked remarks go", async () => {
  const tab = setup([], "Ma propre lettre.");
  await opened(tab);
  tab.tick(1);
  tab.note(1, "Plus direct.");
  await tab.click("Réécrire § 2");
  expect(tab.view.textContent).toContain("Ma propre lettre.");
  expect(tab.posted).toEqual([]);

  await tab.click("Remplacer");
  expect(tab.posted).toHaveLength(1);
});
