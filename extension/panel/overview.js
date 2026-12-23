// The side panel's overview, what the panel opens on: the offer's card, how many fields the page shows filled, the
// required ones still empty (« Pour toi », a click outlines one in the page) and one row per drafted
// answer and for the letter, each saying whether its field shows its text. The page is read in the
// page itself (readForm with values): at the opening, each time the overview shows again and when
// the panel's window takes the focus, never on a timer. A page Chrome does not script gives no
// count and no state. It posts nothing and sends nothing (ADR 0003).
import { readForm } from "../forms.js";
import { button, h, offerCard, tags } from "../popup.js";
import { fieldOf, same, shownOf } from "./answers.js";
import { markSlot } from "./page.js";
import { writes } from "./question.js";

let watching = null; // the one « focus » listener: a panel opened again takes the place of the last

const filled = (field) => Array.isArray(field.value) ? field.value.length > 0 : Boolean(field.value ?? field.file);
const plural = (n, word, ending) => `${n} ${word}${n > 1 ? "s" : ""} ${ending}${n > 1 ? "s" : ""}`;

// What it shows (tabId, redraw: the panel's draw, current: the status read last, draft(): the draft,
// pick: opens an answer alone, infos(): opens « Mes infos »): nodes() are its section, entry() the row
// of « Mes infos », read() reads the page again, never rejecting, page() gives its fields as last read.
export function overviewSection({ tabId, redraw, current, draft, pick, infos }) {
  let fields = null, reads = 0; // the page's fields as last read, null when it was not read; the reads begun
  const read = async () => {
    const mine = ++reads;
    const [page] = await chrome.scripting.executeScript({ target: { tabId }, func: readForm, args: [null, false, true] }).catch(() => []);
    if (mine === reads) fields = Array.isArray(page?.result) ? page.result : null; // an older read answered last is dropped
  };
  if (watching) window.removeEventListener("focus", watching);
  window.addEventListener("focus", (watching = () => read().then(redraw)));
  const outline = (index) => chrome.scripting.executeScript({ target: { tabId }, func: markSlot, args: [null, index, true, true] }).catch(() => {});
  const stateOf = (answer) => {
    if (!fields) return null;
    const value = fieldOf(answer, fields)?.value;
    if (typeof value !== "string" || !value.trim()) return "Pas dans la page";
    return same(value, shownOf(answer)) ? "Dans la page" : "Modifiée dans la page";
  };
  const dots = { "Dans la page": "in", "Modifiée dans la page": "edited", "Pas dans la page": "out" };
  const rows = (list) => h("ul", { class: "answers" }, list.map((answer) => h("li", { class: `dot ${dots[stateOf(answer)] ?? ""}` },
    button(answer.label, () => pick(answer), "answer"), stateOf(answer) && h("p", { class: "note" }, stateOf(answer)))));
  const nodes = () => {
    const { answers, title, company } = draft();
    const [letters, questions] = [answers.filter((a) => a.kind === "cover_letter"), answers.filter((a) => a.kind !== "cover_letter")];
    const left = (fields ?? []).map((field, index) => ({ ...field, index })).filter((field) => field.required && !filled(field));
    const done = (fields ?? []).filter(filled).length;
    return [
      offerCard({ title, company, tags: tags(current()) }),
      fields && h("div", { class: "bar" }, h("span", { style: `width:${Math.round(100 * done / ((done + left.length) || 1))}%` })),
      fields && h("p", { class: "count" }, left.length ? `${plural(done, "champ", "rempli")} · ${left.length} pour toi` : plural(done, "champ", "rempli")),
      left.length > 0 && h("h2", {}, "Pour toi"),
      left.length > 0 && h("ul", { class: "todo" }, left.map((field) => h("li", { class: "dot out" }, button(field.label, () => outline(field.index), "answer"), h("p", { class: "note" }, "Obligatoire · vide dans la page")))),
      h("h2", {}, "Réponses"),
      questions.length ? rows(questions) : h("p", { class: "note" }, "Aucune réponse rédigée pour l'instant."),
      letters.length > 0 && h("h2", {}, "Lettre"),
      letters.length > 0 && rows(letters),
    ];
  };
  // The panel draws it last, under the files.
  const entry = () => {
    const row = button("Mes infos", infos, "answer");
    row.append(h("span", { class: "note" }, "E-mail, téléphone, liens, salaire… à copier"));
    return [h("ul", { class: "entry" }, h("li", {}, row)), writes(current()) && h("p", { class: "note" }, "Clic droit sur une case de la page : « rédiger la réponse »")];
  };
  return { nodes, entry, read, page: () => fields };
}
