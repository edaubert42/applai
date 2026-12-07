// The ApplAI extension's reader (extension/forms.js) on a fictional page built like Workday's
// dropdowns and search-selects.
import { afterEach, expect, test, vi } from "vitest";

import { readForm } from "../../extension/forms.js";

// A fictional Workday tenant's step: a dropdown button and a search-select, whose options it draws
// only once opened, 30 ms later, as these sites fetch them; Escape or a pick removes the list.
const STEP = `
  <form action="/apply" method="post">
    <h2>Mes informations</h2>
    <label for="country">Pays<abbr title="obligatoire">*</abbr></label>
    <button id="country" type="button" aria-haspopup="listbox" aria-controls="country-list"
      aria-label="Pays Sélectionnez une valeur Obligatoire">Sélectionnez une valeur</button>
    <label for="source">Comment avez-vous connu cette offre ?</label>
    <div data-automation-id="multiSelectContainer"><ul id="picked"></ul>
      <input id="source" type="text" role="combobox" aria-controls="source-list" placeholder="Rechercher"></div>
    <label for="city">Ville</label><input id="city" name="city">
    <button id="hidden" type="button" hidden aria-haspopup="listbox" aria-controls="hidden-list">Masqué</button>
    <ul role="listbox"><li id="decoy" role="option">France</li></ul>
    <button type="submit">Enregistrer et continuer</button>
  </form>`;
const LISTS: Record<string, string[]> = {
  "country-list": ["France", "Belgique", "Suisse"],
  "source-list": ["Site carrière", "Réseaux sociaux", "Salon"], // first level: each opens its own
  "hidden-list": ["Masquée"],
  "send-list": ["Postuler via LinkedIn", "Lyon"],
};

function tenant(page = STEP) {
  document.body.innerHTML = page;
  const site = { clicked: [] as string[], keys: [] as string[], submits: 0 };
  const form = document.querySelector("form")!;
  form.addEventListener("submit", (e) => { if (!e.defaultPrevented) site.submits += 1; e.preventDefault(); });
  document.addEventListener("click", (e) => {
    const el = e.target as HTMLElement;
    site.clicked.push(el.id || (el.textContent ?? "").trim());
  }, true);
  const close = () => document.querySelectorAll("[role=listbox][id]").forEach((list) => list.remove());
  const open = (id: string, pick: (label: string) => void) => LISTS[id] && setTimeout(() => {
    close();
    const list = document.createElement("ul");
    list.id = id;
    list.setAttribute("role", "listbox");
    for (const label of LISTS[id]!) {
      const option = document.createElement("li");
      option.setAttribute("role", "option");
      option.textContent = label;
      option.addEventListener("click", () => { pick(label); close(); form.requestSubmit(); });
      list.append(option);
    }
    document.body.append(list);
  }, 30);
  for (const button of document.querySelectorAll<HTMLButtonElement>("button[aria-haspopup]")) {
    button.addEventListener("click", () => open(button.getAttribute("aria-controls")!, (label) => {
      button.textContent = label;
    }));
  }
  const input = document.querySelector<HTMLInputElement>("#source");
  input?.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && document.activeElement === input) {
      open("source-list", (label) => document.querySelector("#picked")!.append(label));
    }
  });
  document.addEventListener("keydown", (e) => {
    site.keys.push(`${e.key}:${(e.target as HTMLElement).id}`);
    if (e.key === "Escape") close();
  });
  return site;
}

// Chrome injects each function's source alone, without its module.
const inject = <T,>(func: T) => new Function(`return (${String(func)})`)() as T;
const lists = () => document.querySelectorAll("[role=listbox][id]").length;

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

// A fictional Greenhouse board's step: dropdowns drawn as comboboxes that ignore the keyboard and
// load their options 30 ms after a mouse press on the input (aria-controls is set once open), and
// file fields named by their group, whose own label is the button's « Joindre ».
const BOARD = `
  <form action="/apply" method="post">
    <label id="country-label" for="country">Pays *</label>
    <div class="select__control"><input id="country" type="text" role="combobox" aria-haspopup="true"
      aria-expanded="false" aria-labelledby="country-label"></div>
    <label id="level-label" for="level">Niveau de français</label>
    <div class="select__control"><input id="level" type="text" role="combobox" aria-haspopup="true"
      aria-expanded="false" aria-labelledby="level-label"></div>
    <div role="group" aria-labelledby="cv-label"><h3 id="cv-label">CV *</h3>
      <label for="cv">Joindre</label><input id="cv" type="file" class="visually-hidden"></div>
    <fieldset><legend>Lettre de motivation</legend>
      <button type="button" id="attach">Joindre</button><input id="letter" type="file" class="visually-hidden"></fieldset>
    <button id="send" type="submit">Envoyer ma candidature</button>
  </form>`;
const CHOICES: Record<string, string[]> = { country: ["France", "Belgique"], level: ["B2", "C1"] };

function board() {
  document.body.innerHTML = BOARD;
  const site = { pressed: [] as string[], clicked: [] as string[], submits: 0 };
  const form = document.querySelector("form")!;
  form.addEventListener("submit", (e) => { if (!e.defaultPrevented) site.submits += 1; e.preventDefault(); });
  document.addEventListener("click", (e) => site.clicked.push((e.target as HTMLElement).id), true);
  const close = (input: Element) => {
    document.getElementById(`${input.id}-listbox`)?.remove();
    input.removeAttribute("aria-controls");
    input.setAttribute("aria-expanded", "false");
  };
  for (const input of document.querySelectorAll<HTMLInputElement>("input[role=combobox]")) {
    input.addEventListener("mousedown", () => {
      site.pressed.push(input.id);
      setTimeout(() => {
        if (input.getAttribute("aria-expanded") === "true") return;
        const list = document.createElement("div");
        list.id = `${input.id}-listbox`;
        list.setAttribute("role", "listbox");
        for (const label of CHOICES[input.id]!) {
          const option = document.createElement("div");
          option.setAttribute("role", "option");
          option.textContent = label;
          option.addEventListener("click", () => { input.value = label; close(input); form.requestSubmit(); });
          list.append(option);
        }
        document.body.append(list);
        input.setAttribute("aria-controls", list.id);
        input.setAttribute("aria-expanded", "true");
      }, 30);
    });
    input.addEventListener("keydown", (e) => { if (e.key === "Escape") close(input); });
  }
  return site;
}

test("a combobox whose options load on a mouse press is read as a select with its options, and closed", async () => {
  board();

  const fields = await readForm(document);

  expect(fields.slice(0, 2)).toEqual([
    { label: "Pays", type: "select", required: true, options: ["France", "Belgique"], section: null },
    { label: "Niveau de français", type: "select", required: false, options: ["B2", "C1"], section: null },
  ]);
  expect(document.querySelectorAll("[role=listbox]").length).toBe(0);
});

test("a file field is named by its group's heading or legend, not by its button's text", async () => {
  board();

  const fields = await readForm(document);

  expect(fields.slice(2).map(({ label, type, required }) => ({ label, type, required }))).toEqual([
    { label: "CV", type: "file", required: true },
    { label: "Lettre de motivation", type: "file", required: false },
  ]);
});

test("reading a Greenhouse-like board clicks no send button, picks no option and leaves every field empty", async () => {
  const site = board();

  await readForm(document);

  expect(site.pressed).toEqual(["country", "level"]);
  expect(site.clicked).not.toContain("send");
  expect(site.clicked).not.toContain("attach");
  expect(site.submits).toBe(0);
  expect([...document.querySelectorAll<HTMLInputElement>("input")].map((input) => input.value)).toEqual(["", "", "", ""]);
});

test("capture opens each visible dropdown button, waits for its options, reads them and closes it with Escape", async () => {
  const site = tenant();
  expect(lists()).toBe(0); // drawn only once opened

  const fields = await inject(readForm)();

  expect(fields[0]).toEqual({
    label: "Pays", type: "select", required: true, options: ["France", "Belgique", "Suisse"], section: null,
  });
  expect(fields.map((f) => f.label)).toEqual(["Pays", "Comment avez-vous connu cette offre ?", "Ville"]);
  expect(site.clicked).toEqual(["country"]); // not the hidden one, no option
  expect(site.keys).toContain("Escape:country");
  expect(lists()).toBe(0);
  expect(document.querySelector("#country")!.textContent).toBe("Sélectionnez une valeur");
});

test("a search-select is opened by focusing its input and pressing ArrowDown, never clicked, and read opened empty", async () => {
  const site = tenant();
  const focused: string[] = [];
  document.addEventListener("focusin", (e) => focused.push((e.target as HTMLElement).id));

  const fields = await readForm(document);

  expect(fields[1]).toEqual({
    label: "Comment avez-vous connu cette offre ?", type: "select", required: false,
    options: ["Site carrière", "Réseaux sociaux", "Salon"], section: null,
  });
  expect(focused).toEqual(["source"]);
  expect(site.keys.filter((k) => k.endsWith(":source"))).toEqual(["ArrowDown:source", "Escape:source"]);
  expect(site.clicked).not.toContain("source");
  expect((document.querySelector("#source") as HTMLInputElement).value).toBe("");
  expect(lists()).toBe(0);
});

test("only a dropdown button and an option of the list it controls are clicked, never one with a send word, every submit cancelled", async () => {
  const site = tenant(STEP.replace("</form>", `
    <button id="send" type="button" aria-haspopup="listbox" aria-controls="send-list">Postuler avec LinkedIn</button>
    <label for="where">Lieu</label>
    <button id="where" type="button" aria-haspopup="listbox" aria-controls="send-list">Choisir</button></form>`));
  const submit = vi.spyOn(HTMLFormElement.prototype, "submit");

  const fields = await readForm(document);
  expect(fields.slice(3)).toEqual([
    { label: "Postuler avec LinkedIn", type: "select", required: false, options: [], section: null },
    { label: "Lieu", type: "select", required: false, options: ["Postuler via LinkedIn", "Lyon"], section: null },
  ]);

  expect(site.clicked).toEqual(["country", "where"]);
  expect(document.querySelector("#where")!.textContent).toBe("Choisir");
  expect([site.submits, submit.mock.calls.length, lists()]).toEqual([0, 0, 0]);
});

test("a search-select's wait counts real elapsed time: 8 that never draw a list are read in under 60 s in an inactive tab", async () => {
  vi.useFakeTimers();
  const timer = globalThis.setTimeout; // an inactive tab: Chrome fires a timer once a second at most
  vi.spyOn(globalThis, "setTimeout").mockImplementation(((fn: () => void, ms?: number) =>
    timer(fn, Math.max(ms ?? 0, 1000))) as typeof setTimeout);
  const rows = Array.from({ length: 8 }, (_, i) => `<label for="s${i}">Question ${i}</label>
    <input id="s${i}" type="text" role="combobox" aria-controls="none-${i}">`).join("");
  tenant(`<form action="/apply" method="post">${rows}</form>`);
  const started = Date.now();

  const read = readForm(document);
  await vi.advanceTimersByTimeAsync(60_000);
  const fields = await Promise.race([read, Promise.resolve("still reading")]);

  expect(fields).not.toBe("still reading");
  expect((fields as unknown[]).length).toBe(8);
  expect(Date.now() - started).toBeLessThanOrEqual(60_000);
});
