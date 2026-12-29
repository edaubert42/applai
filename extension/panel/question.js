// The side panel's “New answer”, opened by the menu's click on a box of the page
// (background/menu.js): the box the right click focused, found by its index in readForm's order
// (page.js's markSlot); “Question understood”, the words selected, else the box's label as
// readForm gives it, which the candidate corrects; an instruction, if any. “Draft and fill” posts
// them (applai.apply.copilot_question), shows that Drafting runs, then wakes the code-fill loop
// (code_fill.js), which puts the answer in the box. A box the read does not list, or a file field, is
// refused before any post. It clicks nothing in the page and sends nothing (ADR 0003).
import { readForm } from "../forms.js";
import { button, h, head } from "../popup.js";
import { t } from "../texts.js";
import { refusalOf } from "./lock.js";
import { markSlot } from "./page.js";

const START = "applai-code-fill"; // code_fill.js's start of a loop
// Whether code writes in the page, or has not read it yet: applAI refuses the question elsewhere.
export const writes = ({ by_code: byCode, state, taken_over: taken }) => byCode !== false || (state === "created" && !taken);

// What it shows (applicationId, tabId, call, redraw: the panel's draw, current: the status read last,
// back(draft): the overview read again, given the draft applAI answered, if any): open(ask) opens it on the menu's click
// ({ selection }); nodes() are its screen, none once it is left.
export function questionSection({ applicationId: id, tabId, call, redraw, current, back }) {
  const question = h("textarea", { rows: 3 }), instruction = h("textarea", { rows: 2 });
  let shown = false, box, message = "", running = false; // box: undefined while the page is read, null when refused
  const inPage = (func, args) => chrome.scripting.executeScript({ target: { tabId }, func, args })
    .then(([read]) => read?.result ?? null, () => null); // a page Chrome does not script
  const open = async (ask) => {
    [shown, box, message, question.value, instruction.value] = [true, undefined, "", ask.selection?.trim() ?? "", ""];
    if (!writes(current())) [box, message] = [null, t("question.not_written")];
    redraw();
    if (box === null) return;
    const index = await inPage(markSlot, [null, null, false, true]);
    const field = index === null ? null : (await inPage(readForm, [null, false, false]))?.[index] ?? null;
    box = field && field.type !== "file" ? { index, ...field } : null;
    if (!box) message = t(field ? "question.file" : "question.unlisted");
    question.value ||= field?.label ?? "";
    redraw();
  };
  const leave = async (draft = null) => {
    shown = false;
    await back(draft);
    redraw();
  };
  const write = async () => {
    if (running || !box) return; // a second click while Drafting runs posts nothing
    const label = question.value.trim(), more = instruction.value.trim();
    if (!label) {
      message = t("question.missing");
      return redraw();
    }
    [running, message] = [true, ""];
    redraw();
    let draft = null;
    try {
      const answered = await call(`/api/applications/${id}/questions`, { field: box.index, label, ...(more ? { instruction: more } : {}) }, "POST");
      if (answered.ok) draft = answered.data;
      else message = refusalOf(answered);
    } catch {
      message = t("answers.unchanged");
    }
    running = false;
    if (!draft) {
      shown = true; // left meanwhile (“‹ All”): the screen comes back with why it failed
      return redraw();
    }
    chrome.runtime.sendMessage({ type: START, applicationId: id, tabId }).catch(() => {});
    await leave(draft);
  };
  const nodes = () => shown ? [head(t("question.title"), () => leave()), h("div", { class: "ask" },
    box === undefined && h("p", { class: "note" }, t("question.reading")),
    box && [
      h("label", { class: "box" }, t("question.label"), question),
      h("label", { class: "box" }, t("question.instruction"), instruction),
      running ? h("p", { class: "note" }, t("answers.drafting")) : button(t("question.write"), write, "start"),
      h("p", { class: "note" }, t("question.added")),
    ],
    message && h("p", { class: "note" }, message))] : [];
  return { open, nodes };
}
