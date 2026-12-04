// The ApplAI extension's form reader (extension/forms.js) on a fictional form. The extension has
// no DOM library, so the frontend's jsdom runs this test.
import { afterEach, expect, test, vi } from "vitest";

import { readForm, readText } from "../../extension/forms.js";
import { hideOverlay, showOverlay } from "../../extension/overlay.js";

const FORM = `
  <form action="/apply" method="post">
    <input type="hidden" name="token" value="x">
    <label for="name">Nom complet *</label><input id="name" name="name" required>
    <label>E-mail <input type="email" name="email" aria-required="true"></label>
    <input type="tel" name="phone" aria-label="Téléphone">
    <label for="cv">CV</label><input id="cv" type="file" name="cv" required>
    <label>Disponibilité
      <select name="start"><option value="">Choisir</option><option>Immédiate</option><option>Sous 3 mois</option></select>
    </label>
    <fieldset><legend>Contrat souhaité</legend>
      <label><input type="radio" name="contract" value="cdi" required> CDI</label>
      <label><input type="radio" name="contract" value="freelance"> Freelance</label>
    </fieldset>
    <label for="why">Pourquoi Pivoine Analytics ?</label><textarea id="why" required></textarea>
    <label><input type="checkbox" name="consent"> J'accepte la politique de confidentialité</label>
    <button type="submit">Envoyer</button>
  </form>`;

afterEach(() => vi.restoreAllMocks());

test("it reads each control's label, type, whether it is required, and its options", async () => {
  document.body.innerHTML = FORM;

  expect(await readForm(document)).toEqual([
    { label: "Nom complet", type: "text", required: true, options: [] },
    { label: "E-mail", type: "email", required: true, options: [] },
    { label: "Téléphone", type: "phone", required: false, options: [] },
    { label: "CV", type: "file", required: true, options: [] },
    { label: "Disponibilité", type: "select", required: false, options: ["Immédiate", "Sous 3 mois"] },
    { label: "Contrat souhaité", type: "radio", required: true, options: ["CDI", "Freelance"] },
    { label: "Pourquoi Pivoine Analytics ?", type: "textarea", required: true, options: [] },
    { label: "J'accepte la politique de confidentialité", type: "checkbox", required: false, options: [] },
  ].map((field) => ({ ...field, section: null }))); // none is in an add-another section
});

test("it reads a password input as type password, not text", async () => {
  document.body.innerHTML = `<form><label>E-mail <input type="email" name="email"></label>
    <label>Mot de passe <input type="password" name="password"></label></form>`;

  expect((await readForm(document)).map(({ label, type }) => ({ label, type }))).toEqual([
    { label: "E-mail", type: "email" },
    { label: "Mot de passe", type: "password" },
  ]);
});

test("it lists only what ApplAI accepts: a label of 1000 characters at most, never empty", async () => {
  document.body.innerHTML = `<label for="a">*</label><input id="a" name="code">
    <label for="b">${"x".repeat(1200)}</label><input id="b" name="long">`;

  expect((await readForm(document)).map((field) => field.label.length)).toEqual(["code".length, 1000]);
});

test("on a form with no dropdown, it never dispatches an input, click or submit event, and runs alone as Chrome sends it", async () => {
  document.body.innerHTML = FORM;
  const events: string[] = [];
  for (const type of ["input", "change", "click", "submit", "keydown", "focus", "focusin"]) {
    document.addEventListener(type, () => events.push(type), true);
  }
  const acts = [
    vi.spyOn(HTMLElement.prototype, "click"),
    vi.spyOn(HTMLElement.prototype, "focus"),
    vi.spyOn(HTMLFormElement.prototype, "submit"),
    vi.spyOn(HTMLFormElement.prototype, "requestSubmit"),
    vi.spyOn(EventTarget.prototype, "dispatchEvent"),
  ];
  // Chrome injects the function's source alone, without its module: no helper outside it.
  const injected = new Function(`return (${readForm.toString()})`)() as typeof readForm;

  expect(await injected()).toHaveLength(8); // the page's own document, as in Chrome
  expect(events).toEqual([]);
  for (const act of acts) expect(act).not.toHaveBeenCalled();
  expect((document.querySelector("#name") as HTMLInputElement).value).toBe("");
});

test("with values, it reads what each control shows, a file by its name, and still acts on nothing", async () => {
  document.body.innerHTML = `${FORM}<button type="button" aria-haspopup="listbox" aria-label="Pays">France</button>`;
  const set = (selector: string, prop: string, value: unknown) =>
    Object.defineProperty(document.querySelector(selector), prop, { value });
  set("#name", "value", "Camille Martin");
  set("#cv", "files", [new File([""], "CV_Camille_Martin.pdf")]);
  (document.querySelector('select[name="start"]') as HTMLSelectElement).value = "Sous 3 mois";
  set('input[value="freelance"]', "checked", true);
  set('input[name="consent"]', "checked", true);
  const events: string[] = [];
  for (const type of ["input", "change", "click", "submit", "keydown", "focus"]) {
    document.addEventListener(type, () => events.push(type), true);
  }
  const acts = [vi.spyOn(HTMLElement.prototype, "click"), vi.spyOn(HTMLElement.prototype, "focus")];

  const read = await readForm(document, false, true);

  expect(read.map(({ label, value, file }) => ({ label, value, file }))).toEqual([
    { label: "Nom complet", value: "Camille Martin" },
    { label: "E-mail", value: "" },
    { label: "Téléphone", value: "" },
    { label: "CV", file: "CV_Camille_Martin.pdf" },
    { label: "Disponibilité", value: "Sous 3 mois" },
    { label: "Contrat souhaité", value: "Freelance" },
    { label: "Pourquoi Pivoine Analytics ?", value: "" },
    { label: "J'accepte la politique de confidentialité", value: "J'accepte la politique de confidentialité" },
    { label: "Pays", value: "France" },
  ]);
  expect(events).toEqual([]);
  for (const act of acts) expect(act).not.toHaveBeenCalled();
});

// A form drawn by a custom widget: no standard control, part of it in a shadow DOM.
const WIDGET = `
  <h1>Data engineer chez Pivoine Analytics</h1>
  <script>window.tracking = "x";</script>
  <div role="form">
    <div class="question">Nom complet *</div><div role="textbox" contenteditable aria-label="Votre nom"></div>
    <div hidden>Texte masqué</div><div aria-hidden="true">Décor</div>
    <pivoine-upload></pivoine-upload>
    <div role="button">Envoyer</div>
  </div>`;

test("with no control, it reads the page's visible text, its shadow DOM's too, and nothing else", async () => {
  document.body.innerHTML = WIDGET;
  const host = document.querySelector("pivoine-upload") as HTMLElement;
  host.attachShadow({ mode: "open" }).innerHTML = "<label>CV *</label><span>PDF, 2 Mo maximum</span>";
  const events: string[] = [];
  for (const type of ["input", "change", "click", "submit", "keydown", "focus", "focusin"]) {
    document.addEventListener(type, () => events.push(type), true);
  }
  const acts = [
    vi.spyOn(HTMLElement.prototype, "click"),
    vi.spyOn(HTMLElement.prototype, "focus"),
    vi.spyOn(EventTarget.prototype, "dispatchEvent"),
  ];
  const injected = new Function(`return (${readText.toString()})`)() as typeof readText;

  expect(await readForm(document)).toEqual([]);
  expect(injected()).toBe(
    "Data engineer chez Pivoine Analytics Nom complet * Votre nom CV * PDF, 2 Mo maximum Envoyer",
  );
  expect(events).toEqual([]);
  for (const act of acts) expect(act).not.toHaveBeenCalled();
});

test("it sends at most what ApplAI accepts: 20000 characters", () => {
  document.body.innerHTML = `<p>${"Pivoine ".repeat(4000)}</p>`;

  expect(readText(document)).toHaveLength(20000);
});

// The frame the extension draws on a tab it uses (extension/overlay.js).
test("a page with the overlay gives the same fields and text as without it", async () => {
  document.body.innerHTML = FORM;
  const [fields, text] = [await readForm(document), readText(document)];

  showOverlay(document);

  expect(document.getElementById("applai-overlay")).not.toBeNull();
  expect(await readForm(document)).toEqual(fields);
  expect(await readForm(document)).toHaveLength(8);
  expect(readText(document)).toBe(text);
  expect(readText(document)).not.toContain("ApplAI");
  hideOverlay(document);
});

test("the overlay is a 4 px green frame and a label that catch no click, and one call removes it", () => {
  document.body.innerHTML = FORM;
  const attach = vi.spyOn(Element.prototype, "attachShadow");

  showOverlay(document);
  showOverlay(document); // asked again: still one frame

  const host = document.getElementById("applai-overlay") as HTMLElement;
  const shadow = attach.mock.results.at(-1)?.value as ShadowRoot;
  const frame = shadow.children[0] as HTMLElement;
  const label = shadow.children[1] as HTMLElement;
  expect(document.querySelectorAll("#applai-overlay")).toHaveLength(1);
  expect(host.style.position).toBe("fixed");
  expect(host.style.pointerEvents).toBe("none");
  expect(host.shadowRoot).toBeNull(); // closed: the page's scripts do not reach in
  expect(frame.style.pointerEvents).toBe("none");
  expect(frame.style.borderWidth).toBe("4px");
  expect(frame.style.borderColor).toBe("rgb(30, 142, 62)"); // #1e8e3e
  expect(label.textContent).toBe("ApplAI is using this tab");
  expect(label.style.pointerEvents).toBe("none");
  expect(label.style.top).toBe("4px");
  expect(label.style.right).toBe("4px");
  expect(document.body.textContent).not.toContain("ApplAI");

  hideOverlay(document);

  expect(document.getElementById("applai-overlay")).toBeNull();
});

test("the overlay runs alone as Chrome sends it", () => {
  document.body.innerHTML = FORM;
  const show = new Function(`return (${showOverlay.toString()})`)() as typeof showOverlay;
  const hide = new Function(`return (${hideOverlay.toString()})`)() as typeof hideOverlay;

  show();
  expect(document.getElementById("applai-overlay")).not.toBeNull();
  hide();
  expect(document.getElementById("applai-overlay")).toBeNull();
});

test("readForm skips controls inside a hidden or aria-hidden ancestor", async () => {
  document.body.innerHTML = `<form action="/apply">
    <label for="name">Nom complet</label><input id="name" name="name">
    <div hidden><label for="job">Métier</label><input id="job" name="Job.JobCriterionUri"></div>
    <div aria-hidden="true"><label for="loc">Localité</label><input id="loc" name="Location.Uri"></div>
  </form>`;

  expect((await readForm(document)).map((f) => f.label)).toEqual(["Nom complet"]);
});

test("readForm keeps a hidden file input whose label is shown", async () => {
  document.body.innerHTML = `<form action="/apply">
    <label for="cv">CV</label><input id="cv" type="file" name="cv" hidden>
  </form>`;

  expect(await readForm(document)).toEqual([
    { label: "CV", type: "file", required: false, options: [], section: null },
  ]);
});

test("with several forms and only one holding a file input, readForm lists only that form's fields", async () => {
  document.body.innerHTML = `
    <form action="/apply">
      <label for="name">Nom complet</label><input id="name" name="name">
      <label for="email">E-mail</label><input id="email" type="email" name="email">
      <label for="cv">CV</label><input id="cv" type="file" name="cv">
    </form>
    <form action="/alerte/create">
      <label for="alert-email">E-mail alerte</label><input id="alert-email" type="email" name="alert_email">
      <label><input type="checkbox" name="account"> Créer un compte</label>
    </form>`;

  expect((await readForm(document)).map((f) => [f.label, f.type])).toEqual([
    ["Nom complet", "text"],
    ["E-mail", "email"],
    ["CV", "file"],
  ]);
});

test("with several forms and no file input in either, readForm lists every shown field", async () => {
  document.body.innerHTML = `
    <form action="/apply">
      <label for="name">Nom complet</label><input id="name" name="name">
      <label for="email">E-mail</label><input id="email" type="email" name="email">
    </form>
    <form action="/alerte/create">
      <label for="alert-email">E-mail alerte</label><input id="alert-email" type="email" name="alert_email">
      <label><input type="checkbox" name="account"> Créer un compte</label>
    </form>`;

  expect((await readForm(document)).map((f) => f.label)).toEqual([
    "Nom complet", "E-mail", "E-mail alerte", "Créer un compte",
  ]);
});

const QUESTIONS = `
  <label for="name">Nom complet</label><input id="name" name="name">
  <label for="why">Pourquoi Pivoine Analytics ?</label><textarea id="why"></textarea>`;

test.each(["g-recaptcha-response", "h-captcha-response", "cf-turnstile-response"])(
  "it never reads a captcha's %s control, named or with that id, shown or not",
  async (name) => {
    document.body.innerHTML = `<form>${QUESTIONS}
      <textarea name="${name}" style="display: block"></textarea>
      <textarea id="${name}"></textarea></form>`;

    expect((await readForm(document)).map((field) => field.label)).toEqual([
      "Nom complet", "Pourquoi Pivoine Analytics ?",
    ]);
  },
);

test("it never reads a control inside a captcha's element", async () => {
  document.body.innerHTML = `<form>${QUESTIONS}
    <div class="g-recaptcha"><input name="token-a"></div>
    <div class="h-captcha"><textarea name="token-b"></textarea></div></form>`;

  expect((await readForm(document)).map((field) => field.label)).toEqual([
    "Nom complet", "Pourquoi Pivoine Analytics ?",
  ]);
});
