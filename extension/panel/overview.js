// The side panel's overview, what the panel opens on: the offer's card, how many fields the page shows filled, the
// required ones still empty (« Pour toi », a click outlines one in the page) and one row per drafted
// answer and for the letter, each saying whether its field shows its text. The page is read in the
// page itself (readForm with values, seenFiles): at the opening, each time the overview shows again,
// when the panel's window takes the focus, and on a timer while a file is not seen in it (panel.js).
// A page Chrome does not script gives no count and no state. It posts nothing and sends nothing
// (ADR 0003).
import { readForm } from "../forms.js";
import { button, h, offerCard, tags } from "../popup.js";
import { lookup, t } from "../texts.js";
import { fieldOf, same, shownOf } from "./answers.js";
import { markSlot, seenFiles } from "./page.js";
import { writes } from "./question.js";

let watching = null; // the one « focus » listener: a panel opened again takes the place of the last

const filled = (field) => Array.isArray(field.value) ? field.value.length > 0 : Boolean(field.value ?? field.file);
// French counts 0 as one, English does not.
const filledCount = (n) => t(new Intl.PluralRules(t("lang")).select(n) === "one" ? "overview.filled.one" : "overview.filled", { n });

// What it shows (tabId, redraw: the panel's draw, current: the status read last, draft(): the draft,
// pick: opens an answer alone, infos(): opens « Mes infos », names(): the files' names): nodes() are its
// section, entry() the row of « Mes infos », read() reads the page again, never rejecting, and says
// whether it changed (keep: a failed read leaves the last), page() gives its fields as last read,
// files() what seenFiles found.
export function overviewSection({ tabId, redraw, current, draft, pick, infos, names }) {
  let fields = null, files = null, reads = 0, done = 0; // the page as last read, null when it was not; the reads begun, the latest kept
  const run = (func, ...args) => chrome.scripting.executeScript({ target: { tabId }, func, args: [null, ...args] })
    .then(([page]) => page?.result ?? null, () => null);
  const read = async (keep = false) => {
    const mine = ++reads;
    const [form, found] = await Promise.all([run(readForm, false, true), run(seenFiles, names())]);
    if (mine < done || (keep && !(form && found))) return false; // an older read answered last is dropped
    done = mine;
    const before = JSON.stringify([fields, files]);
    [fields, files] = [Array.isArray(form) ? form : null, found];
    return JSON.stringify([fields, files]) !== before;
  };
  if (watching) window.removeEventListener("focus", watching);
  window.addEventListener("focus", (watching = () => read().then(redraw)));
  const outline = (index) => chrome.scripting.executeScript({ target: { tabId }, func: markSlot, args: [null, index, true, true] }).catch(() => {});
  const stateOf = (answer) => {
    if (!fields) return null;
    const value = fieldOf(answer, fields)?.value;
    if (typeof value !== "string" || !value.trim()) return "out";
    return same(value, shownOf(answer)) ? "in" : "edited";
  };
  const rows = (list) => h("ul", { class: "answers" }, list.map((answer) => {
    const state = stateOf(answer);
    return h("li", { class: `dot ${state ?? ""}` }, button(answer.label, () => pick(answer), "answer"),
      state && h("p", { class: "note" }, lookup(`overview.answer.${state}`) ?? state));
  }));
  const nodes = () => {
    const { answers, title, company } = draft();
    const [letters, questions] = [answers.filter((a) => a.kind === "cover_letter"), answers.filter((a) => a.kind !== "cover_letter")];
    const left = (fields ?? []).map((field, index) => ({ ...field, index })).filter((field) => field.required && !filled(field));
    const done = (fields ?? []).filter(filled).length;
    return [
      offerCard({ title, company, tags: tags(current()) }),
      fields && h("div", { class: "bar" }, h("span", { style: `width:${Math.round(100 * done / ((done + left.length) || 1))}%` })),
      fields && h("p", { class: "count" }, left.length ? t("overview.count_left", { filled: filledCount(done), n: left.length }) : filledCount(done)),
      left.length > 0 && h("h2", {}, t("overview.for_you")),
      left.length > 0 && h("ul", { class: "todo" }, left.map((field) => h("li", { class: "dot out" }, button(field.label, () => outline(field.index), "answer"), h("p", { class: "note" }, t("overview.required_empty"))))),
      h("h2", {}, t("overview.answers")),
      questions.length ? rows(questions) : h("p", { class: "note" }, t("overview.no_answer")),
      letters.length > 0 && h("h2", {}, t("overview.letter")),
      letters.length > 0 && rows(letters),
    ];
  };
  // The panel draws it last, under the files.
  const entry = () => {
    const row = button(t("overview.infos"), infos, "answer");
    row.append(h("span", { class: "note" }, t("overview.infos.hint")));
    return [h("ul", { class: "entry" }, h("li", {}, row)), writes(current()) && h("p", { class: "note" }, t("overview.right_click"))];
  };
  return { nodes, entry, read, page: () => fields, files: () => files };
}
