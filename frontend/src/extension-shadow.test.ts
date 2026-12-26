// The extension's reader (extension/forms.js), fill (fill.js) and marks (panel/page.js) on a fictional
// Northwind form of web components, as SmartRecruiters' (#1416): each lists the fields on its own, and one
// index is one control. In Chromium, with the real app: tests/test_code_fill_shadow.py.
import { beforeEach, expect, test } from "vitest";

import { fillFields, type FillAction } from "../../extension/fill.js";
import { readForm } from "../../extension/forms.js";
import { markField, markSlot } from "../../extension/panel/page.js";

const STYLE = "<style>label { color: red }</style>";
const PARTS: Record<string, string> = {
  "x-required": `${STYLE}<b><slot></slot></b><svg><style>i {}</style></svg><i>*</i>`,
  "x-text": `${STYLE}<label for="input"><x-required><slot></slot></x-required></label><input id="input">`,
  "x-row": `${STYLE}<label><slot></slot></label>`,
  "x-phone": `<button type="button">+33</button><div hidden><input type="search" placeholder="Rechercher un pays"></div>
    <input type="tel" required>`,
  "x-box": `<label><input type="checkbox"><slot></slot></label>`,
  "x-radio": `<label><input type="radio" name="contract"><slot></slot></label>`,
  "x-drop": `${STYLE}<input type="file" hidden><p>Choisissez un fichier</p>`,
  "x-title": `${STYLE}<h3><slot></slot></h3>`,
  "x-zone": `${STYLE}<label><input type="file" hidden>Choisissez un fichier</label>`,
  "x-bare": "<input name='token'>",
  "x-search": `${STYLE}<label for="skills">Compétences</label><div data-automation-id="multiSelectContainer"><ul></ul>
    <input id="skills" data-uxi-widget-type="selectinput"></div>`,
  "x-list": `<span id="name"><slot></slot></span><button type="button" aria-haspopup="listbox"
    aria-labelledby="name" aria-controls="options">Choisir</button>`,
  "x-button": `<button type="button"><slot></slot></button>`,
  "x-menu": `<button type="button" aria-haspopup="listbox" aria-controls="none"><slot></slot></button>`,
};
const CONSENT = "J'accepte la politique de confidentialité";
const APPLICATION = `${STYLE}
  <x-text>Nom complet</x-text>
  <x-row>Ville <input></x-row>
  <x-phone aria-label="Téléphone"></x-phone>
  <x-text>Employeur</x-text><x-text>Employeur</x-text>
  <x-search></x-search>
  <x-list>Pays</x-list>
  <label>Disponibilité <select><option value="">Choisir</option><option value="now">Immédiate</option></select></label>
  <fieldset><legend><x-required>Contrat</x-required></legend><x-radio>CDI</x-radio><x-radio>Freelance</x-radio></fieldset>
  <label for="cv">CV *</label><x-drop id="cv"></x-drop>
  <x-box>${CONSENT}</x-box>`;
// Each looks like a field, and is none of the candidate's.
const LEFT_ALONE = `<div class="g-recaptcha"><x-bare></x-bare></div><textarea name="h-captcha-response"></textarea>
  <input type="hidden" name="csrf"><div hidden><x-text>Métier</x-text></div><x-drop></x-drop><x-button>Envoyer</x-button>`;

const LABELS = ["Nom complet", "Ville", "Téléphone", "Employeur", "Employeur", "Compétences", "Pays",
  "Disponibilité", "Contrat", "CV", CONSENT];
const at = (label: string) => LABELS.indexOf(label);

for (const [name, html] of Object.entries(PARTS)) {
  customElements.define(name, class extends HTMLElement {
    connectedCallback() {
      if (!this.shadowRoot) this.attachShadow({ mode: "open" }).innerHTML = html;
    }
  });
}

// The page: the application in one shadow root, its parts in theirs. The search list's rows and the
// dropdown's options are drawn beside their control once asked, as such sites draw them.
let app: ShadowRoot;
const part = (name: string, nth = 0) => app.querySelectorAll(name)[nth]!.shadowRoot!;
const input = (name: string, nth = 0) => part(name, nth).querySelector<HTMLInputElement>("input:not([type=search])")!;
function draw(html = LEFT_ALONE + APPLICATION) {
  document.body.innerHTML = "<div></div>";
  app = document.querySelector("div")!.attachShadow({ mode: "open" });
  app.innerHTML = html;
}
function widgets() {
  const search = part("x-search"), list = part("x-list");
  const rows = (tree: ShadowRoot, attributes: string, labels: string[], pick: (label: string) => void) => {
    tree.querySelector("[role=listbox]")?.remove();
    tree.append(document.createRange().createContextualFragment(`<div role="listbox" ${attributes}>${
      labels.map((label) => `<div role="option"><x-required>${label}</x-required></div>`).join("")}</div>`));
    for (const row of tree.querySelectorAll<HTMLElement>("[role=option]")) {
      row.querySelector("x-required")!.shadowRoot!.querySelector("i")!.remove();
      row.addEventListener("click", () => { pick(row.textContent); tree.querySelector("[role=listbox]")?.remove(); });
    }
  };
  input("x-search").addEventListener("keyup", (event) => {
    if (event.key === "Enter") rows(search, 'data-automation-id="activeListContainer"', ["Python", "Python avancé"], (label) => {
      search.querySelector("ul")!.insertAdjacentHTML("beforeend", `<li data-automation-id="selectedItem">${STYLE}${label}</li>`);
      input("x-search").value = "";
    });
  });
  const button = list.querySelector("button")!;
  button.addEventListener("click", () => rows(list, 'id="options"', ["Belgique", "France"], (label) => { button.textContent = label; }));
  button.addEventListener("keydown", (event) => { if (event.key === "Escape") list.querySelector("[role=listbox]")?.remove(); });
}
beforeEach(() => { draw(); widgets(); });

// Chrome injects each function's source alone, without its module.
const alone = <T extends (...args: never[]) => unknown>(func: T) => new Function(`return (${func.toString()})`)() as T;
const [read, fill, slot, named] = [alone(readForm), alone(fillFields), alone(markSlot), alone(markField)];

const act = (kind: FillAction["kind"]) => ([field, value]: [number, string | string[]]) => ({ field, label: LABELS[field]!, kind, value });
const TEXTS: [number, string][] = [[0, "Camille Martin"], [1, "Lyon"], [2, "+33 6 00 00 00 00"], [4, "Pivoine Analytics"]];
const CHOICES: [number, string[]][] = [[5, ["Python"]], [6, ["France"]], [7, ["Immédiate"]], [8, ["CDI"]], [10, [CONSENT]]];
const ACTIONS: FillAction[] = [...TEXTS.map(act("fill")), ...CHOICES.map(act("choose")), act("attach")([9, "cv"])];
const FILES = { cv: { name: "CV_Camille_Martin.pdf", type: "application/pdf", base64: btoa("%PDF-1.4\n") } };

test("readForm gives each field in the order shown, with its label, type, required mark and options", async () => {
  const field = (label: string, type: string, required = false, options: string[] = []) => ({ label, type, required, options, section: null });

  expect(await read(null)).toEqual([
    field("Nom complet", "text", true), field("Ville", "text"), field("Téléphone", "phone", true),
    field("Employeur", "text", true), field("Employeur", "text", true), field("Compétences", "select"),
    field("Pays", "select", false, ["Belgique", "France"]), field("Disponibilité", "select", false, ["Immédiate"]),
    field("Contrat", "radio", true, ["CDI", "Freelance"]), field("CV", "file", true), field(CONSENT, "checkbox"),
  ]);
});

test("fillFields holds each value in the field readForm gave at that index, and in no other", async () => {
  const filled = await fill(null, ACTIONS, FILES);

  expect(filled).toEqual(ACTIONS.map(({ field }) => ({ field, result: "held" })));
  expect((await read(null, false, true)).map(({ value, file }) => file ?? value)).toEqual(["Camille Martin", "Lyon",
    "+33 6 00 00 00 00", "", "Pivoine Analytics", "", "France", "Immédiate", "CDI", "CV_Camille_Martin.pdf", CONSENT]);
  expect([input("x-text", 2).value, input("x-text", 3).value]).toEqual(["", "Pivoine Analytics"]); // two alike
  expect([...part("x-search").querySelectorAll("li")].map((row) => row.lastChild!.textContent)).toEqual(["Python"]);
  expect(input("x-drop").files).toHaveLength(0); // no label shown: not the CV's
  expect(input("x-drop", 1).files![0]!.name).toBe("CV_Camille_Martin.pdf");
});

test.each([["title", "not_held", ["", ""]], ["id", "held", ["", "Pivoine Analytics"]]])(
  "a field drawn again is found by its hosts' ids, never by the one its root shares with another's (%s)", async (attribute, result, values) => {
    draw(`<x-text>Nom complet</x-text><x-text ${attribute}="e1">Employeur</x-text><x-text ${attribute}="e2">Employeur</x-text>`);
    input("x-text").addEventListener("input", () => { // the page draws both employers again
      for (const host of [...app.querySelectorAll("x-text")].slice(1)) host.replaceWith(host.cloneNode(true));
    });

    const filled = await fill(null, [ACTIONS[0]!, { ...ACTIONS[3]!, field: 2 }], {});

    expect(filled.map((action) => action.result)).toEqual(["held", result]);
    expect([input("x-text", 1).value, input("x-text", 2).value]).toEqual(values);
  });

const zone = (title: string, more = "") => `<div><x-title>${title}</x-title>${more}<div><x-zone></x-zone></div></div>`;
const IMPORT = "Postulez facilement", EASY = zone(IMPORT), OWN = "Choisissez un fichier";
test.each<[string, string, [string, boolean][]]>([
  ["each under its heading", EASY + zone("CV *"), [[IMPORT, false], ["CV", true]]],
  ["a hidden heading beside", EASY + zone("CV", "<h4 hidden>Import</h4>"), [[IMPORT, false], ["CV", false]]],
  ["a hidden third", `${EASY}${zone("CV")}<div hidden>${EASY}</div>`, [[IMPORT, false], ["CV", false]]],
  ["required by its own label", `<div><h3>CV</h3><label>Fichier * <input type="file"></label></div>
    <div><h3>Lettre</h3><label>Fichier <input type="file"></label></div>`, [["CV", true], ["Lettre", false]]],
  ["alone under a heading", zone("CV *"), [[OWN, false]]],
  ["the other hidden", `<div hidden>${EASY}</div>${zone("CV *")}`, [[OWN, false]]],
  ["labels that differ", `${EASY}<div><h3>Documents</h3><label>CV <input type="file"></label></div>`, [[OWN, false], ["CV", false]]],
  ["two headings in one block", EASY + zone("CV *", "<h4>Formats</h4>"), [[IMPORT, false], [OWN, false]]],
  ["two under one heading", "<h3>CV *</h3><x-zone></x-zone><x-zone></x-zone>", [[OWN, false], [OWN, false]]],
])("file inputs sharing a label are named by their block's one heading, any other by its own label (%s)", async (_, html, expected) => {
  draw(html);
  const last = expected.length - 1;

  expect((await read(null)).map(({ label, required }) => [label, required])).toEqual(expected);
  const filled = await fill(null, [{ field: last, label: expected[last]![0], kind: "attach", value: "cv" }], FILES);
  expect(filled).toEqual([{ field: last, result: "held" }]);
  expect((await read(null, false, true)).map(({ file }) => file)).toEqual(expected.map((_, i) => (i === last ? FILES.cv.name : null)));
});

test("markSlot and markField mark the control readForm gives at that index, and clear the one before", () => {
  const outlined = () => LABELS.map((_, index) => nodes()[index]!.style.outline !== "").flatMap((on, index) => (on ? [index] : []));
  const nodes = (): HTMLElement[] => [input("x-text", 1), app.querySelector("x-row input")!, input("x-phone", 0),
    input("x-text", 2), input("x-text", 3), input("x-search"), part("x-list").querySelector("button")!,
    app.querySelector("select")!, input("x-radio"), input("x-drop", 1), input("x-box")];

  for (const index of LABELS.keys()) {
    expect(slot(null, index, true, true)).toBe(true);
    expect(outlined()).toEqual([index]);
    nodes()[index]!.focus();
    if (index !== at("CV")) expect(slot(null, null, false, true)).toBe(index); // the box clicked
  }
  expect(slot(null, at("CV"), true)).toBe(true);
  expect(slot(null, at("Ville"), true)).toBe(false); // a text field is no slot
  for (const label of ["Nom complet", "Ville", "Téléphone", "Employeur", "CV", CONSENT]) {
    expect(named(null, label, true)).not.toBeNull();
    expect(outlined()).toEqual([at(label)]);
  }
});

test("a captcha's response, a hidden input, a closed country list's search box and a send button are left alone", async () => {
  draw(`${LEFT_ALONE}<x-phone aria-label="Téléphone"></x-phone><x-menu>Postuler</x-menu>`);
  const clicks: string[] = [];
  for (const name of ["x-button", "x-menu"]) part(name).querySelector("button")!.addEventListener("click", () => clicks.push(name));

  expect((await read(null)).map(({ label }) => label)).toEqual(["Téléphone", "Postuler"]);
  const wrong: FillAction[] = ["Rechercher un pays", "token", "h-captcha-response", "csrf", "Métier"].map((label, field) =>
    ({ field, label, kind: "fill", value: "Camille Martin" }));
  const filled = await fill(null, [...wrong, { field: 1, label: "Postuler", kind: "choose", value: ["CDI"] }], {});

  expect(new Set(filled.map(({ result }) => result))).toEqual(new Set(["not_held"]));
  expect(clicks).toEqual([]);
  expect([...["x-bare", "x-phone", "x-text"].map((name) => input(name).value), part("x-phone").querySelector("input")!.value])
    .toEqual(["", "", "", ""]);
}, 10_000);

test("while a fill runs, a send the page starts in a shadow root is cancelled, by a click or a submit; after it, none is", async () => {
  draw(`<x-text>Nom complet</x-text><x-button>Envoyer</x-button><form><input name="ville"></form>`);
  const sent: string[] = [], form = app.querySelector("form")!, send = part("x-button").querySelector("button")!;
  const starts = () => { send.click(); form.requestSubmit(); };
  send.addEventListener("click", () => sent.push("click"));
  form.addEventListener("submit", (event) => { event.preventDefault(); sent.push("submit"); });
  input("x-text").addEventListener("input", starts);

  expect(await fill(null, [ACTIONS[0]!], {})).toEqual([{ field: 0, result: "held" }]);
  expect(sent).toEqual([]);
  starts();
  expect(sent).toEqual(["click", "submit"]);
});

test("two radio groups with one inner name, each in its own shadow root, stay two fields", async () => {
  draw(`<div></div><div></div>`);
  const groups = [...app.querySelectorAll("div")].map((host) => {
    const tree = host.attachShadow({ mode: "open" });
    tree.innerHTML = `<label><input type="radio" name="answer">Oui</label><label><input type="radio" name="answer">Non</label>`;
    return [...tree.querySelectorAll("input")];
  });
  const ticked = () => groups.map((radios) => radios.map((radio) => radio.checked));

  expect((await read(null)).map(({ options }) => options)).toEqual([["Oui", "Non"], ["Oui", "Non"]]);
  const filled = await fill(null, [{ field: 1, label: "answer", kind: "choose", value: ["Non"] }], {});
  expect(filled).toEqual([{ field: 1, result: "held" }]);
  expect(ticked()).toEqual([[false, false], [false, true]]);
  expect(slot(null, 1, true, true)).toBe(true);
  expect(groups.map(([first]) => first!.style.outline !== "")).toEqual([false, true]);
});

test.each([
  ["a click", (form: HTMLFormElement) => form.querySelector("button")!.click()],
  ["a later submit", (form: HTMLFormElement) => queueMicrotask(() => form.requestSubmit())],
])("a submit in a shadow root drawn during an action is cancelled (%s)", async (_, start) => {
  draw("<x-text>Nom complet</x-text>");
  let form: HTMLFormElement | undefined, sent = 0;
  input("x-text").addEventListener("input", () => {
    const host = app.appendChild(document.createElement("div"));
    host.attachShadow({ mode: "open" }).innerHTML = "<form><button>OK</button></form>";
    form = host.shadowRoot!.querySelector("form")!;
    form.addEventListener("submit", (event) => { sent += 1; event.preventDefault(); });
    start(form);
  });

  await fill(null, [ACTIONS[0]!], {});

  expect(sent).toBe(0);
  form!.requestSubmit(); // after the fill, none is cancelled
  expect(sent).toBe(1);
});

test("a list opened to be read starts no submit in its shadow root", async () => {
  draw(`<form><button aria-haspopup="listbox" aria-controls="list">Pays</button><ul id="list"><li role="option">France</li></ul></form>`);
  let submits = 0;
  app.querySelector("form")!.addEventListener("submit", (event) => { submits += event.defaultPrevented ? 0 : 1; event.preventDefault(); });

  expect(await read(null)).toMatchObject([{ label: "Pays", options: ["France"] }]);
  expect(submits).toBe(0);
});

test("a flat block's save button in a shadow root is found between two blocks, and only that one is clicked", async () => {
  const label = "Expérience - Employeur", block = `<x-row>${label} <input></x-row>`, save = "<x-button>Enregistrer</x-button>";
  draw([save, save, save].join(block));
  const clicks: number[] = [], [, second] = app.querySelectorAll<HTMLInputElement>("x-row input");
  let saved = false;
  second!.addEventListener("input", () => { if (!saved) second!.value = ""; }); // refuses until the first is saved
  for (const nth of [0, 1, 2]) part("x-button", nth).querySelector("button")!.addEventListener("click", () => { clicks.push(nth); saved = true; });

  const filled = await fill(null, [0, 1].map((field) => ({ field, label, kind: "fill", value: "Pivoine Analytics" })), {});

  expect(filled.map(({ result }) => result)).toEqual(["held", "held"]);
  expect(clicks).toEqual([1]);
});
