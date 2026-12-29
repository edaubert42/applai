// A fictional Northwind copilot tab beside the extension's side panel (extension/panel.js), for
// its tests: fake tabs run its page functions on a page of their own, a fake applAI answers its
// routes, a fake storage tells its listeners of each set.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { vi } from "vitest";

// @ts-expect-error code_fill.js has no .d.ts: the extension's modules are capped (tests/test_structure.py)
import { attachFile } from "../../../extension/code_fill.js";

export const APPLAI = "http://127.0.0.1:8000"; // applai serve's address

export const PAGE = `
  <form>
    <label for="why">Pourquoi Northwind ?</label><textarea id="why"></textarea>
    <label for="team">Une réussite en équipe ?</label><textarea id="team"></textarea>
    <label for="letter">Lettre de motivation</label><textarea id="letter"></textarea>
    <button type="submit">Envoyer</button>
  </form>`;
export const WHY = "La logistique de Northwind m'intéresse.";
export const TEAM = "J'ai livré un entrepôt avec cinq collègues.";
export const SECOND = "Je souhaite rejoindre Northwind.";
export const LETTER = `Madame, Monsieur,\n\n${SECOND}\n\nCordialement.`;
export const variant = (text: string, warnings: string[] = []) => ({ text, sentences: [], warnings });
export const VARIANTS = [variant("Une version courte."), variant("Une version chaleureuse.", ["Un chiffre n'a pas de source."]), variant("Une version précise.")];
export const answer = (id: number, kind: string, label: string, text: string) =>
  ({ id, kind, field_index: id, label, text, edited_text: null, sentences: [], status: "accepted" });
export const DRAFT = {
  application_id: 42, title: "Chargée de logistique", company: "Northwind", state: "filled", cv_warning: null, cv_changes: [],
  answers: [answer(0, "question", "Pourquoi Northwind ?", WHY), answer(1, "question", "Une réussite en équipe ?", TEAM),
    answer(2, "cover_letter", "Lettre de motivation", LETTER)],
};
export const FILES = [
  { slot: "cv", name: "CV_Camille_Martin.pdf", url: "/api/applications/42/files/cv", warning: null, attached: true },
  { slot: "cover_letter", name: "Lettre Northwind.pdf", url: "/api/applications/42/files/cover_letter", warning: null, attached: true },
];
export const TITLE = "Chargée de logistique"; // the CV's tailored title line
export const INTRO = "Six ans de logistique, dont trois à piloter un entrepôt."; // its intro
export const STATUS = { application_id: 42, state: "filled", language: "fr", photo: "auto", files: FILES, filled: 2, failed: null, location: "Lyon", work_mode: "hybrid", contract: "CDI", cv_error: null, cv_title_line: TITLE, cv_intro: INTRO };

export const FILE_PAGE = (...labels: string[]) => `<form>${labels.map((label, n) => `<label for="f${n}">${label}</label><input type="file" id="f${n}">`).join("")}
  <button type="submit">Envoyer</button></form>`;
export const LOCK = { applicationId: 42, reads: false, copilot: true, allowedHosts: ["jobs.example.org"] }; // as the worker keeps it

export type Reply = { status: number; body: unknown } | Promise<{ status: number; body: unknown }> | "unreachable";

// A fictional copilot tab (7) and applAI: each rewrite takes the next reply.
export function setup({ status = STATUS as unknown, draft = DRAFT as unknown, rewrites = [] as Reply[], asks = [] as Reply[], picks = [] as Reply[], titles = [] as Reply[], letters = [] as ("ok" | "gone" | "unreachable")[], questions = [] as Reply[], html = PAGE, lock = LOCK as unknown,
  route = (() => undefined) as (path: string, init?: RequestInit) => Reply | undefined } = {}) { // route: applAI's other routes
  const page = document.implementation.createHTMLDocument("Northwind");
  page.body.innerHTML = html;
  const field = (id: string) => page.getElementById(id) as HTMLTextAreaElement;
  if (field("why")) [field("why").value, field("team").value, field("letter").value] = [WHY, TEAM, LETTER];
  const known = { tabs: null }; // the worker's locks in memory: none, so it reads the storage's
  const local: Record<string, unknown> = { "send-locks": { 7: lock } }; // chrome.storage.local
  let active = 7; // the window's tab
  const clicked: string[] = [], submitted: string[] = []; // what the page's own handlers saw
  page.addEventListener("click", (event) => clicked.push((event.target as HTMLElement).textContent ?? ""), true);
  page.addEventListener("submit", () => submitted.push("submit"), true);
  const posted: unknown[] = [];
  const asked: unknown[] = [], chosen: string[] = []; // the variants asked (path, body), the picks posted (path)
  const statusReads: string[] = [], titled: unknown[] = []; // the title's and the intro's posts: (path, body)
  const questioned: unknown[] = []; // the questions' posts
  const session: Record<string, unknown> = {}; // chrome.storage.session, its listeners told of each set
  const listeners: ((changes: Record<string, { oldValue?: unknown; newValue?: unknown }>, area: string) => void)[] = [];
  const area = (name: string, kept: Record<string, unknown>) => ({
    get: async (key: string) => (key in kept ? { [key]: kept[key] } : {}),
    set: async (items: Record<string, unknown>) => {
      const changes = Object.fromEntries(Object.entries(items).map(([key, newValue]) => [key, { oldValue: kept[key], newValue }]));
      Object.assign(kept, items);
      listeners.forEach((listen) => listen(changes, name));
    },
    remove: async (key: string) => {
      const changes = { [key]: { oldValue: kept[key] } };
      delete kept[key];
      listeners.forEach((listen) => listen(changes, name));
    },
  });
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.replace(APPLAI, "");
    if (path.startsWith("/api/applications/42/files/cover_letter") && letters.length) { // the preview's reads of the letter
      const next = letters.shift();
      if (next === "unreachable") throw new TypeError("Failed to fetch");
      return new Response(next === "ok" ? new Uint8Array([37, 80, 68, 70]) : null, { status: next === "ok" ? 200 : 404 });
    }
    if (path.split("?")[0] === "/api/applications/42/files/cv") { // applAI serves the CV, and not the letter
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
    if (/^\/api\/applications\/42\/cv\/(headline|intro)/.test(path)) {
      titled.push([path, init?.body === undefined ? null : JSON.parse(String(init.body))]);
      reply = titles.shift() ?? (path.endsWith("/keep") ? { status: 204, body: null } : { status: 200, body: DRAFT });
    }
    if (path === "/api/applications/42/questions") {
      questioned.push(JSON.parse(String(init?.body)));
      reply = questions.shift() ?? { status: 200, body: DRAFT };
    }
    reply = route(path, init) ?? reply;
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
      query: async () => [{ id: active, url: "https://jobs.example.org/northwind/apply" }],
      get: async (id: number) => (id === 7 ? { id, url: "https://jobs.example.org/northwind/apply" } : Promise.reject(new Error("No tab"))),
    },
    storage: {
      session: area("session", session),
      local: area("local", local),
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
  const buttons = (text: string) => [...view.querySelectorAll("button")].filter((b) => b.textContent === text || b.getAttribute("aria-label") === text);
  const side = (label: string) => [...view.querySelectorAll<HTMLElement>(".seg label")].find((l) => l.textContent === label)?.querySelector("input")?.click(); // the letter's « Aperçu », « Paragraphes »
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
  // The worker writes a tab's lock, the others kept; the window shows another tab.
  const relock = (entry: unknown, id = 7) => chrome.storage.local.set({ "send-locks": { ...(local["send-locks"] as object), [id]: entry } });
  const activate = (id: number) => { active = id; };
  return { relock, activate, known, session, view, page, field, statusReads, clicked, submitted, posted, asked, chosen, titled, questioned, fetch, chrome, buttons, side, pick, remark, woken, select };
}

export const attachables = (tab: ReturnType<typeof setup>) => [...tab.page.querySelectorAll<HTMLInputElement>('input[type="file"]')];
export const names = (input: HTMLInputElement | undefined) => [...(input?.files ?? [])].map((f) => f.name);
export const joindre = (tab: ReturnType<typeof setup>, n = 0) => [...tab.view.querySelectorAll<HTMLButtonElement>(".file button")].filter((b) => b.textContent === "Joindre ici")[n]?.click();

export const later = (ms: number) => vi.advanceTimersByTimeAsync(ms); // with fake timers: the panel's next read

export const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

// The extension's window on the tab setup() stubbed, opened as Chrome opens popup.html.
export async function openWindow() {
  const html = readFileSync(resolve(__dirname, "../../../extension/popup.html"), "utf8");
  document.body.innerHTML = new DOMParser().parseFromString(html, "text/html").body.innerHTML;
  window.history.pushState({}, "", "/popup.html"); // popup.js opens only there
  vi.resetModules();
  // @ts-expect-error popup.js has no .d.ts, as code_fill.js
  await import("../../../extension/popup.js");
  window.history.pushState({}, "", "/");
  for (let n = 0; n < 12; n++) await settle();
  return document.getElementById("view") as HTMLElement;
}
