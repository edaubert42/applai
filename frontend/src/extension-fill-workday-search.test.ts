// The applAI extension's fill (extension/fill.js) and reader (forms.js) on a fictional Northwind
// tenant's search lists built as Workday's are: an input with no role and no aria-controls, its
// rows in the last of the list containers shown, a search on Enter's keyup only, a row chosen by its
// inner promptOption, one match picked by the page itself, an older search's list left shown.
import { expect, test } from "vitest";

import { fillFields, type FillAction } from "../../extension/fill.js";
import { readForm } from "../../extension/forms.js";

const field = (id: string, label: string) => `
  <div data-automation-id="formField-${id}"><label for="${id}">${label}</label>
    <div data-automation-id="multiSelectContainer"><ul data-automation-id="selectedItemList"></ul>
      <input id="${id}" data-uxi-widget-type="selectinput" placeholder="Search"></div></div>`;
const ROWS: Record<string, string[]> = {
  skills: ["Python (Programming Language)", "Python", "SQL Server", "SQL", "Docker Compose", "Docker",
    "Golang Web", "Golang", "Go", "Kubernetes Operators", "Kubernetes"],
  study: ["Computer Science and Engineering", "Computer Science", "Mathematics"],
};
const SKILLS = "Type to Add Skills", STUDY = "Field of Study";

// A click on an input with no list shown opens its category list; Enter's keyup draws the search's
// rows in a new list, first partly (30 ms) then whole (60 ms), « No Items. » for none. A
// promptOption of the last search clicked adds its row, or removes it once added; an older
// search's rows (each with its checkbox) stay shown, dead, as Escape and a pick leave them.
function northwind() {
  document.body.innerHTML = `<form>${field("skills", SKILLS)}${field("study", STUDY)}</form>`;
  const site = { clicks: 0, keyups: 0, removed: 0 };
  let search = 0;
  const lists = () => [...document.querySelectorAll('[data-automation-id="activeListContainer"]')];
  const toggle = (input: HTMLInputElement, label: string) => {
    const picked = input.closest('[data-automation-id="multiSelectContainer"]')!.querySelector("ul")!;
    const item = [...picked.children].find((i) => i.textContent === label);
    if (item) { item.remove(); site.removed += 1; }
    else picked.insertAdjacentHTML("beforeend", `<li data-automation-id="selectedItem">${label}</li>`);
    input.value = "";
  };
  const draw = (input: HTMLInputElement, labels: string[]) => {
    const drawn = search;
    const list = document.createElement("div");
    list.setAttribute("data-automation-id", "activeListContainer");
    list.setAttribute("role", "listbox");
    for (const label of labels) {
      const row = document.createElement("div");
      row.setAttribute("role", "option");
      row.innerHTML = `<input type="checkbox" aria-label="${label}"><div data-automation-id="promptOption">${label}</div>`;
      row.addEventListener("click", (e) => {
        if ((e.target as Element).closest('[data-automation-id="promptOption"]') && drawn === search) toggle(input, label);
      });
      list.append(row);
    }
    document.body.append(list);
  };
  for (const input of document.querySelectorAll<HTMLInputElement>("input")) {
    input.addEventListener("click", () => { site.clicks += 1; if (!lists().length) draw(input, ["All", "Recent"]); });
    input.addEventListener("keyup", (e) => {
      if (e.key !== "Enter") return;
      site.keyups += 1;
      search += 1;
      if (lists().length > 1) lists().at(-1)!.remove();
      const found = ROWS[input.id]!.filter((row) => row.toLowerCase().includes(input.value.toLowerCase()));
      if (found.length === 1) return toggle(input, found[0]!);
      setTimeout(() => draw(input, found.slice(0, 1)), 30);
      setTimeout(() => { lists().at(-1)?.remove(); draw(input, found.length ? found : ["No Items."]); }, 60);
    });
  }
  return site;
}

// Chrome injects the function's source alone, without its module.
const fill = new Function(`return (${fillFields.toString()})`)() as typeof fillFields;
const picked = (id: string) =>
  [...document.querySelectorAll(`[data-automation-id="formField-${id}"] [data-automation-id="selectedItem"]`)]
    .map((item) => item.textContent);
const FIVE = ["Python", "SQL", "Docker", "Go", "Kubernetes"];

test("a field of study is searched and its row chosen", async () => {
  northwind();
  const study: FillAction = { field: 1, label: STUDY, kind: "choose", value: ["Computer Science"] };

  expect(await fill(null, [study], {})).toEqual([{ field: 1, result: "held" }]);
  expect(picked("study")).toEqual(["Computer Science"]);
});

test("a skills field holds its 5 rows; a sixth no row holds is not_held, alone option_missing, within a second", async () => {
  northwind();
  const skills: FillAction = { field: 0, label: SKILLS, kind: "choose", value: [...FIVE, "Rust"] };

  const start = Date.now();
  expect(await fill(null, [skills], {})).toEqual([{ field: 0, result: "not_held" }]);
  expect(picked("skills")).toEqual(FIVE);

  const missing: FillAction = { field: 0, label: SKILLS, kind: "choose", value: ["Rust"] };
  const alone = Date.now();
  expect(await fill(null, [missing], {})).toEqual([{ field: 0, result: "option_missing" }]);
  expect(Date.now() - alone).toBeLessThan(1000);
  expect(Date.now() - start).toBeLessThan(5000);
  expect(picked("skills")).toEqual(FIVE);
  // the rows' checkboxes of the list left shown are none of the form's fields
  expect((await readForm(document, false)).map(({ label }) => label)).toEqual([SKILLS, STUDY]);
});

test("a row an older search's list still shows is searched again, not clicked there", async () => {
  northwind();
  const go: FillAction = { field: 0, label: SKILLS, kind: "choose", value: ["Go"] };
  expect(await fill(null, [go], {})).toEqual([{ field: 0, result: "held" }]);

  const golang: FillAction = { field: 0, label: SKILLS, kind: "choose", value: ["Go", "Golang"] };

  expect(await fill(null, [golang], {})).toEqual([{ field: 0, result: "held" }]);
  expect(picked("skills")).toEqual(["Go", "Golang"]);
});

test("a row the page picks itself on Enter is held and never clicked again", async () => {
  const site = northwind();
  const study: FillAction = { field: 1, label: STUDY, kind: "choose", value: ["Mathematics"] };

  expect(await fill(null, [study], {})).toEqual([{ field: 1, result: "held" }]);
  expect(picked("study")).toEqual(["Mathematics"]);
  expect([site.keyups, site.removed]).toEqual([1, 0]);
});

test("a row's alternatives are searched in order, the first row found held; a row none finds: not_held, alone option_missing", async () => {
  northwind();
  const study: FillAction = { field: 1, label: STUDY, kind: "choose", value: ["Informatique et sciences de l'information"],
    alternatives: [["Data Science", "Mathematics", "Computer Science"]] };
  const skills: FillAction = { field: 0, label: SKILLS, kind: "choose", value: ["Python", "Rust"],
    alternatives: [[], ["Rust (Programming Language)", "Haskell"]] };

  expect(await fill(null, [study, skills], {})).toEqual([{ field: 1, result: "held" }, { field: 0, result: "not_held" }]);
  expect([picked("study"), picked("skills")]).toEqual([["Mathematics"], ["Python"]]); // never Computer Science after it
  const rust: FillAction = { ...skills, value: ["Rust"], alternatives: [skills.alternatives![1]!] };
  expect(await fill(null, [rust], {})).toEqual([{ field: 0, result: "option_missing" }]);
  expect(await fill(null, [study], {})).toEqual([{ field: 1, result: "held" }]); // an alternative shown holds
  expect(picked("study")).toEqual(["Mathematics"]);
});

test("a search list with one row found and one missing is not_held, never option_missing", async () => {
  northwind();
  const skills: FillAction = { field: 0, label: SKILLS, kind: "choose", value: ["Python", "Rust"] };

  expect(await fill(null, [skills], {})).toEqual([{ field: 0, result: "not_held" }]);
  expect(picked("skills")).toEqual(["Python"]);
});

test("readForm reads a search list as a select with no option, and clicks nothing in it", async () => {
  const site = northwind();

  const fields = await readForm(document, true);

  expect(fields.map(({ label, type, options }) => [label, type, options])).toEqual([
    [SKILLS, "select", []], [STUDY, "select", []]]);
  expect([site.clicks, site.keyups]).toEqual([0, 0]);
});
