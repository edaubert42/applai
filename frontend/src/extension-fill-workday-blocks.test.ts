// The applAI extension's fill (extension/fill.js) and reader (forms.js) on a fictional Northwind
// tenant's work experience blocks built as Workday's are: « I currently work here » has the same
// name in every block, and once checked hides its block's « To » and draws the section again; a
// month and year typed are refused (the month picker sets them); a job title is drawn again once
// it changes.
import { expect, test } from "vitest";

import { fillFields, type FillAction } from "../../extension/fill.js";
import { readForm } from "../../extension/forms.js";

const date = (id: string, legend: string, n: number) => `
    <div data-automation-id="formField-${id}"><fieldset><legend>${legend}</legend>
      <div data-automation-id="dateInputWrapper">
        <input id="${id}-month-${n}" data-automation-id="dateSectionMonth-input" aria-label="Month">
        <input id="${id}-year-${n}" data-automation-id="dateSectionYear-input" aria-label="Year"></div>
      <div data-automation-id="dateIcon" role="button" aria-label="Calendar"></div></fieldset></div>`;
const block = (n: number) => `
  <div role="group" aria-label="Work Experience ${n}">
    <div data-automation-id="formField-jobTitle"><label for="title-${n}">Job Title</label><input id="title-${n}"></div>
    <div data-automation-id="formField-currentlyWorkHere">
      <input type="checkbox" id="now-${n}" name="currentlyWorkHere"><label for="now-${n}">I currently work here</label></div>
    ${date("startDate", "From", n)}${date("endDate", "To", n)}
  </div>`;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// « Add Another » draws a block 30 ms later. A month or year typed is cleared on change, as
// Workday's « Invalid Date »; the calendar opens a picker on 2026 whose tile sets both. A job
// title changed is replaced by a copy showing its value; « I currently work here » checked
// removes its block's « To », then every field of the section is replaced by a copy.
function northwind(blocks = 1) {
  document.body.innerHTML = `<form><div role="group" aria-labelledby="work" data-automation-id="workExperienceSection">
    <h3 id="work">Work Experience</h3>${[...Array(blocks)].map((_, i) => block(i + 1)).join("")}
    <button id="add" type="button">Add Another</button></div></form>`;
  const add = document.getElementById("add")!;
  add.addEventListener("click", () => {
    const n = document.querySelectorAll('[aria-label^="Work Experience"]').length + 1;
    setTimeout(() => add.insertAdjacentHTML("beforebegin", block(n)), 30);
  });
  const copy = (input: HTMLInputElement) => {
    const drawn = input.cloneNode() as HTMLInputElement; // a clone keeps the value and the check
    input.replaceWith(drawn);
  };
  const form = document.querySelector("form")!; // body outlives a test: its listeners would pile up
  form.addEventListener("change", (e) => {
    const input = e.target as HTMLInputElement;
    if (input.closest('[data-automation-id="dateInputWrapper"]')) {
      input.closest('[data-automation-id="dateInputWrapper"]')!.querySelectorAll("input").forEach((i) => { i.value = ""; });
    } else if (input.id.startsWith("title-")) copy(input);
    else if (input.name === "currentlyWorkHere" && input.checked) {
      input.closest('[role="group"]')!.querySelector('[data-automation-id="formField-endDate"]')?.remove();
      document.querySelectorAll<HTMLInputElement>('[aria-label^="Work Experience"] input').forEach(copy);
    }
  });
  form.addEventListener("click", (e) => {
    const icon = (e.target as Element).closest('[data-automation-id="dateIcon"]');
    if (icon) picker(...[...icon.closest("fieldset")!.querySelectorAll("input")] as [HTMLInputElement, HTMLInputElement]);
  });
}
function picker(month: HTMLInputElement, year: HTMLInputElement) {
  let shown = 2026;
  const pop = document.createElement("div");
  pop.setAttribute("data-automation-id", "monthPicker");
  pop.innerHTML = `<button type="button">Previous Year</button><span data-automation-id="monthPickerSpinner">2026</span>
    <div data-automation-id="monthPickerGrid">${MONTHS.map((m) => `<div data-automation-id="monthPickerTile">${m}</div>`).join("")}</div>`;
  const spinner = pop.querySelector('[data-automation-id="monthPickerSpinner"]')!;
  pop.addEventListener("keydown", (e) => { if (e.key === "Escape") pop.remove(); });
  pop.querySelector("button")!.addEventListener("click", () => { shown -= 1; spinner.textContent = String(shown); });
  pop.querySelectorAll('[data-automation-id="monthPickerTile"]').forEach((tile, i) => tile.addEventListener("click", () => {
    [month.value, year.value] = [String(i + 1), String(shown)]; // Workday shows 3, not 03
    pop.remove();
  }));
  document.body.append(pop);
}

// Chrome injects the function's source alone, without its module.
const fill = new Function(`return (${fillFields.toString()})`)() as typeof fillFields;
const shown = async () => (await readForm(document, false, true)).map(({ label, type, value }) => [label, type, value]);
// The first job is the current one: it has no « To ».
const JOBS = [["Data Analyst", "03/2021", ""], ["Analyst", "09/2018", "02/2021"], ["Intern", "01/2017", "08/2017"]];
const BLOCKS: FillAction[] = JOBS.flatMap(([title, from, to], n) => [
  { field: 4 * n, label: "Job Title", kind: "fill" as const, value: title! },
  { field: 4 * n + 1, label: "I currently work here", kind: "choose" as const, value: n ? [] : ["I currently work here"] },
  { field: 4 * n + 2, label: "From", kind: "fill" as const, value: from! },
  ...(to ? [{ field: 4 * n + 3, label: "To", kind: "fill" as const, value: to }] : []),
]);

test("two blocks whose « I currently work here » share one name read as 2 checkboxes", async () => {
  northwind(2);

  expect((await readForm(document, false)).map(({ label, type }) => [label, type])).toEqual([
    ["Job Title", "text"], ["I currently work here", "checkbox"], ["From", "month"], ["To", "month"],
    ["Job Title", "text"], ["I currently work here", "checkbox"], ["From", "month"], ["To", "month"]]);
});

test("a plan of 3 blocks on a page showing 1 fills each field of all 3, the first one's « To » hidden", async () => {
  northwind();

  expect(await fill(null, BLOCKS, {})).toEqual(BLOCKS.map(({ field }) => ({ field, result: "held" })));

  expect(await shown()).toEqual(JOBS.flatMap(([title, from, to], n) => [
    ["Job Title", "text", title], ["I currently work here", "checkbox", n ? null : "I currently work here"],
    ["From", "month", from], ...(to ? [["To", "month", to]] : [])]));
});

test("a plan of 3 blocks on a page showing 2, the first one current, fills all 3 in the server's layout", async () => {
  northwind(2);
  const now = document.getElementById("now-1") as HTMLInputElement; // a draft saved with a current job
  now.checked = true;
  now.dispatchEvent(new Event("change", { bubbles: true }));
  expect((await shown()).map(([label]) => label)).toEqual([
    "Job Title", "I currently work here", "From", "Job Title", "I currently work here", "From", "To"]);
  // Block 1 has 3 fields (0-2), block 2 has 4 (3-6), the block added has 4 (7-10).
  const first = BLOCKS.slice(0, 3);
  const rest = BLOCKS.slice(3).map((action) => ({ ...action, field: action.field - 1 }));
  const plan = [...first, ...rest];

  expect(await fill(null, plan, {})).toEqual(plan.map(({ field }) => ({ field, result: "held" })));

  expect(await shown()).toEqual(JOBS.flatMap(([title, from, to], n) => [
    ["Job Title", "text", title], ["I currently work here", "checkbox", n ? null : "I currently work here"],
    ["From", "month", from], ...(to ? [["To", "month", to]] : [])]));
});

test("a month the page refuses typed is set with its month picker, and held", async () => {
  northwind();
  const from: FillAction = { field: 2, label: "From", kind: "fill", value: "03/2021" };

  expect(await fill(null, [from], {})).toEqual([{ field: 2, result: "held" }]);
  expect([(document.getElementById("startDate-month-1") as HTMLInputElement).value,
    (document.getElementById("startDate-year-1") as HTMLInputElement).value]).toEqual(["3", "2021"]);
  expect(document.querySelector('[data-automation-id="monthPicker"]')).toBeNull();
});

test("a year after the picker's fails, closes its picker, and the next dates go to their own fields", async () => {
  northwind();
  const from = (value: string): FillAction => ({ field: 2, label: "From", kind: "fill", value });
  const to: FillAction = { field: 3, label: "To", kind: "fill", value: "02/2024" };

  expect(await fill(null, [from("03/2030")], {})).toEqual([{ field: 2, result: "not_held" }]);
  expect(document.querySelector('[data-automation-id="monthPicker"]')).toBeNull();

  expect(await fill(null, [from("03/2021"), to], {})).toEqual([{ field: 2, result: "held" }, { field: 3, result: "held" }]);
  expect((await shown()).filter(([label]) => label === "From" || label === "To"))
    .toEqual([["From", "month", "03/2021"], ["To", "month", "02/2024"]]);
});

test("a field the page draws again once it changes is held when the new one shows the value", async () => {
  northwind();
  const title: FillAction = { field: 0, label: "Job Title", kind: "fill", value: "Data Analyst" };

  expect(await fill(null, [title], {})).toEqual([{ field: 0, result: "held" }]);
  expect((await shown())[0]).toEqual(["Job Title", "text", "Data Analyst"]);
});
