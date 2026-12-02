// The ApplAI extension's reader and filler (extension/forms.js, extension/fill.js) on a fictional
// page built like Workday's add-another blocks, and its fill loop (extension/background.js).
import { afterEach, expect, test, vi } from "vitest";

import { APPLAI, fillForms } from "../../extension/background.js";
import { fillForm } from "../../extension/fill.js";
import { readForm } from "../../extension/forms.js";
import { turnPage } from "../../extension/pages.js";

// A fictional Workday tenant's « Mon expérience » step: each section's « Ajouter » draws a block
// before itself, 30 ms later, then reads « Ajouter un autre ». The first « Ajouter » is a submit
// button, as a button with no type is; « Langues » already shows a block.
const STEP = `
  <form action="/apply" method="post">
    <h2>Mon expérience</h2>
    <div role="group" aria-labelledby="work" data-automation-id="workExperienceSection">
      <h3 id="work">Expérience professionnelle</h3>
      <button id="work-add" data-automation-id="add-button">Ajouter</button>
    </div>
    <div role="group" aria-labelledby="school" data-automation-id="educationSection">
      <h3 id="school">Formation</h3>
      <button id="school-add" type="button" data-automation-id="add-button">Add</button>
    </div>
    <div role="group" aria-labelledby="refs">
      <h3 id="refs">Références</h3>
      <button id="refs-add" type="button" aria-label="Ajouter et postuler">Ajouter</button>
      <button id="attach" type="button">Ajouter une pièce jointe</button>
    </div>
    <div role="group" aria-labelledby="lang" data-automation-id="languageSection">
      <h3 id="lang">Langues</h3>
      <div role="group"><label>Langue <input name="lang-1"></label></div>
      <button id="lang-add" type="button">Ajouter un autre</button>
    </div>
    <label>Site web <input name="site"></label>
    <button type="submit">Enregistrer et continuer</button>
  </form>`;
const BLOCKS: Record<string, string[]> = {
  "work-add": ["Intitulé du poste", "Entreprise"], "school-add": ["École"],
  "refs-add": ["Référent"], attach: ["Pièce jointe"], "lang-add": ["Langue"],
};
const NEXT: Record<string, string> = { Ajouter: "Ajouter un autre", Add: "Add another" };
// As captured with two experiences, one school and one language.
const CAPTURED = ["Intitulé du poste", "Entreprise", "Intitulé du poste", "Entreprise", "École", "Langue", "Site web"];
const WORK = "Expérience professionnelle";
const SECTIONS = [WORK, WORK, WORK, WORK, "Formation", "Langues", null]; // each one's, as captured
const SITE = { field: 6, label: "Site web", kind: "fill" as const, value: "https://jeanne.example.org" };

function tenant(page = STEP, drawnAfterMs: number | null = 30, drawsNothing: string[] = []) {
  document.body.innerHTML = page;
  const site = { clicked: [] as string[], submits: 0 };
  const form = document.querySelector("form")!;
  form.addEventListener("submit", (e) => { if (!e.defaultPrevented) site.submits += 1; e.preventDefault(); });
  document.addEventListener("click", (e) => {
    const el = e.target as HTMLElement;
    site.clicked.push(el.id || (el.textContent ?? "").trim());
  }, true);
  for (const [id, labels] of Object.entries(BLOCKS)) {
    const button = document.getElementById(id);
    if (!button) continue;
    button.addEventListener("click", () => drawnAfterMs !== null && !drawsNothing.includes(id) && setTimeout(() => {
      const block = document.createElement("div");
      block.setAttribute("role", "group");
      block.innerHTML = labels.map((label, i) => `<label>${label} <input name="${id}-${i}"></label>`).join("");
      button.before(block);
      button.textContent = NEXT[button.textContent!] ?? button.textContent;
    }, drawnAfterMs));
  }
  return site;
}

// Chrome injects each function's source alone, without its module.
const inject = <T,>(func: T) => new Function(`return (${String(func)})`)() as T;
const labels = () => [...document.querySelectorAll("label")].map((l) => l.textContent!.trim());

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

test("capture clicks « Ajouter » once in each section with no block, waits for the block and reads its fields", async () => {
  const site = tenant();

  const fields = await inject(readForm)();

  expect(fields.map((f) => f.label)).toEqual(["Intitulé du poste", "Entreprise", "École", "Langue", "Site web"]);
  expect(fields.map((f) => f.section)).toEqual([WORK, WORK, "Formation", "Langues", null]);
  expect(site.clicked).toEqual(["work-add", "school-add"]);
  expect((await readForm(document)).length).toBe(5); // each section shows its block: no click
  expect(site.clicked).toEqual(["work-add", "school-add"]);

  const turning = tenant(); // a page turn compares fields: nothing is clicked
  expect((await readForm(document, false)).map((f) => f.label)).toEqual(["Langue", "Site web"]);
  expect([turning.clicked, site.submits]).toEqual([[], 0]);
});

test("capture names a field's section by its legend, aria-label or labelledby, else its first heading; null outside one", async () => {
  tenant(`<form action="/apply">
    <fieldset><legend>Langues parlées</legend><div role="group"><h4>Langue 1</h4><label>Langue <input name="l"></label></div>
      <button type="button">Add another</button></fieldset>
    <section aria-label="Diplômes"><h3>Formation</h3><label>École <input name="s"></label>
      <button type="button">Ajouter un autre</button></section>
    <div role="region"><h3>Projets</h3><div><label>Projet <input name="p"></label></div>
      <input type="button" value="Ajouter"></div>
    <fieldset><legend>Contact</legend><label>Ville <input name="c"></label></fieldset>
    <label>Site web <input name="site"></label></form>`);

  const fields = await readForm(document);

  expect(fields.map((f) => [f.label, f.section])).toEqual([
    ["Langue", "Langues parlées"], ["École", "Diplômes"], ["Projet", "Projets"], ["Ville", null], ["Site web", null],
  ]); // « Contact » holds no add button
});

test("fill adds blocks only while the page shows fewer than were captured, then fills the page; nothing adds more", async () => {
  const site = tenant();
  const reported: unknown[] = [];
  const url = "https://pivoine.wd3.myworkdayjobs.com/fr-FR/careers/job/Lyon/Data-engineer_R-0042/apply/applyManually";
  const fetch = async (asked: string, init?: RequestInit) => {
    if (asked === `${APPLAI}/api/browser/fills`) {
      return Response.json([{ application_id: 4, url, actions: [SITE], labels: CAPTURED, sections: SECTIONS }]);
    }
    reported.push([asked, JSON.parse(String(init?.body))]);
    return new Response(null, { status: 204 });
  };
  const chrome = {
    runtime: { getManifest: () => ({ host_permissions: ["https://*.myworkdayjobs.com/*"] }) },
    tabs: {
      create: async () => ({ id: 9, windowId: 1 }), get: async (id: number) => ({ id, status: "complete" }),
      remove: async () => {}, query: async () => [], update: async () => ({}), group: async () => 1,
      captureVisibleTab: async () => "data:image/png;base64,iVBORw0KGgo=",
    },
    tabGroups: { query: async () => [], update: async () => ({}) },
    scripting: {
      executeScript: async ({ func, args = [] }: { func: (...a: unknown[]) => unknown; args?: unknown[] }) => [{ result: await func(...args) }],
    },
    storage: { local: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
  };

  // jsdom has no layout: every control has a box inside the window, so the filled form is seen.
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue(
    { width: 200, height: 20, top: 100, bottom: 120, left: 0, right: 200 } as DOMRect);
  Element.prototype.scrollIntoView = vi.fn();
  vi.stubGlobal("innerHeight", 800);
  vi.stubGlobal("innerWidth", 1200);

  await fillForms(fetch, chrome, async () => {});

  expect(site.clicked).toEqual(["work-add", "work-add", "school-add"]);
  expect(labels().filter((l) => l !== "Site web")).toEqual(CAPTURED.slice(0, 6));
  expect(reported).toEqual([[`${APPLAI}/api/browser/fills/4`, { fields: [
    ...CAPTURED.slice(0, 6).map((_, field) => ({ field, value: "" })), { field: 6, value: "https://jeanne.example.org" },
  ], screenshot: "iVBORw0KGgo=" }]]);

  const again = await fillForm([SITE], {}, document, CAPTURED, SECTIONS); // the page shows them all
  expect(again[6]).toEqual({ field: 6, value: "https://jeanne.example.org" });
  expect([site.clicked.length, site.submits]).toEqual([3, 0]);

  const fewer = tenant(); // captured with one experience and no school: « Formation » stays empty
  await fillForm([{ ...SITE, field: 3 }], {}, document, ["Intitulé du poste", "Entreprise", "Langue", "Site web"],
    [WORK, WORK, "Langues", null]);
  expect([fewer.clicked, fewer.submits]).toEqual([["work-add"], 0]);
  // « Formation » was never captured and sits empty before the « Langue » add: only that one is clicked
  const uncaptured = tenant(`<form action="/apply"><div role="group" aria-labelledby="lang">
    <h3 id="lang">Langues</h3><div role="group"><label>Langue <input name="lang-1"></label></div>
    <div role="group" aria-labelledby="school"><h3 id="school">Formation</h3>
    <button id="school-add" type="button">Add</button></div>
    <button id="lang-add" type="button">Ajouter un autre</button></div>
    <label>Site web <input name="site"></label></form>`);
  await fillForm([{ ...SITE, field: 2 }], {}, document, ["Langue", "Langue", "Site web"], ["Langues", "Langues", null]);
  expect([uncaptured.clicked, labels()]).toEqual([["lang-add"], ["Langue", "Langue", "Site web"]]);
  const none = tenant(); // no labels: no block added
  await fillForm([SITE]);
  expect(none.clicked).toEqual([]);
});

test("only a button whose whole label is an add label is clicked, its submit cancelled, on a final page too", async () => {
  const final = STEP.replace("Enregistrer et continuer", "Envoyer ma candidature");
  const submit = vi.spyOn(HTMLFormElement.prototype, "submit");
  const read = tenant(final);

  const fields = await readForm(document);
  expect(fields.map((f) => f.label)).toEqual(["Intitulé du poste", "Entreprise", "École", "Langue", "Site web"]);
  expect([read.clicked, read.submits]).toEqual([["work-add", "school-add"], 0]);

  const fill = tenant(final); // the tab filled: a new page
  const filled = await fillForm([{ ...SITE, field: 4 }], {}, document, fields.map((f) => f.label),
    fields.map((f) => f.section));

  expect(filled[4]).toEqual({ field: 4, value: "https://jeanne.example.org" });
  expect(turnPage(true)).toBe("final");
  expect(fill.clicked).toEqual(["work-add", "school-add"]); // not « Ajouter et postuler », not the attachment
  expect(labels()).not.toContain("Référent");
  expect([fill.submits, submit.mock.calls.length]).toEqual([0, 0]);
});

test("a block that does not load is clicked once, the field after it reported changed, and a retry adds nothing more", async () => {
  vi.useFakeTimers();
  const never = tenant(STEP, null);
  const read = readForm(document);
  await vi.advanceTimersByTimeAsync(20_000);
  expect((await read).map((f) => f.label)).toEqual(["Langue", "Site web"]);
  expect(never.clicked).toEqual(["work-add", "school-add"]);

  const site = tenant(STEP, 6000); // drawn after the fill stopped waiting
  const captured = ["Intitulé du poste", "Entreprise", "Langue", "Site web"];
  const sections = [WORK, WORK, "Langues", null];
  const first = fillForm([{ ...SITE, field: 3 }], {}, document, captured, sections);
  await vi.advanceTimersByTimeAsync(5500);

  expect(await first).toEqual([{ field: 0, value: "" }, { field: 1, value: "" }, { field: 3, unfilled: "changed" }]);
  await vi.advanceTimersByTimeAsync(1000);
  const retry = await fillForm([{ ...SITE, field: 3 }], {}, document, captured, sections);
  expect(retry[3]).toEqual({ field: 3, value: "https://jeanne.example.org" });
  expect(site.clicked).toEqual(["work-add"]);
  expect(site.submits + never.submits).toBe(0);
});

test("an earlier section's « Ajouter » that loaded nothing at capture: fill adds the later section's block, by its name", async () => {
  vi.useFakeTimers();
  const read = tenant(STEP, 30, ["work-add"]); // « Expérience professionnelle » draws nothing there
  const reading = readForm(document);
  await vi.advanceTimersByTimeAsync(20_000);
  const fields = await reading;
  expect(fields.map((f) => [f.label, f.section])).toEqual([["École", "Formation"], ["Langue", "Langues"], ["Site web", null]]);
  expect(read.clicked).toEqual(["work-add", "school-add"]);

  const fill = tenant(); // on the page filled, « Expérience professionnelle » would draw a block
  const filling = fillForm([{ ...SITE, field: 2 }], {}, document, fields.map((f) => f.label),
    fields.map((f) => f.section));
  await vi.advanceTimersByTimeAsync(20_000);
  const filled = await filling;

  expect(fill.clicked).toEqual(["school-add"]); // not the empty section before it
  expect(labels()).toEqual(["École", "Langue", "Site web"]);
  expect(filled[2]).toEqual({ field: 2, value: "https://jeanne.example.org" });
  expect(fill.submits).toBe(0);
});
