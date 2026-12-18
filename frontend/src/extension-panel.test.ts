// The applAI extension's side panel (extension/panel.js) beside a fictional Northwind copilot tab:
// fake tabs run its page function on a page of their own, a fake applAI answers its routes.
import { afterEach, expect, test, vi } from "vitest";

import { markField, openPanel } from "../../extension/panel.js";

const APPLAI = "http://127.0.0.1:8000"; // applai serve's address

const PAGE = `
  <form>
    <label for="why">Pourquoi Northwind ?</label><textarea id="why"></textarea>
    <label for="team">Une réussite en équipe ?</label><textarea id="team"></textarea>
    <label for="letter">Lettre de motivation</label><textarea id="letter"></textarea>
    <button type="submit">Envoyer</button>
  </form>`;
const WHY = "La logistique de Northwind m'intéresse.";
const TEAM = "J'ai livré un entrepôt avec cinq collègues.";
const SECOND = "Je souhaite rejoindre Northwind.";
const LETTER = `Madame, Monsieur,\n\n${SECOND}\n\nCordialement.`;
const variant = (text: string, warnings: string[] = []) => ({ text, sentences: [], warnings });
const VARIANTS = [variant("Une version courte."), variant("Une version chaleureuse.", ["Un chiffre n'a pas de source."]), variant("Une version précise.")];
const answer = (id: number, kind: string, label: string, text: string) =>
  ({ id, kind, field_index: id, label, text, edited_text: null, sentences: [], status: "accepted" });
const DRAFT = {
  application_id: 42, title: "Chargée de logistique", company: "Northwind", state: "filled",
  answers: [answer(0, "question", "Pourquoi Northwind ?", WHY), answer(1, "question", "Une réussite en équipe ?", TEAM),
    answer(2, "cover_letter", "Lettre de motivation", LETTER)],
};
const FILES = [
  { slot: "cv", name: "CV Camille Martin.pdf", url: "/api/applications/42/files/cv", warning: null, attached: true },
  { slot: "cover_letter", name: "Lettre Northwind.pdf", url: "/api/applications/42/files/cover_letter", warning: null, attached: true },
];
const STATUS = { application_id: 42, state: "filled", language: "fr", photo: "auto", files: FILES };

type Reply = { status: number; body: unknown } | Promise<{ status: number; body: unknown }> | "unreachable";

// A fictional copilot tab (7) and applAI: each rewrite takes the next reply.
function setup({ status = STATUS as unknown, rewrites = [] as Reply[], asks = [] as Reply[], picks = [] as Reply[] } = {}) {
  const page = document.implementation.createHTMLDocument("Northwind");
  page.body.innerHTML = PAGE;
  const field = (id: string) => page.getElementById(id) as HTMLTextAreaElement;
  [field("why").value, field("team").value, field("letter").value] = [WHY, TEAM, LETTER];
  const posted: unknown[] = [];
  const asked: unknown[] = [], chosen: string[] = []; // the variants asked (path, body), the picks posted (path)
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.replace(APPLAI, "");
    let reply: Reply = { status: 404, body: { detail: "no such route" } };
    if (path.startsWith("/api/browser/copilot?")) reply = { status: status ? 200 : 404, body: status ?? { detail: "Aucune candidature." } };
    if (path === "/api/applications/42/draft") reply = { status: 200, body: DRAFT };
    if (path === "/api/applications/42/rewrite") {
      posted.push(JSON.parse(String(init?.body)));
      reply = rewrites.shift() ?? { status: 200, body: DRAFT };
    }
    if (/^\/api\/applications\/42\/answers\/\d+\/variants$/.test(path)) {
      asked.push([path, JSON.parse(String(init?.body))]);
      reply = asks.shift() ?? { status: 200, body: VARIANTS };
    }
    if (/^\/api\/applications\/42\/answers\/\d+\/variants\/\d+$/.test(path)) {
      chosen.push(`${init?.method} ${path}`);
      reply = picks.shift() ?? { status: 200, body: DRAFT };
    }
    if (reply === "unreachable") throw new TypeError("Failed to fetch");
    const { status: code, body } = await reply;
    return new Response(JSON.stringify(body), { status: code });
  });
  const chrome = {
    runtime: { getManifest: () => ({ version: "0.4.27" }), sendMessage: vi.fn<(message: unknown) => Promise<void>>(async () => undefined) },
    tabs: { query: async () => [{ id: 7, url: "https://jobs.example.org/northwind/apply" }] },
    storage: { session: { get: async () => ({}) } },
    scripting: {
      executeScript: vi.fn(async ({ func, args }: { func: (...a: unknown[]) => unknown; args: unknown[] }) =>
        [{ result: await func(page, ...args.slice(1)) }]),
    },
  };
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("chrome", chrome);
  document.body.innerHTML = '<div id="view"></div>';
  const view = document.getElementById("view") as HTMLElement;
  const buttons = (text: string) => [...view.querySelectorAll("button")].filter((b) => b.textContent === text);
  const pick = (label: string) => buttons(label)[0]?.click();
  const remark = (text: string) => {
    const box = view.querySelector("textarea") as HTMLTextAreaElement;
    box.value = text;
  };
  const woken = () => chrome.runtime.sendMessage.mock.calls.map(([message]) => message);
  const select = (text: string) => { // the candidate drags the mouse over a passage of the text shown
    const node = (view.querySelector(".current") as HTMLElement).firstChild as Text;
    const range = document.createRange();
    range.setStart(node, node.data.indexOf(text));
    range.setEnd(node, node.data.indexOf(text) + text.length);
    getSelection()?.removeAllRanges();
    getSelection()?.addRange(range);
    document.dispatchEvent(new Event("selectionchange"));
  };
  return { view, page, field, posted, asked, chosen, fetch, chrome, buttons, pick, remark, woken, select };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

afterEach(() => {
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
  expect(tab.view.textContent).toContain("n'est pas un onglet copilot");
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

test("the second paragraph selected: « Seulement ce passage » shows and « Ajuster » posts that passage alone; nothing selected, the whole text", async () => {
  const tab = setup();
  await openPanel(tab.view);
  tab.pick("Lettre de motivation");
  tab.remark("Plus chaleureux.");
  expect(tab.view.textContent).not.toContain("Seulement ce passage");
  tab.select(SECOND);
  expect(tab.view.textContent).toContain("Seulement ce passage");
  tab.buttons("Ajuster")[0]?.click();
  await settle();
  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 2, passage: SECOND, text: "Plus chaleureux.", keep: false, only_passage: true }] }]);
  expect(tab.woken()).toHaveLength(1);

  tab.remark("Plus court.");
  tab.buttons("Ajuster")[0]?.click();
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
  tab.buttons("Ajuster")[0]?.click();
  await settle();
  expect(tab.posted).toEqual([{ remarks: [{ answer_id: 2, passage: LETTER, text: "Plus court.", keep: false, only_passage: false }] }]);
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

test("a CV and a letter in copilot's status: both listed by their file name, each link serving it in a new tab; none yet: not ready", async () => {
  const tab = setup();
  await openPanel(tab.view);

  const links = [...tab.view.querySelectorAll(".files .file")].map((file) => {
    const link = file.querySelector("a") as HTMLAnchorElement;
    return [file.querySelector(".name")?.textContent, link.getAttribute("href"), link.target];
  });
  expect(links).toEqual(FILES.map((f) => [f.name, APPLAI + f.url, "_blank"]));

  const none = setup({ status: { ...STATUS, files: [] } });
  await openPanel(none.view);
  expect(none.view.querySelectorAll(".file")).toHaveLength(0);
  expect(none.view.textContent).toContain("Les fichiers ne sont pas encore prêts");
});

test("a tab that is no copilot tab: the panel says so and lists nothing", async () => {
  for (const status of [null, { ...STATUS, language: null }, { ...STATUS, state: "sent" }]) {
    const tab = setup({ status });
    await openPanel(tab.view);

    expect(tab.view.textContent).toContain("n'est pas un onglet copilot");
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
