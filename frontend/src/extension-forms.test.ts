// The applAI extension's form reader (extension/forms.js) on a fictional form. The extension has
// no DOM library, so the frontend's jsdom runs this test.
import { afterEach, expect, test, vi } from "vitest";

import { readForm } from "../../extension/forms.js";
import { hideOverlay, showNotice, showOverlay } from "../../extension/background/overlay.js";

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

test("it lists only what applAI accepts: a label of 1000 characters at most, never empty", async () => {
  document.body.innerHTML = `<label for="a">*</label><input id="a" name="code">
    <label for="b">${"x".repeat(1200)}</label><input id="b" name="long">`;

  expect((await readForm(document)).map((field) => field.label.length)).toEqual(["code".length, 1000]);
});

test("it flags a field with no name yet, never one named by its name or placeholder, nor in a read of the values", async () => {
  document.body.innerHTML = `<input name="email" type="email"><input placeholder="text"><input name="text">
    <input><input type="email"><label for="a">*</label><input id="a"><textarea></textarea><input type="file">`;

  expect((await readForm(document)).map(({ label, unnamed }) => [label, unnamed ?? false])).toEqual([
    ["email", false], ["text", false], ["text", false],
    ["text", true], ["email", true], ["text", true], ["textarea", true], ["file", true],
  ]);
  // Read before a send, applAI takes no other key (applai.form.validation.FieldShown).
  expect((await readForm(document, false, true)).filter((field) => "unnamed" in field)).toEqual([]);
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
  const acts = [vi.spyOn(HTMLElement.prototype, "click"), vi.spyOn(HTMLElement.prototype, "focus"),
    vi.spyOn(EventTarget.prototype, "dispatchEvent")];

  const read = await readForm(document, false, true);

  const consent = "J'accepte la politique de confidentialité";
  expect(read.map(({ value, file }) => file ?? value)).toEqual(
    ["Camille Martin", "", "", "CV_Camille_Martin.pdf", "Sous 3 mois", "Freelance", "", consent, "France"]);
  expect(read.at(-1)?.label).toBe("Pays");
  for (const act of acts) expect(act).not.toHaveBeenCalled();
});

test("a file input taking several files is read as multiple, and with values gives every file's name", async () => {
  document.body.innerHTML = `<form><label for="cv">CV</label><input id="cv" type="file" name="cv">
    <label for="docs">Déposer des fichiers</label><input id="docs" type="file" name="docs" multiple></form>`;
  const both = [new File([""], "CV_Camille_Martin.pdf"), new File([""], "Lettre_de_motivation_Camille_Martin.pdf")];
  Object.defineProperty(document.querySelector("#docs"), "files", { value: both });

  expect((await readForm(document)).map(({ label, multiple }) => ({ label, multiple }))).toEqual([
    { label: "CV", multiple: undefined },
    { label: "Déposer des fichiers", multiple: true },
  ]);
  expect((await readForm(document, false, true)).map(({ file }) => file)).toEqual(
    [null, "CV_Camille_Martin.pdf, Lettre_de_motivation_Camille_Martin.pdf"]);
});

test("a text box's maxlength is read as its max_chars, and no other field has one", async () => {
  document.body.innerHTML = `<form><label>Lettre de motivation <textarea maxlength="900"></textarea></label>
    <label>Poste <input name="job" maxlength="80"></label><label>Pourquoi ? <textarea></textarea></label>
    <label>E-mail <input type="email" maxlength="60"></label><label>Vide <textarea maxlength="0"></textarea></label></form>`;

  expect((await readForm(document)).map(({ label, max_chars }) => [label, max_chars])).toEqual([
    ["Lettre de motivation", 900], ["Poste", 80], ["Pourquoi ?", undefined], ["E-mail", undefined], ["Vide", undefined],
  ]);
});

// The frame the extension draws on a tab it uses (extension/background/overlay.js).
test("a page with the overlay gives the same fields as without it", async () => {
  document.body.innerHTML = FORM;
  const fields = await readForm(document);

  showOverlay("applAI utilise cet onglet", document);

  expect(document.getElementById("applai-overlay")).not.toBeNull();
  expect(await readForm(document)).toEqual(fields);
  expect(await readForm(document)).toHaveLength(8);
  hideOverlay(document);
});

test("the overlay is a 4 px green frame and a label that catch no click, and one call removes it", () => {
  document.body.innerHTML = FORM;
  const attach = vi.spyOn(Element.prototype, "attachShadow");

  showOverlay("applAI is using this tab", document);
  showOverlay("applAI is using this tab", document); // asked again: still one frame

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
  expect(label.textContent).toBe("applAI is using this tab");
  expect(label.style.pointerEvents).toBe("none");
  expect(label.style.top).toBe("4px");
  expect(label.style.right).toBe("4px");
  expect(document.body.textContent).not.toContain("applAI");

  hideOverlay(document);

  expect(document.getElementById("applai-overlay")).toBeNull();
});

test("the overlay runs alone as Chrome sends it", () => {
  document.body.innerHTML = FORM;
  const show = new Function(`return (${showOverlay.toString()})`)() as typeof showOverlay;
  const hide = new Function(`return (${hideOverlay.toString()})`)() as typeof hideOverlay;

  show("applAI utilise cet onglet");
  expect(document.getElementById("applai-overlay")).not.toBeNull();
  hide();
  expect(document.getElementById("applai-overlay")).toBeNull();
});

test("the copilot frame shows its own label, and still catches no click", () => {
  document.body.innerHTML = FORM;
  const attach = vi.spyOn(Element.prototype, "attachShadow");
  const show = new Function(`return (${showOverlay.toString()})`)() as typeof showOverlay;

  show("applAI remplit cet onglet · Attends la fin pour modifier"); // as Chrome runs it, with its args

  const host = document.getElementById("applai-overlay") as HTMLElement;
  const shadow = attach.mock.results.at(-1)?.value as ShadowRoot;
  const frame = shadow.children[0] as HTMLElement;
  const label = shadow.children[1] as HTMLElement;
  expect(label.textContent).toBe("applAI remplit cet onglet · Attends la fin pour modifier");
  for (const el of [host, frame, label]) expect(el.style.pointerEvents).toBe("none");
  hideOverlay(document);
});

test("the notice of a cancelled click shows once, alone as Chrome sends it, changes no field, catches no click, and goes", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  document.body.innerHTML = FORM;
  const page = document.body.innerHTML, fields = await readForm(document);
  const attach = vi.spyOn(Element.prototype, "attachShadow");
  const show = new Function(`return (${showNotice.toString()})`)() as typeof showNotice;

  show("applAI a bloqué ton clic");
  show("applAI a bloqué ton clic"); // from another of the page's frames

  const [host, ...more] = document.querySelectorAll<HTMLElement>("#applai-notice");
  const note = (attach.mock.results.at(-1)?.value as ShadowRoot).children[0] as HTMLElement;
  expect([more, note.textContent, host?.shadowRoot]).toEqual([[], "applAI a bloqué ton clic", null]);
  expect([host?.style.pointerEvents, note.style.pointerEvents]).toEqual(["none", "none"]);
  expect([document.body.innerHTML, await readForm(document)]).toEqual([page, fields]);
  vi.advanceTimersByTime(12_000);
  expect(document.getElementById("applai-notice")).toBeNull();
  vi.useRealTimers();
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
