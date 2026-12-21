// The applAI extension's side panel (extension/panel.js) beside a fictional Northwind copilot tab:
// fake tabs run its page function on a page of their own, a fake applAI answers its routes.
import { afterEach, expect, test, vi } from "vitest";

// @ts-expect-error code_fill.js has no .d.ts: the extension's modules are capped (tests/test_structure.py)
import { attachFile } from "../../extension/code_fill.js";
// @ts-expect-error menu.js has no .d.ts, as code_fill.js
import { addMenu, menuClicked } from "../../extension/background/menu.js";
import { onAsk, openPanel } from "../../extension/panel.js";
import { markField, markSlot } from "../../extension/panel/page.js";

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
const TITLE = "Chargée de logistique"; // the CV's tailored title line
const STATUS = { application_id: 42, state: "filled", language: "fr", photo: "auto", files: FILES, filled: 2, failed: null, cv_error: null, cv_title_line: TITLE };

const FILE_PAGE = (...labels: string[]) => `<form>${labels.map((label, n) => `<label for="f${n}">${label}</label><input type="file" id="f${n}">`).join("")}
  <button type="submit">Envoyer</button></form>`;
const LOCK = { applicationId: 42, reads: false, copilot: true, allowedHosts: ["jobs.example.org"] }; // as the worker keeps it

type Reply = { status: number; body: unknown } | Promise<{ status: number; body: unknown }> | "unreachable";

// A fictional copilot tab (7) and applAI: each rewrite takes the next reply.
function setup({ status = STATUS as unknown, draft = DRAFT as unknown, rewrites = [] as Reply[], asks = [] as Reply[], picks = [] as Reply[], titles = [] as Reply[], questions = [] as Reply[], html = PAGE, lock = LOCK as unknown } = {}) {
  const page = document.implementation.createHTMLDocument("Northwind");
  page.body.innerHTML = html;
  const field = (id: string) => page.getElementById(id) as HTMLTextAreaElement;
  if (field("why")) [field("why").value, field("team").value, field("letter").value] = [WHY, TEAM, LETTER];
  const known = { tabs: { 7: lock } }; // the worker's locks
  const clicked: string[] = [], submitted: string[] = []; // what the page's own handlers saw
  page.addEventListener("click", (event) => clicked.push((event.target as HTMLElement).textContent ?? ""), true);
  page.addEventListener("submit", () => submitted.push("submit"), true);
  const posted: unknown[] = [];
  const asked: unknown[] = [], chosen: string[] = []; // the variants asked (path, body), the picks posted (path)
  const statusReads: string[] = [], titled: unknown[] = []; // the title's posts: (path, body)
  const questioned: unknown[] = []; // the questions' posts
  const session: Record<string, unknown> = {}; // chrome.storage.session, its listeners told of each set
  const listeners: ((changes: Record<string, { newValue?: unknown }>, area: string) => void)[] = [];
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.replace(APPLAI, "");
    if (path === "/api/applications/42/files/cv") { // applAI serves the CV, and not the letter
      return new Response(new Uint8Array([37, 80, 68, 70]), { headers: { "Content-Type": "application/pdf", "Content-Disposition": 'inline; filename="CV_Camille_Martin.pdf"' } });
    }
    let reply: Reply = { status: 404, body: { detail: "no such route" } };
    if (path.startsWith("/api/browser/copilot?")) {
      statusReads.push(path);
      const now = typeof status === "function" ? status() : status; // a function: applAI's status as it is now
      reply = now === "unreachable" ? "unreachable" : { status: now ? 200 : 404, body: now ?? { detail: "Aucune candidature." } };
    }
    if (path === "/api/applications/42/draft") reply = Promise.resolve(typeof draft === "function" ? draft() : draft).then((body) => ({ status: 200, body }));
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
    if (path.startsWith("/api/applications/42/cv/headline")) {
      titled.push([path, init?.body === undefined ? null : JSON.parse(String(init.body))]);
      reply = titles.shift() ?? (path.endsWith("/keep") ? { status: 204, body: null } : { status: 200, body: DRAFT });
    }
    if (path === "/api/applications/42/questions") {
      questioned.push(JSON.parse(String(init?.body)));
      reply = questions.shift() ?? { status: 200, body: ASKED };
    }
    if (reply === "unreachable") throw new TypeError("Failed to fetch");
    const { status: code, body } = await reply;
    return new Response(code === 204 ? null : JSON.stringify(body), { status: code });
  });
  const chrome = {
    runtime: {
      getManifest: () => ({ version: "0.4.27" }),
      // the worker's answer to « Joindre ici » (code_fill.js)
      sendMessage: vi.fn(async (message: { type: string; applicationId: number; tabId: number; slot: string; index: number; label: string }) =>
        message.type === "applai-attach"
          ? attachFile(message.applicationId, message.tabId, message.slot, message.index, message.label, fetch, chrome, known)
          : undefined),
    },
    tabs: {
      query: async () => [{ id: 7, url: "https://jobs.example.org/northwind/apply" }],
      get: async (id: number) => (id === 7 ? { id, url: "https://jobs.example.org/northwind/apply" } : Promise.reject(new Error("No tab"))),
    },
    storage: {
      session: {
        get: async (key: string) => (key in session ? { [key]: session[key] } : {}),
        set: async (items: Record<string, unknown>) => {
          Object.assign(session, items);
          const changes = Object.fromEntries(Object.entries(items).map(([key, newValue]) => [key, { newValue }]));
          listeners.forEach((listen) => listen(changes, "session"));
        },
        remove: async (key: string) => { delete session[key]; },
      },
      onChanged: { addListener: (listen: (typeof listeners)[number]) => listeners.push(listen) },
    },
    contextMenus: { removeAll: vi.fn(async () => {}), create: vi.fn() },
    sidePanel: { open: vi.fn(async () => {}) },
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
    const node = [...view.querySelectorAll(".current p")].find((p) => p.textContent?.includes(text))?.firstChild as Text;
    const range = document.createRange();
    range.setStart(node, node.data.indexOf(text));
    range.setEnd(node, node.data.indexOf(text) + text.length);
    getSelection()?.removeAllRanges();
    getSelection()?.addRange(range);
    document.dispatchEvent(new Event("selectionchange"));
  };
  return { view, page, field, statusReads, clicked, submitted, posted, asked, chosen, titled, questioned, fetch, chrome, buttons, pick, remark, woken, select };
}

const attachables = (tab: ReturnType<typeof setup>) => [...tab.page.querySelectorAll<HTMLInputElement>('input[type="file"]')];
const names = (input: HTMLInputElement | undefined) => [...(input?.files ?? [])].map((f) => f.name);
const joindre = (tab: ReturnType<typeof setup>, n = 0) => tab.view.querySelectorAll<HTMLButtonElement>(".file button")[n]?.click();

const later = (ms: number) => vi.advanceTimersByTimeAsync(ms); // with fake timers: the panel's next read

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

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
  tab.buttons("Plus personnel")[0]?.click();
  await settle();
  expect(tab.posted[1]).toEqual({ remarks: [{ answer_id: 2, passage: SECOND, text: "Plus personnel", keep: false, only_passage: true }] });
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

test("« Joindre ici » on a slot holding a CV of the same name, other bytes: the new file replaces it", async () => {
  const tab = setup({ html: FILE_PAGE("CV") });
  const old = new File(["old"], "CV_Camille_Martin.pdf", { type: "application/pdf" });
  Object.defineProperty(attachables(tab)[0], "files", { value: [old], configurable: true });
  await openPanel(tab.view);
  joindre(tab, 0);
  await settle();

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

  const none = setup();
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
  expect(fileNames(tab)).toEqual(["CV Camille Martin.pdf"]);
  expect(labels(tab)).toEqual([]);

  draft = DRAFT;
  status = { ...STATUS, files: FILES.slice(0, 1) };
  await later(2000);
  expect(fileNames(tab)).toEqual(["CV Camille Martin.pdf"]);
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

const titleBox = (tab: ReturnType<typeof setup>) => tab.view.querySelector<HTMLInputElement>("input.title");
const typeTitle = (tab: ReturnType<typeof setup>, text: string) => {
  const box = titleBox(tab) as HTMLInputElement;
  box.value = text;
  box.dispatchEvent(new Event("input"));
};
const attaches = (tab: ReturnType<typeof setup>) => tab.woken().filter((m) => (m as { type: string }).type === "applai-attach").length;
const REFUSED = { status: 409, body: { detail: "The headline holds a contract word." } };
const UNRENDERED = { status: 409, body: { detail: "The CV could not be rendered: cv_over_one_page" } };

test("the CV's title line from copilot's status shows in its box, followed till typed in; none in the status, no title", async () => {
  vi.useFakeTimers();
  let status: unknown = { ...STATUS, filled: null, cv_title_line: "Responsable logistique" }; // the source's line
  const tab = setup({ status: () => status });
  await openPanel(tab.view);
  expect(tab.view.textContent).toContain("Titre du CV");
  expect(titleBox(tab)?.value).toBe("Responsable logistique");

  status = { ...STATUS, filled: null }; // CV tailoring ended
  await later(2000);
  expect(titleBox(tab)?.value).toBe(TITLE);
  typeTitle(tab, "Chargée des flux");
  status = { ...STATUS, filled: null, cv_title_line: "Autre" };
  await later(2000);
  expect(titleBox(tab)?.value).toBe("Chargée des flux");

  const none = setup({ status: { ...STATUS, cv_title_line: null } });
  await openPanel(none.view);
  expect([none.view.textContent?.includes("Titre du CV"), titleBox(none)]).toEqual([false, null]);
});

test("« Modifier » posts the text typed; applAI renders the CV again and the panel attaches it to the CV slot, once", async () => {
  const tab = setup({ html: FILE_PAGE("CV") });
  await openPanel(tab.view);
  await settle();
  typeTitle(tab, "  Chargée des flux ");
  tab.pick("Modifier");
  await settle();
  await settle();

  expect(tab.titled).toEqual([["/api/applications/42/cv/headline", { text: "Chargée des flux" }]]);
  expect(tab.view.textContent).toContain("Titre modifié");
  expect(names(attachables(tab)[0])).toEqual(["CV_Camille_Martin.pdf"]);
  expect([attaches(tab), tab.clicked, tab.submitted]).toEqual([1, [], []]);
});

test("a title refused by a rule shows applAI's reason; nothing is attached and the box keeps the text", async () => {
  const tab = setup({ html: FILE_PAGE("CV"), titles: [REFUSED] });
  await openPanel(tab.view);
  typeTitle(tab, "Stage - Chargée de logistique");
  tab.pick("Modifier");
  await settle();

  expect(tab.view.textContent).toContain("The headline holds a contract word.");
  expect([names(attachables(tab)[0]), attaches(tab)]).toEqual([[], 0]);
  expect(titleBox(tab)?.value).toBe("Stage - Chargée de logistique");
});

test("a render that fails shows the failure, attaches nothing; the same edit again posts once more and attaches once", async () => {
  const tab = setup({ html: FILE_PAGE("CV"), titles: [UNRENDERED, "unreachable"] });
  await openPanel(tab.view);
  typeTitle(tab, "Chargée des flux");
  tab.pick("Modifier");
  await settle();
  expect(tab.view.textContent).toContain("cv_over_one_page");
  tab.pick("Modifier");
  await settle();
  expect(tab.view.textContent).toContain("applAI ne répond pas : le titre n'a pas changé.");
  expect(attaches(tab)).toBe(0);

  tab.pick("Modifier");
  await settle();
  await settle();
  expect(tab.titled).toHaveLength(3);
  expect([names(attachables(tab)[0]), attaches(tab)]).toEqual([["CV_Camille_Martin.pdf"], 1]);
});

test("« Garder » posts the keep once, a second click while applAI answers posts nothing; nothing is attached", async () => {
  let answer: (reply: { status: number; body: unknown }) => void = () => {};
  const kept = new Promise<{ status: number; body: unknown }>((resolve) => { answer = resolve; });
  const tab = setup({ html: FILE_PAGE("CV"), titles: [kept] });
  await openPanel(tab.view);
  tab.pick("Garder");
  tab.pick("Garder"); // still answering: no button, nothing posted
  answer({ status: 204, body: null });
  await settle();

  expect(tab.titled).toEqual([["/api/applications/42/cv/headline/keep", null]]);
  expect(tab.view.textContent).toContain("Titre gardé.");
  expect(attaches(tab)).toBe(0);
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
  expect([...tab.view.querySelectorAll("h2")].map((h) => h.textContent)).toEqual(["Réponses", "Lettre", "Titre du CV", "Fichiers transmis"]);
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
  expect(fileNames(tab)).toEqual(["CV Camille Martin.pdf", "Lettre Northwind.pdf"]);
});

// « Nouvelle réponse »: the menu's click on a box of the page (background/menu.js), then the panel.
const QUESTIONS = `<form>
  <label for="name">Nom</label><input id="name" name="name" value="Martin">
  <p>Pourquoi nous ?</p><textarea id="q1" name="question_111"></textarea>
  <p>What would you improve first?</p><textarea id="q2" name="question_222"></textarea>
  <div id="rich" contenteditable="true" tabindex="0"></div>
  <label for="cv">CV</label><input type="file" id="cv" name="cv">
  <button type="submit">Envoyer</button></form>`;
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
  expect(none.view.textContent).toContain("n'est pas un onglet copilot");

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

test("markSlot with any outlines the field at that index, whatever its type", () => {
  const page = document.implementation.createHTMLDocument("Northwind");
  page.body.innerHTML = `<form><input type="text" name="t"><input type="file" name="cv"></form>`;
  const [text] = [...page.querySelectorAll<HTMLInputElement>('input[type="text"]')];

  expect(markSlot(page, 0, true, true)).toBe(true);
  expect(text?.style.outline).not.toBe("");
});
