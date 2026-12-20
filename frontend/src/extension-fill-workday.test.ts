// The applAI extension's code fill (extension/fill.js) on a fictional Northwind tenant built like
// Workday: a month and year pair, a search list of skills and an add-another section.
import { afterEach, expect, test, vi } from "vitest";

import { fillFields, type FillAction } from "../../extension/fill.js";
import { readForm } from "../../extension/forms.js";

const block = (n: number) => `
  <div role="group" aria-label="Work Experience ${n}">
    <label for="title-${n}">Job Title</label><input id="title-${n}">
    <label for="company-${n}">Company</label><input id="company-${n}">
    <fieldset><legend>From</legend><div data-automation-id="dateInputWrapper">
      <input id="month-${n}" data-automation-id="dateSectionMonth-input" aria-label="Month">
      <input id="year-${n}" data-automation-id="dateSectionYear-input" aria-label="Year"></div></fieldset>
  </div>`;
const STEP = `
  <form action="/apply" method="post">
    <div role="group" aria-labelledby="work" data-automation-id="workExperienceSection">
      <h3 id="work">Work Experience</h3>${block(1)}
      <button id="add" data-automation-id="add-button">Add Another</button>
    </div>
    <label for="skills">Type to Add Skills</label>
    <div data-automation-id="multiSelectContainer"><ul id="picked" data-automation-id="selectedItemList"></ul>
      <input id="skills" type="text" role="combobox" aria-controls="skills-list" placeholder="Search"></div>
    <label for="site">Website</label><input id="site" name="site">
    <button type="submit">Save and Continue</button>
  </form>`;
// The search's rows: a near row comes before the one written as the value.
const ROWS = ["Python (Programming Language)", "Python", "PostgreSQL", "SQL", "Docker Compose", "Docker", "Kotlin Multiplatform"];
const SKILLS = "Type to Add Skills";

// Northwind's page: « Add Another » draws a block before itself 30 ms later (site.draws false:
// none). Enter on the skills input searches, its rows drawn 30 ms later; Enter on an open list
// picks its first row, as Workday does. A row clicked is added to the selected rows.
function northwind() {
  document.body.innerHTML = STEP;
  const site = { adds: 0, enters: 0, submits: 0, draws: true };
  const form = document.querySelector("form")!;
  form.addEventListener("submit", (e) => { if (!e.defaultPrevented) site.submits += 1; e.preventDefault(); });
  const add = document.getElementById("add")!;
  add.addEventListener("click", () => {
    site.adds += 1;
    const n = document.querySelectorAll('[aria-label^="Work Experience"]').length + 1;
    if (site.draws) setTimeout(() => add.insertAdjacentHTML("beforebegin", block(n)), 30);
  });
  const input = document.querySelector<HTMLInputElement>("#skills")!;
  const list = () => document.getElementById("skills-list");
  const select = (label: string) => {
    const item = document.createElement("li");
    item.setAttribute("data-automation-id", "selectedItem");
    item.textContent = label;
    document.getElementById("picked")!.append(item);
    input.value = "";
    list()?.remove();
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") list()?.remove();
    if (e.key !== "Enter") return;
    site.enters += 1;
    if (list()) return select(list()!.querySelector("[role=option]")!.textContent!);
    const typed = input.value.toLowerCase();
    setTimeout(() => {
      const rows = document.createElement("ul");
      rows.id = "skills-list";
      rows.setAttribute("role", "listbox");
      for (const label of ROWS.filter((row) => row.toLowerCase().includes(typed))) {
        const option = document.createElement("li");
        option.setAttribute("role", "option");
        option.textContent = label;
        option.addEventListener("click", () => select(label));
        rows.append(option);
      }
      document.body.append(rows);
    }, 30);
  });
  return site;
}

// Chrome injects the function's source alone, without its module.
const fill = new Function(`return (${fillFields.toString()})`)() as typeof fillFields;
const shown = async () => (await readForm(document, false, true)).map(({ label, type, value }) => [label, type, value]);
const picked = () => [...document.querySelectorAll('[data-automation-id="selectedItem"]')].map((i) => i.textContent);
const held = (actions: FillAction[]) => actions.map(({ field }) => ({ field, result: "held" }));

// Three work experiences, then the website after them: indexes in the fields to fill, the
// section's first block copied after its last (applai.form.sections).
const JOBS = [["Data Analyst", "Contoso", "03/2021"], ["Analyst", "Fabrikam", "09/2018"], ["Intern", "Tailspin", "01/2017"]];
const BLOCKS: FillAction[] = [
  ...JOBS.flatMap(([title, company, from], n) => [
    { field: 3 * n, label: "Job Title", kind: "fill" as const, value: title! },
    { field: 3 * n + 1, label: "Company", kind: "fill" as const, value: company! },
    { field: 3 * n + 2, label: "From", kind: "fill" as const, value: from! },
  ]),
  { field: 10, label: "Website", kind: "fill", value: "https://camille.example.org" },
];
const READ_BLOCKS = [
  ...JOBS.flatMap(([title, company, from]) => [
    ["Job Title", "text", title], ["Company", "text", company], ["From", "month", from],
  ]),
  [SKILLS, "select", ""], ["Website", "text", "https://camille.example.org"],
];

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

test("a month and year pair gets its value, and readForm reads it back", async () => {
  northwind();
  const from: FillAction = { field: 2, label: "From", kind: "fill", value: "03/2021" };

  expect(await fill(null, [from], {})).toEqual([{ field: 2, result: "held" }]);

  expect((await shown())[2]).toEqual(["From", "month", "03/2021"]);
  expect(document.querySelector<HTMLInputElement>("#year-1")!.value).toBe("2021");
});

test("a month value not written MM/YYYY types nothing and returns not_held", async () => {
  northwind();

  expect(await fill(null, [{ field: 2, label: "From", kind: "fill", value: "March 2021" }], {}))
    .toEqual([{ field: 2, result: "not_held" }]);
  expect((await shown())[2]).toEqual(["From", "month", ""]);
});

test("after a month and year pair, an action on a text field's readForm index fills that field", async () => {
  northwind();
  const site: FillAction = { field: 4, label: "Website", kind: "fill", value: "https://camille.example.org" };

  expect(await fill(null, [site], {})).toEqual([{ field: 4, result: "held" }]);

  expect((await shown())[4]).toEqual(["Website", "text", "https://camille.example.org"]);
});

test("a search list given 3 skills holds exactly those 3, each searched with one Enter", async () => {
  const site = northwind();
  const skills: FillAction = { field: 3, label: SKILLS, kind: "choose", value: ["Python", "SQL", "Docker"] };

  expect(await fill(null, [skills], {})).toEqual([{ field: 3, result: "held" }]);

  expect(picked()).toEqual(["Python", "SQL", "Docker"]);
  expect([site.enters, site.submits]).toEqual([3, 0]);
  expect(document.getElementById("skills-list")).toBeNull();

  expect(await fill(null, [skills], {})).toEqual([{ field: 3, result: "held" }]); // run twice: nothing typed
  expect([picked().length, site.enters]).toEqual([3, 3]);
});

test("a search list with no row written as the value selects nothing and returns option_missing", async () => {
  const site = northwind();

  const filled = await fill(null, [{ field: 3, label: SKILLS, kind: "choose", value: ["Kotlin"] }], {});

  expect(filled).toEqual([{ field: 3, result: "option_missing" }]);
  expect(picked()).toEqual([]);
  expect(site.enters).toBe(1); // never a second Enter, which would pick « Kotlin Multiplatform »
  expect(document.querySelector<HTMLInputElement>("#skills")!.value).toBe("");
  expect(document.getElementById("skills-list")).toBeNull();
});

test("a section with 1 block and actions for 3 ends with 3 filled blocks; run twice, it still holds 3", async () => {
  const site = northwind();

  expect(await fill(null, BLOCKS, {})).toEqual(held(BLOCKS));
  expect(await shown()).toEqual(READ_BLOCKS);
  expect([site.adds, site.submits]).toEqual([2, 0]);

  expect(await fill(null, BLOCKS, {})).toEqual(held(BLOCKS));
  expect(await shown()).toEqual(READ_BLOCKS);
  expect(site.adds).toBe(2);
});

test("a field after a section with its block's first label is that field, not a block to add", async () => {
  const site = northwind();
  document.querySelector('label[for="skills"]')!.textContent = "Job Title";
  const skills: FillAction = { field: 3, label: "Job Title", kind: "choose", value: ["Python"] };

  expect(await fill(null, [skills], {})).toEqual([{ field: 3, result: "held" }]);
  expect([picked(), site.adds]).toEqual([["Python"], 0]);
});

test("two overlapping fills of a section add its blocks once", async () => {
  const site = northwind();

  const both = await Promise.all([fill(null, BLOCKS, {}), fill(null, BLOCKS, {})]);

  expect(both).toEqual([held(BLOCKS), held(BLOCKS)]);
  expect(await shown()).toEqual(READ_BLOCKS);
  expect(site.adds).toBe(2);
});

test("an « Add Another » that draws no block: its blocks' actions return not_held, the fields after it still fill", async () => {
  vi.useFakeTimers();
  const site = northwind();
  site.draws = false;

  const filling = fill(null, BLOCKS, {});
  await vi.advanceTimersByTimeAsync(20_000);
  const filled = await filling;

  expect(filled.map(({ result }) => result)).toEqual([
    "held", "held", "held", ...Array(6).fill("not_held"), "held"]);
  expect((await shown()).map(([label]) => label)).toEqual(["Job Title", "Company", "From", SKILLS, "Website"]);
  expect((await shown())[4]).toEqual(["Website", "text", "https://camille.example.org"]);
  expect([site.adds, site.submits]).toEqual([1, 0]); // the first add drew nothing: no second click

  vi.useRealTimers();
  site.draws = true; // a retry adds the 2 missing blocks, types nothing twice
  expect(await fill(null, BLOCKS, {})).toEqual(held(BLOCKS));
  expect(await shown()).toEqual(READ_BLOCKS);
  expect(site.adds).toBe(3);
});
