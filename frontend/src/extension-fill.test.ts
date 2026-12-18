// The applAI extension's code fill (extension/fill.js) on a fictional Northwind form: it carries
// out fill actions by field index in readForm's order, and readForm reads the values back.
import { afterEach, expect, test, vi } from "vitest";

import { fillFields, type FillAction } from "../../extension/fill.js";
import { readForm } from "../../extension/forms.js";

const FORM = `
  <form action="/apply" method="post">
    <label for="name">Nom complet</label><input id="name" name="name">
    <label>E-mail <input type="email" name="email"></label>
    <input type="tel" name="phone" aria-label="Téléphone">
    <label for="why">Pourquoi Northwind ?</label><textarea id="why"></textarea>
    <label>Disponibilité
      <select name="start"><option value="">Choisir</option><option value="now">Immédiate</option><option value="3m">Sous 3 mois</option></select>
    </label>
    <label for="country">Pays</label>
    <button id="country" type="button" aria-haspopup="listbox" aria-controls="country-list">Sélectionnez une valeur</button>
    <fieldset><legend>Contrat souhaité</legend>
      <label><input type="radio" name="contract" value="cdi"> CDI</label>
      <label><input type="radio" name="contract" value="freelance"> Freelance</label>
    </fieldset>
    <fieldset><legend>Langues</legend>
      <label><input type="checkbox" name="lang" value="fr"> Français</label>
      <label><input type="checkbox" name="lang" value="en"> Anglais</label>
    </fieldset>
    <label for="start-month">Date de début</label>
    <div data-automation-id="dateInputWrapper" role="group">
      <input id="start-month" type="text" data-automation-id="dateSectionMonth-input" aria-label="Mois">
      <input type="text" data-automation-id="dateSectionYear-input" aria-label="Année">
    </div>
    <label for="cv">CV</label><input id="cv" type="file" name="cv">
    <label><input type="checkbox" name="consent"> J'accepte la politique de confidentialité</label>
    <button id="next" type="button">Next</button>
    <button id="submit" type="submit">Submit</button>
  </form>`;
const CONSENT = "J'accepte la politique de confidentialité";

const ACTIONS: FillAction[] = [
  { field: 0, label: "Nom complet", kind: "fill", value: "Camille Martin" },
  { field: 1, label: "E-mail", kind: "fill", value: "camille.martin@example.org" },
  { field: 2, label: "Téléphone", kind: "fill", value: "+33 6 00 00 00 00" },
  { field: 3, label: "Pourquoi Northwind ?", kind: "fill", value: "Vos outils de logistique m'intéressent." },
  { field: 4, label: "Disponibilité", kind: "choose", value: ["Immédiate"] },
  { field: 5, label: "Pays", kind: "choose", value: ["France"] },
  { field: 6, label: "Contrat souhaité", kind: "choose", value: ["CDI"] },
  { field: 7, label: "Langues", kind: "choose", value: ["Français", "Anglais"] },
  { field: 8, label: "Date de début", kind: "fill", value: "03/2021" },
  { field: 9, label: "CV", kind: "attach", value: "cv" },
  { field: 10, label: CONSENT, kind: "choose", value: [CONSENT] },
];
const FILES = { cv: { name: "CV_Camille_Martin.pdf", type: "application/pdf", base64: btoa("%PDF-1.4\n") } };
const READ = ["Camille Martin", "camille.martin@example.org", "+33 6 00 00 00 00",
  "Vos outils de logistique m'intéressent.", "Immédiate", "France", "CDI", ["Français", "Anglais"], "03/2021",
  "CV_Camille_Martin.pdf", CONSENT];

// Northwind's page: the dropdown draws its list 30 ms after a click, and a pick sets the button's
// text, removes the list and asks the form to submit, as such sites do; every click and
// every typed or changed value is counted.
function northwind() {
  document.body.innerHTML = FORM;
  const site = { clicks: [] as string[], typed: 0, submits: 0 };
  const form = document.querySelector("form")!;
  form.addEventListener("submit", (e) => { if (!e.defaultPrevented) site.submits += 1; e.preventDefault(); });
  for (const id of ["next", "submit"]) {
    document.getElementById(id)!.addEventListener("click", () => site.clicks.push(id));
  }
  for (const type of ["input", "change"]) document.addEventListener(type, () => { site.typed += 1; }, true);
  const button = document.getElementById("country")!;
  const close = () => document.getElementById("country-list")?.remove();
  button.addEventListener("click", () => setTimeout(() => {
    close();
    const list = document.createElement("ul");
    list.id = "country-list";
    list.setAttribute("role", "listbox");
    for (const label of ["France", "Belgique"]) {
      const option = document.createElement("li");
      option.setAttribute("role", "option");
      option.textContent = label;
      option.addEventListener("click", () => { button.textContent = label; close(); form.requestSubmit(); });
      list.append(option);
    }
    document.body.append(list);
  }, 30));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  return site;
}

// Chrome injects the function's source alone, without its module.
const fill = new Function(`return (${fillFields.toString()})`)() as typeof fillFields;
const shown = async () => (await readForm(document, false, true)).map(({ value, file }) => file ?? value);

afterEach(() => vi.restoreAllMocks());

test("each widget gets its value, readForm reads it back, and every action holds", async () => {
  northwind();

  const filled = await fill(null, ACTIONS, FILES);

  expect(filled).toEqual(ACTIONS.map(({ field }) => ({ field, result: "held" })));
  expect(await shown()).toEqual(READ);
});

test("a field already showing its value is left untouched: run twice, it types nothing twice", async () => {
  const site = northwind();
  await fill(null, ACTIONS, FILES);
  site.typed = 0;
  const clicks = vi.spyOn(HTMLElement.prototype, "click");

  const again = await fill(null, ACTIONS, FILES);

  expect(again).toEqual(ACTIONS.map(({ field }) => ({ field, result: "held" })));
  expect(site.typed).toBe(0);
  expect(clicks).not.toHaveBeenCalled();
  expect(await shown()).toEqual(READ);
});

test("a choose whose option is absent leaves its field as it was and returns option_missing", async () => {
  northwind();
  const before = await shown();
  const absent: FillAction[] = [
    { field: 4, label: "Disponibilité", kind: "choose", value: ["Dans 6 mois"] },
    { field: 5, label: "Pays", kind: "choose", value: ["Allemagne"] },
    { field: 6, label: "Contrat souhaité", kind: "choose", value: ["CDD"] },
    { field: 7, label: "Langues", kind: "choose", value: ["Français", "Espagnol"] },
  ];

  const filled = await fill(null, absent, {});

  expect(filled).toEqual(absent.map(({ field }) => ({ field, result: "option_missing" })));
  expect(await shown()).toEqual(before);
  expect(document.getElementById("country-list")).toBeNull(); // the list opened is closed
});

test("an input whose script clears what is typed returns not_held", async () => {
  northwind();
  const name = document.querySelector<HTMLInputElement>("#name")!;
  name.addEventListener("input", () => { name.value = ""; });

  const filled = await fill(null, [ACTIONS[0]!, ACTIONS[1]!], {});

  expect(filled).toEqual([{ field: 0, result: "not_held" }, { field: 1, result: "held" }]);
  expect(name.value).toBe("");
});

test("an action whose field no longer has its label at that index types nothing and returns not_held", async () => {
  const site = northwind();

  const filled = await fill(null, [{ field: 1, label: "Nom complet", kind: "fill", value: "Camille Martin" }], {});

  expect(filled).toEqual([{ field: 1, result: "not_held" }]);
  expect(site.typed).toBe(0);
  expect((await shown())[1]).toBe("");
});

test("a file action whose file was not given attaches nothing and returns not_held", async () => {
  northwind();

  expect(await fill(null, [ACTIONS[9]!], {})).toEqual([{ field: 9, result: "not_held" }]);
  expect((await readForm(document, false, true))[9]?.file).toBeNull();
});

test("a file that cannot be decoded returns not_held, and the next actions still run", async () => {
  northwind();
  const broken = { cv: { ...FILES.cv, base64: "%%%" } };

  expect(await fill(null, [ACTIONS[9]!, ACTIONS[0]!], broken)).toEqual(
    [{ field: 9, result: "not_held" }, { field: 0, result: "held" }]);
  expect((await readForm(document, false, true))[9]?.file).toBeNull();
});

test("no click reaches « Submit » nor « Next », even one the page's own script makes", async () => {
  const site = northwind();
  const submit = document.querySelector<HTMLButtonElement>("#submit")!;
  const next = document.querySelector<HTMLButtonElement>("#next")!;
  document.querySelector('input[name="consent"]')!.addEventListener("click", () => { submit.click(); next.click(); });

  const filled = await fill(null, ACTIONS, FILES);

  expect(filled.map(({ result }) => result)).toEqual(ACTIONS.map(() => "held"));
  expect(site.clicks).toEqual([]);
  expect(site.submits).toBe(0);
});

test("two overlapping fills: form.submit stays a no-op until the last ends, then is restored", async () => {
  northwind();
  const proto = HTMLFormElement.prototype;
  const original = proto.submit;
  const form = document.querySelector("form")!;

  const short = fill(null, [ACTIONS[0]!], {});
  const long = fill(null, ACTIONS, FILES);
  await short;
  expect(proto.submit).not.toBe(original);
  expect(() => form.submit()).not.toThrow();
  await long;

  expect(proto.submit).toBe(original);
});

test("a field the page re-renders during the fill returns not_held", async () => {
  northwind();
  const name = document.querySelector<HTMLInputElement>("#name")!;
  name.addEventListener("input", () => name.replaceWith(name.cloneNode()));

  const filled = await fill(null, [ACTIONS[0]!], {});

  expect(filled).toEqual([{ field: 0, result: "not_held" }]);
});
