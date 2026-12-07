// The ApplAI extension's reader (extension/forms.js) on a fictional page built like Workday's
// add-another blocks.
import { afterEach, expect, test, vi } from "vitest";

import { readForm } from "../../extension/forms.js";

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
const WORK = "Expérience professionnelle";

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

test("only a button whose whole label is an add label is clicked, its submit cancelled, on a final page too", async () => {
  const final = STEP.replace("Enregistrer et continuer", "Envoyer ma candidature");
  const submit = vi.spyOn(HTMLFormElement.prototype, "submit");
  const read = tenant(final);

  const fields = await readForm(document);
  expect(fields.map((f) => f.label)).toEqual(["Intitulé du poste", "Entreprise", "École", "Langue", "Site web"]);
  expect([read.clicked, read.submits, submit.mock.calls.length]).toEqual([["work-add", "school-add"], 0, 0]);
  expect(labels()).not.toContain("Référent"); // not « Ajouter et postuler », not the attachment
});

test("a block that does not load is clicked once, and the fields read are the ones shown", async () => {
  vi.useFakeTimers();
  const never = tenant(STEP, null);
  const read = readForm(document);
  await vi.advanceTimersByTimeAsync(20_000);
  expect((await read).map((f) => f.label)).toEqual(["Langue", "Site web"]);
  expect(never.clicked).toEqual(["work-add", "school-add"]);
  expect(never.submits).toBe(0);
});

test("an earlier section's « Ajouter » that loaded nothing at capture leaves its fields out, the later ones are read", async () => {
  vi.useFakeTimers();
  const read = tenant(STEP, 30, ["work-add"]); // « Expérience professionnelle » draws nothing there
  const reading = readForm(document);
  await vi.advanceTimersByTimeAsync(20_000);
  const fields = await reading;
  expect(fields.map((f) => [f.label, f.section])).toEqual([["École", "Formation"], ["Langue", "Langues"], ["Site web", null]]);
  expect(read.clicked).toEqual(["work-add", "school-add"]);
  expect(read.submits).toBe(0);
});
