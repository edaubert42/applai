// The applAI extension's side panel (extension/panel.js), « Mes infos »: the profile's values of a
// fictional Northwind copilot application, each copied in one click. A fake tab and a fake applAI.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";

const APPLAI = "http://127.0.0.1:8000"; // applai serve's address
const ROWS = [
  { group: "identity", key: "first_name", value: "Camille" },
  { group: "identity", key: "email", value: "camille.martin@example.org" },
  { group: "identity", key: "postal_code", value: "69003" },
  { group: "base_answers", key: "linkedin", value: "https://linkedin.example.org/in/camille-martin" },
  { group: "base_answers", key: "availability", value: "Disponible sous deux mois." },
  { group: "application", key: "salary", value: "42000" },
  { group: "application", key: "cv_title_line", value: "Chargée de logistique" },
];
const STATUS = { application_id: 42, state: "filled", language: "fr", photo: "auto", files: [], filled: 2, failed: null, cv_error: null, cv_title_line: null };
const DRAFT = { application_id: 42, title: "Chargée de logistique", company: "Northwind", state: "filled", answers: [] };

type Reply = { status: number; body: unknown } | "unreachable";

// A fictional copilot tab (7) and applAI: each read of the infos takes the next reply.
function setup(infos: (Reply | Promise<Reply>)[] = []) {
  const reads: string[] = [];
  const fetch = vi.fn(async (url: string) => {
    const path = url.replace(APPLAI, "");
    let reply: Reply = { status: 404, body: { detail: "no such route" } };
    if (path.startsWith("/api/browser/copilot?")) reply = { status: 200, body: STATUS };
    if (path === "/api/applications/42/draft") reply = { status: 200, body: DRAFT };
    if (path === "/api/browser/copilot/42/infos") {
      reads.push(path);
      reply = await infos.shift() ?? { status: 200, body: ROWS };
    }
    if (reply === "unreachable") throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(reply.body), { status: reply.status });
  });
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("chrome", {
    runtime: { getManifest: () => ({ version: "0.4.53" }), sendMessage: vi.fn(async () => undefined) },
    tabs: { query: async () => [{ id: 7, url: "https://jobs.example.org/northwind/apply" }] },
    storage: { session: { get: async () => ({}) }, local: { get: async () => ({}) } },
    scripting: { executeScript: vi.fn(async () => []) }, // a page Chrome does not script
  });
  document.body.innerHTML = '<div id="view"></div>';
  const view = document.getElementById("view") as HTMLElement;
  const pick = (label: string) => [...view.querySelectorAll("button")].find((b) => b.firstChild?.textContent === label)?.click();
  const rows = () => [...view.querySelectorAll("li")].map((li) => li.textContent ?? "");
  const search = (text: string) => {
    const box = view.querySelector<HTMLInputElement>("input[type=search]") as HTMLInputElement;
    box.value = text;
    box.dispatchEvent(new Event("input"));
  };
  const icons = () => [...view.querySelectorAll("button.copy svg")].map((svg) => svg.getAttribute("data-icon"));
  return { view, reads, pick, rows, search, icons };
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const clipboard = (writeText: (text: string) => Promise<void>) => vi.stubGlobal("navigator", { clipboard: { writeText } });

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function opened(infos?: (Reply | Promise<Reply>)[]) {
  const tab = setup(infos);
  await openPanel(tab.view);
  await settle();
  tab.pick("Mes infos");
  await settle();
  return tab;
}

test("with rows of the three groups, the screen lists each under its group, by its French label", async () => {
  const tab = await opened();
  const headings = [...tab.view.querySelectorAll("h2")].map((h) => h.textContent);
  expect(headings).toEqual(["Mes infos", "Contact", "Candidature", "Cette candidature"]);
  const text = tab.view.textContent ?? "";
  for (const label of ["Prénom", "E-mail", "Code postal", "linkedin", "availability", "Prétentions", "Titre du CV"]) expect(text).toContain(label);
  expect(text).toContain("camille.martin@example.org");
  expect(tab.rows().length).toBe(ROWS.length);
});

test("a click on a row's button puts its value in the clipboard and shows the check, then the icon again", async () => {
  const written: string[] = [];
  clipboard(async (text) => { written.push(text); });
  const tab = await opened();
  vi.useFakeTimers();
  tab.view.querySelectorAll<HTMLButtonElement>("button.copy")[1]?.click();
  await vi.advanceTimersByTimeAsync(100);
  expect(written).toEqual(["camille.martin@example.org"]);
  expect(tab.icons().filter((name) => name === "check").length).toBe(1);
  expect(tab.icons()[1]).toBe("check");
  await vi.advanceTimersByTimeAsync(1500);
  expect(tab.icons().every((name) => name === "copy")).toBe(true);
});

test("a copy Chrome refuses says so and shows no check; a retry writes once more", async () => {
  const written: string[] = [];
  clipboard(async (text) => { written.push(text); if (written.length === 1) throw new DOMException("denied", "NotAllowedError"); });
  const tab = await opened();
  tab.view.querySelector<HTMLButtonElement>("button.copy")?.click();
  await settle();
  expect(tab.view.textContent).toContain("Chrome a refusé la copie");
  expect(tab.icons().every((name) => name === "copy")).toBe(true);

  tab.view.querySelector<HTMLButtonElement>("button.copy")?.click();
  await settle();
  expect(written).toEqual(["Camille", "Camille"]);
  expect(tab.icons()[0]).toBe("check");
  expect(tab.view.textContent).not.toContain("Chrome a refusé la copie");
});

test("« link » typed in the box leaves the LinkedIn row alone, accents and case ignored; emptied, every row is back", async () => {
  const tab = await opened();
  tab.search("LINK");
  expect(tab.rows().length).toBe(1);
  expect(tab.rows()[0]).toContain("linkedin");
  tab.search("prenom"); // the label « Prénom », typed without its accent
  expect(tab.rows().length).toBe(1);
  expect(tab.rows()[0]).toContain("Camille");
  tab.search("zzz");
  expect(tab.rows()).toEqual([]);
  tab.search("");
  expect(tab.rows().length).toBe(ROWS.length);
});

test("applAI answering 500 says so and lists nothing; opening again reads again and lists the rows", async () => {
  const tab = await opened([{ status: 500, body: { detail: "profil illisible" } }]);
  expect(tab.view.textContent).toContain("applAI a répondu 500 : réessaie dans un instant.");
  expect(tab.rows()).toEqual([]);
  tab.pick("‹ Tout");
  await settle();
  tab.pick("Mes infos");
  await settle();
  expect(tab.reads.length).toBe(2);
  expect(tab.view.textContent).not.toContain("applAI a répondu 500");
  expect(tab.rows().length).toBe(ROWS.length);
});

test("applAI not answering says so and lists nothing", async () => {
  const tab = await opened(["unreachable"]);
  expect(tab.view.textContent).toContain("applAI ne répond pas");
  expect(tab.rows()).toEqual([]);
});

test("the box keeps its focus when the panel draws again", async () => {
  const tab = await opened();
  const box = tab.view.querySelector<HTMLInputElement>("input[type=search]");
  box?.focus();
  window.dispatchEvent(new Event("focus")); // the page is read again, then the panel drawn
  await settle();
  expect(document.activeElement).toBe(box);
});

test("a read from an earlier opening, failing late, puts no error over the newer rows", async () => {
  let answer: (reply: Reply) => void = () => {};
  const tab = await opened([new Promise<Reply>((resolve) => { answer = resolve; })]);
  tab.pick("‹ Tout");
  await settle();
  tab.pick("Mes infos");
  await settle();
  answer({ status: 500, body: {} });
  await settle();
  expect(tab.view.textContent).not.toContain("applAI a répondu 500");
  expect(tab.rows().length).toBe(ROWS.length);
});

test("« Mes infos » ends the overview, with what it holds", async () => {
  const tab = setup();
  await openPanel(tab.view);
  await settle();
  expect([...tab.view.children].slice(-2).map((node) => node.textContent)).toEqual(["Mes infosE-mail, téléphone, liens, salaire… à copier", "Clic droit sur une case de la page : « rédiger la réponse »"]);
});

test("the subtitle and the cards' labels are left-aligned, as in the target", async () => {
  const style = document.createElement("style");
  style.textContent = ["popup.css", "panel.css"].map((name) => readFileSync(resolve(__dirname, "../../extension", name), "utf8")).join("\n");
  document.head.append(style);
  try {
    const tab = setup();
    await openPanel(tab.view);
    await settle();
    const aligned = (selector: string) => [...tab.view.querySelectorAll(selector)].map((node) => getComputedStyle(node).textAlign);
    expect(aligned(".entry .note")).toEqual(["left"]);
    tab.pick("Mes infos");
    await settle();
    expect(aligned("li .note")).toEqual(ROWS.map(() => "left"));
  } finally {
    style.remove();
  }
});

test("« ‹ Tout » comes back to the overview", async () => {
  const tab = await opened();
  tab.pick("‹ Tout");
  await settle();
  expect(tab.view.textContent).toContain("Réponses");
  expect(tab.view.textContent).not.toContain("Contact");
  tab.pick("Mes infos");
  await settle();
  expect(tab.view.textContent).toContain("Contact");
});
