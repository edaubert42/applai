// The ApplAI extension's form filler (extension/fill.js) on a fictional form.
import { afterEach, expect, test, vi } from "vitest";

import { fillForm, filledInView, type FillAction } from "../../extension/fill.js";
import { readForm } from "../../extension/forms.js";

const FORM = `
  <form action="/apply" method="post">
    <input type="hidden" name="token" value="x">
    <label for="name">Nom complet *</label><input id="name" name="name" required>
    <label>E-mail <input type="email" name="email" aria-required="true"></label>
    <input type="tel" name="phone" aria-label="Téléphone">
    <label for="cv">CV</label><input id="cv" type="file" name="cv" required>
    <label>Disponibilité
      <select name="start"><option value="">Choisir</option><option value="now">Immédiate</option><option value="3m">Sous 3 mois</option></select>
    </label>
    <fieldset><legend>Contrat souhaité</legend>
      <label><input type="radio" name="contract" value="cdi" required> CDI</label>
      <label><input type="radio" name="contract" value="freelance"> Freelance</label>
    </fieldset>
    <fieldset><legend>Langues</legend>
      <label><input type="checkbox" name="lang" value="fr"> Français</label>
      <label><input type="checkbox" name="lang" value="en"> Anglais</label>
    </fieldset>
    <label for="why">Pourquoi Pivoine Analytics ?</label><textarea id="why" required></textarea>
    <label><input type="checkbox" name="consent"> J'accepte la politique de confidentialité</label>
    <input type="submit" value="Envoyer">
    <button type="submit">Postuler maintenant</button>
    <div role="button">Envoyer le formulaire</div>
  </form>`;

afterEach(() => vi.restoreAllMocks());

test("fillForm fills every control type, lines up with readForm, reports changed labels, and runs alone", async () => {
  document.body.innerHTML = FORM;
  expect((await readForm(document)).map((f) => f.label)).toEqual([
    "Nom complet", "E-mail", "Téléphone", "CV", "Disponibilité",
    "Contrat souhaité", "Langues", "Pourquoi Pivoine Analytics ?",
    "J'accepte la politique de confidentialité",
  ]);
  const seen: string[] = [];
  document.addEventListener("input", (e) => seen.push(`input:${(e.target as HTMLElement).tagName}`), true);
  document.addEventListener("change", (e) => seen.push(`change:${(e.target as HTMLElement).tagName}`), true);

  const actions = [
    { field: 0, label: "Nom complet", kind: "fill" as const, value: "Camille Moreau" },
    { field: 1, label: "E-mail", kind: "fill" as const, value: "camille.moreau@example.org" },
    { field: 2, label: "Libellé modifié", kind: "fill" as const, value: "+33 6 00 00 00 00" },
    { field: 3, label: "CV", kind: "attach" as const, value: "cv" },
    { field: 4, label: "Disponibilité", kind: "choose" as const, value: ["Immédiate"] },
    { field: 5, label: "Contrat souhaité", kind: "choose" as const, value: ["CDI"] },
    { field: 6, label: "Langues", kind: "choose" as const, value: ["Français", "Anglais"] },
    { field: 7, label: "Pourquoi Pivoine Analytics ?", kind: "fill" as const, value: "Mission data solide." },
    { field: 8, label: "J'accepte la politique de confidentialité", kind: "choose" as const, value: ["J'accepte la politique de confidentialité"] },
  ];
  const files = { cv: { name: "cv-camille.pdf", type: "application/pdf", base64: btoa("%PDF-1.4\n") } };
  const injected = new Function(`return (${fillForm.toString()})`)() as typeof fillForm;
  const filled = await injected(actions, files);

  expect((document.querySelector('input[type="tel"]') as HTMLInputElement).value).toBe("");
  expect((document.querySelector("#cv") as HTMLInputElement).files?.[0]?.name).toBe("cv-camille.pdf");
  expect(seen).toContain("input:INPUT");
  expect(seen).toContain("change:SELECT");
  expect(filled).toEqual([
    { field: 0, value: "Camille Moreau" },
    { field: 1, value: "camille.moreau@example.org" },
    { field: 2, unfilled: "changed" },
    { field: 3, file: "cv-camille.pdf" },
    { field: 4, value: "Immédiate" },
    { field: 5, value: "CDI" },
    { field: 6, value: ["Français", "Anglais"] },
    { field: 7, value: "Mission data solide." },
    { field: 8, value: "J'accepte la politique de confidentialité" },
  ]);
});

test("fillForm never clicks submit/button controls and cancels every submit attempt during filling", async () => {
  document.body.innerHTML = FORM;
  const form = document.querySelector("form") as HTMLFormElement;
  let submitted = 0;
  form.addEventListener("submit", (e) => { e.preventDefault(); submitted += 1; });
  document.querySelector("#name")?.addEventListener("input", () => {
    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    form.submit();
    form.requestSubmit();
  });
  const clickSpy = vi.spyOn(HTMLElement.prototype, "click");
  const submitSpy = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => { submitted += 1; });
  const requestSpy = vi.spyOn(HTMLFormElement.prototype, "requestSubmit").mockImplementation(() => { submitted += 1; });

  const filled = await fillForm(
    [
      { field: 0, label: "Nom complet", kind: "fill", value: "Camille Moreau" },
      { field: 9, label: "Postuler maintenant", kind: "fill", value: "click" },
    ],
    {},
    document,
  );

  expect(submitted).toBe(0);
  expect(clickSpy).not.toHaveBeenCalled();
  expect(submitSpy).not.toHaveBeenCalled();
  expect(requestSpy).not.toHaveBeenCalled();
  expect(filled.find((f) => f.field === 9)).toEqual({ field: 9, unfilled: "changed" });
});

// A fictional Workday tenant's experience step: each date is a month input and a year input.
const WORKDAY = `
  <div data-automation-id="applyFlowMyExpPage">
    <h2>Mon expérience</h2>
    <label for="job">Intitulé du poste<abbr title="obligatoire">*</abbr></label>
    <input id="job" type="text" data-automation-id="jobTitle" aria-required="true">
    <label for="start-month">De<abbr title="obligatoire">*</abbr></label>
    <div data-automation-id="dateInputWrapper" role="group">
      <input id="start-month" type="text" role="spinbutton" data-automation-id="dateSectionMonth-input" aria-label="Mois" aria-required="true">
      <input type="text" role="spinbutton" data-automation-id="dateSectionYear-input" aria-label="Année" aria-required="true">
    </div>
    <label for="end-month">À</label>
    <div data-automation-id="dateInputWrapper" role="group">
      <input id="end-month" type="text" role="spinbutton" data-automation-id="dateSectionMonth-input" aria-label="Mois">
      <input type="text" role="spinbutton" data-automation-id="dateSectionYear-input" aria-label="Année">
    </div>
    <button type="button" data-automation-id="bottom-navigation-next-button">Enregistrer et continuer</button>
  </div>`;

test("readForm captures a Workday month/year pair as one month field, required by its label's mark", async () => {
  document.body.innerHTML = WORKDAY;

  expect(await readForm(document)).toEqual([
    { label: "Intitulé du poste", type: "text", required: true, options: [], section: null },
    { label: "De", type: "month", required: true, options: [], section: null },
    { label: "À", type: "month", required: false, options: [], section: null },
  ]);
});

test("a fill MM/YYYY on a Workday month field fills its month and year inputs; another value fills none", async () => {
  document.body.innerHTML = WORKDAY;
  const seen: string[] = [];
  document.addEventListener("input", (e) => seen.push((e.target as HTMLInputElement).value), true);
  const inputs = () => [...document.querySelectorAll<HTMLInputElement>('[role="spinbutton"]')].map((i) => i.value);
  const injected = new Function(`return (${fillForm.toString()})`)() as typeof fillForm;

  const filled = await injected([
    { field: 1, label: "De", kind: "fill", value: "03/2021" },
    { field: 2, label: "À", kind: "fill", value: "13/2024" },
  ]);

  expect((await readForm(document)).map((f) => [f.label, f.type])).toEqual([
    ["Intitulé du poste", "text"], ["De", "month"], ["À", "month"],
  ]);
  expect(inputs()).toEqual(["03", "2021", "", ""]);
  expect(seen).toEqual(["03", "2021"]);
  expect(filled).toEqual([
    { field: 0, value: "" },
    { field: 1, value: "03/2021" },
    { field: 2, unfilled: "bad_value" },
  ]);
  expect(await injected([{ field: 2, label: "À", kind: "choose", value: ["03/2024"] }])).toEqual([
    { field: 0, value: "" },
    { field: 1, value: "03/2021" },
    { field: 2, unfilled: "wrong_type" },
  ]);
});

// A form captured with 5 fields, served again with one field inserted at position 2.
const CAPTURED: FillAction[] = [
  { field: 0, label: "Nom complet", kind: "fill", value: "Camille Moreau" },
  { field: 1, label: "E-mail", kind: "fill", value: "camille.moreau@example.org" },
  { field: 2, label: "Téléphone", kind: "fill", value: "+33 6 00 00 00 00" },
  { field: 3, label: "CV", kind: "attach", value: "cv" },
  { field: 4, label: "Lettre", kind: "fill", value: "Mission data solide." },
];
const FILES = { cv: { name: "cv-camille.pdf", type: "application/pdf", base64: btoa("%PDF-1.4\n") } };
const served = (inserted: string) => {
  document.body.innerHTML = `<form>
    <label>Nom complet <input name="name"></label>
    <label>E-mail <input type="email" name="email"></label>
    ${inserted}
    <label>Téléphone <input type="tel" name="phone"></label>
    <label for="cv">CV</label><input id="cv" type="file" name="cv">
    <label for="why">Lettre</label><textarea id="why"></textarea>
  </form>`;
};

test("fillForm finds a planned field by its label when the fields moved, and reports its captured index", async () => {
  served(`<label>Ville <input name="city"></label>`);
  const filled = await fillForm(CAPTURED, FILES);

  expect((document.querySelector('input[type="tel"]') as HTMLInputElement).value).toBe("+33 6 00 00 00 00");
  expect((document.querySelector("#cv") as HTMLInputElement).files?.[0]?.name).toBe("cv-camille.pdf");
  expect((document.querySelector("#why") as HTMLTextAreaElement).value).toBe("Mission data solide.");
  expect((document.querySelector('input[name="city"]') as HTMLInputElement).value).toBe("");
  expect(filled).toEqual([
    { field: 0, value: "Camille Moreau" },
    { field: 1, value: "camille.moreau@example.org" },
    { field: 2, value: "+33 6 00 00 00 00" },
    { field: 3, file: "cv-camille.pdf" },
    { field: 4, value: "Mission data solide." },
  ]);
});

test("fillForm leaves a planned field changed when its label is on no field or on several, typing nothing", async () => {
  // "Téléphone" is now on two fields, neither at index 2.
  served(`<label>Ville <input name="city"></label><label>Téléphone <input name="mobile"></label>`);
  const plan = CAPTURED.map((a) => (a.field === 4 ? { ...a, label: "Motivation" } : a)); // on no field
  const filled = await fillForm(plan, FILES);

  const typed = ["input[name=city]", "input[name=mobile]", "input[type=tel]", "#why"]
    .map((selector) => (document.querySelector(selector) as HTMLInputElement).value);
  expect(typed).toEqual(["", "", "", ""]);
  expect(filled.filter((f) => f.field < 5)).toEqual([
    { field: 0, value: "Camille Moreau" },
    { field: 1, value: "camille.moreau@example.org" },
    { field: 2, unfilled: "changed" },
    { field: 3, file: "cv-camille.pdf" },
    { field: 4, unfilled: "changed" },
  ]);
});

test("fillForm targets only the application form when another shown form sits on the page", async () => {
  document.body.innerHTML = `
    <form action="/alerte/create">
      <label for="alert-email">E-mail</label><input id="alert-email" type="email" name="alert_email">
      <label><input id="alert-consent" type="checkbox" name="account"> Créer un compte</label>
    </form>
    <form action="/apply">
      <label for="name">Nom complet</label><input id="name" name="name">
      <label for="email">E-mail</label><input id="email" type="email" name="email">
      <label for="cv">CV</label><input id="cv" type="file" name="cv" hidden>
    </form>`;

  const fields = await readForm(document);
  expect(fields.map((f) => f.label)).toEqual(["Nom complet", "E-mail", "CV"]);

  const filled = await fillForm(
    [
      { field: 1, label: fields[1]?.label ?? "", kind: "fill", value: "camille.moreau@example.org" },
      { field: 2, label: fields[2]?.label ?? "", kind: "attach", value: "cv" },
    ],
    FILES,
    document,
  );

  expect((document.querySelector("#email") as HTMLInputElement).value).toBe("camille.moreau@example.org");
  expect((document.querySelector("#cv") as HTMLInputElement).files?.[0]?.name).toBe("cv-camille.pdf");
  expect((document.querySelector("#alert-email") as HTMLInputElement).value).toBe("");
  expect((document.querySelector("#alert-consent") as HTMLInputElement).checked).toBe(false);
  expect(filled).toEqual([
    { field: 0, value: "" },
    { field: 1, value: "camille.moreau@example.org" },
    { field: 2, file: "cv-camille.pdf" },
  ]);
});

// jsdom has no layout: the boxes are given by id, and scrollIntoView is recorded.
const SIZED = new Set<string>();
const scrolled: string[] = [];
let top = 0;

function layout() {
  SIZED.clear();
  scrolled.length = 0;
  top = 300;
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const sized = SIZED.has(this.id);
    return { width: sized ? 200 : 0, height: sized ? 20 : 0, top, bottom: top + 20, left: 0, right: 200 } as DOMRect;
  });
  Element.prototype.scrollIntoView = vi.fn(function (this: Element) {
    scrolled.push(this.id);
  });
  vi.stubGlobal("innerHeight", 800);
  vi.stubGlobal("innerWidth", 1200);
}

const PAIR = [
  { field: 0, label: "Nom complet", kind: "fill" as const, value: "Camille Moreau" },
  { field: 1, label: "E-mail", kind: "fill" as const, value: "camille.moreau@example.org" },
];
const TWO = `<label for="name">Nom complet</label><input id="name" name="name">
  <label for="email">E-mail</label><input id="email" type="email" name="email">`;

test("fillForm scrolls the first control it filled that has a box into view, and filledInView says so", async () => {
  layout();
  document.body.innerHTML = TWO;
  SIZED.add("email"); // "name" has no box: the first one seen is the next

  await fillForm(PAIR);

  expect(scrolled).toEqual(["email"]);
  expect(filledInView()).toBe(true);
  top = -400; // scrolled away above the window
  expect(filledInView()).toBe(false);
  top = 900; // below it
  expect(filledInView()).toBe(false);
});

test("filledInView is false when no control fillForm filled has a box, or the control left the page", async () => {
  layout();
  document.body.innerHTML = TWO;

  await fillForm(PAIR);
  expect(scrolled).toEqual([]);
  expect(filledInView()).toBe(false);

  SIZED.add("name");
  await fillForm(PAIR);
  expect(filledInView()).toBe(true);
  document.body.innerHTML = "";
  expect(filledInView()).toBe(false);
});

test("fillForm types nothing in a captcha's response field a fill plan names", async () => {
  document.body.innerHTML = `<form>
    <label for="name">Nom complet</label><input id="name" name="name">
    <textarea id="g-recaptcha-response" name="g-recaptcha-response"></textarea>
    <div class="h-captcha"><input name="token"></div></form>`;
  const actions = [
    { field: 0, label: "Nom complet", kind: "fill" as const, value: "Camille Moreau" },
    { field: 1, label: "g-recaptcha-response", kind: "fill" as const, value: "Mission data solide." },
    { field: 2, label: "token", kind: "fill" as const, value: "x" },
  ];

  const filled = await fillForm(actions);

  expect((document.querySelector("#name") as HTMLInputElement).value).toBe("Camille Moreau");
  expect((document.querySelector("#g-recaptcha-response") as HTMLTextAreaElement).value).toBe("");
  expect((document.querySelector('[name="token"]') as HTMLInputElement).value).toBe("");
  expect(filled).toEqual([
    { field: 0, value: "Camille Moreau" },
    { field: 1, unfilled: "changed" },
    { field: 2, unfilled: "changed" },
  ]);
});
