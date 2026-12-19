// The applAI extension's code fill (extension/fill.js) on a fictional one-page form, Northwind's,
// whose education block refuses its values until the experience block before it is saved (#1096).
import { afterEach, expect, test, vi } from "vitest";

import { fillFields, type FillAction } from "../../extension/fill.js";
import { readForm } from "../../extension/forms.js";

const SAVE = `<div id="between"><button id="save" type="button">Enregistrer</button></div>`;
const page = (between: string) => `
  <form action="/apply" method="post">
    <div><label for="job">Expérience : Métier / fonction</label><input id="job">
      <label for="company">Expérience : Entreprise</label><input id="company"></div>
    ${between}
    <div><label for="school">Formation : Etablissement</label><input id="school">
      <label for="degree">Formation : Diplôme</label><input id="degree"></div>
    <button id="send" type="submit">Envoyer ma candidature</button>
  </form>
  <p id="message" hidden>Veuillez d'abord enregistrer les modifications</p>`;

const ACTIONS: FillAction[] = [
  { field: 0, label: "Expérience : Métier / fonction", kind: "fill", value: "Ingénieure data" },
  { field: 1, label: "Expérience : Entreprise", kind: "fill", value: "Example Labs" },
  { field: 2, label: "Formation : Etablissement", kind: "fill", value: "École Exemple" },
  { field: 3, label: "Formation : Diplôme", kind: "fill", value: "Master Informatique" },
];
const VALUES = ACTIONS.map(({ value }) => value);
const LABELS = ACTIONS.map(({ label }) => label); // two blocks, read flat

// Northwind's page: until « Enregistrer » is clicked and has saved (30 ms later; site.saves false:
// never), the education block clears what is typed and shows its message. Every save and every
// submit dispatched, cancelled or not, is counted.
function northwind(between = SAVE) {
  document.body.innerHTML = page(between);
  const site = { clicks: 0, saved: false, saves: true, submits: 0 };
  window.addEventListener("submit", () => { site.submits += 1; }, true);
  document.getElementById("save")?.addEventListener("click", () => {
    site.clicks += 1;
    if (site.saves) setTimeout(() => { site.saved = true; }, 30);
  });
  for (const id of ["school", "degree"]) {
    const input = document.getElementById(id) as HTMLInputElement;
    input.addEventListener("input", () => {
      if (site.saved) return;
      input.value = "";
      document.getElementById("message")!.hidden = false;
    });
  }
  return site;
}

// Chrome injects the function's source alone, without its module.
const fill = new Function(`return (${fillFields.toString()})`)() as typeof fillFields;
const read = async () => (await readForm(document, false, true)).map(({ label, value }) => [label, value]);
const results = (filled: { result: string }[]) => filled.map(({ result }) => result);
const HELD = ACTIONS.map(() => "held");
const REFUSED = ["held", "held", "not_held", "not_held"];

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

test("the experience block is saved once the education block refuses its values, then both hold, read back", async () => {
  const site = northwind();

  expect(results(await fill(null, ACTIONS, {}))).toEqual(HELD);

  expect(await read()).toEqual(LABELS.map((label, i) => [label, VALUES[i]]));
  expect([site.clicks, site.submits]).toEqual([1, 0]);
});

test("run twice, the page still holds 2 blocks and « Enregistrer » is clicked once", async () => {
  const site = northwind();
  await fill(null, ACTIONS, {});

  expect(results(await fill(null, ACTIONS, {}))).toEqual(HELD);

  expect(await read()).toEqual(LABELS.map((label, i) => [label, VALUES[i]]));
  expect(site.clicks).toBe(1);
});

test("two overlapping fills click « Enregistrer » once, and both hold", async () => {
  const site = northwind();

  const both = await Promise.all([fill(null, ACTIONS, {}), fill(null, ACTIONS, {})]);

  expect(both.map(results)).toEqual([HELD, HELD]);
  expect(site.clicks).toBe(1);
});

test("no save control: nothing is clicked, and the education block is not_held", async () => {
  const site = northwind("");
  const clicks = vi.spyOn(HTMLElement.prototype, "click");

  expect(results(await fill(null, ACTIONS, {}))).toEqual(REFUSED);

  expect(clicks).not.toHaveBeenCalled();
  expect((await read()).map(([, value]) => value)).toEqual([...VALUES.slice(0, 2), "", ""]);
  expect(site.submits).toBe(0);
});

test("« Valider ma candidature », or a submit « Enregistrer », between the blocks is never clicked, and no submit is dispatched", async () => {
  for (const between of [
    `<button type="button">Valider ma candidature</button>`,
    `<button type="button">Enregistrer et valider</button>`,
    `<button type="submit">Enregistrer</button>`,
    `<button>Enregistrer</button>`, // a button in a form submits it
  ]) {
    const site = northwind(between);
    const clicks = vi.spyOn(HTMLElement.prototype, "click");

    expect(results(await fill(null, ACTIONS, {}))).toEqual(REFUSED);

    expect(clicks).not.toHaveBeenCalled();
    expect(site.submits).toBe(0);
    clicks.mockRestore();
  }
});

test("a save the site does not take: the education block is not_held within 5 s; a retry saves again, once, and fills it", async () => {
  vi.useFakeTimers();
  const site = northwind();
  site.saves = false;

  const filling = fill(null, ACTIONS, {});
  await vi.advanceTimersByTimeAsync(20_000);
  expect(results(await filling)).toEqual(REFUSED);
  expect([site.clicks, site.saved, site.submits]).toEqual([1, false, 0]);

  vi.useRealTimers();
  site.saves = true; // the next start of the loop: one more click, nothing typed twice in the experience block
  expect(results(await fill(null, ACTIONS, {}))).toEqual(HELD);
  expect(await read()).toEqual(LABELS.map((label, i) => [label, VALUES[i]]));
  expect([site.clicks, site.submits]).toEqual([2, 0]);
});
