// The side panel's « Mes infos »: the profile's values for this application (copilot's infos route),
// in three groups, each a label, its value and a copy button; a box keeps the rows whose label or
// value holds what is typed, case and accents ignored. The values are read when the screen opens,
// never kept. It posts nothing and sends nothing (ADR 0003).
import { h, button } from "../popup.js";
import { copyButton } from "./answers.js";

const GROUPS = [["identity", "Contact"], ["base_answers", "Réponses de base"], ["application", "Cette candidature"]];
const LABELS = {
  first_name: "Prénom", last_name: "Nom", email: "E-mail", phone: "Téléphone", city: "Ville", street: "Rue",
  postal_code: "Code postal", country: "Pays", salary: "Prétentions", cv_title_line: "Titre du CV",
};
const plain = (text) => text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

// What it shows (applicationId, call, redraw: the panel's draw): nodes() are the screen, none until
// open() ran; open() reads the rows, close() leaves the screen.
export function infosSection({ applicationId: id, call, redraw }) {
  let rows = null, message = "", copied = null, timer = 0; // rows: null while the screen is not open
  let opening = 0; // the last opening: a read begun before it, or before a close, is dropped
  const found = h("div", { class: "infos" });
  const box = h("input", { type: "search", placeholder: "Chercher", "aria-label": "Chercher", oninput: () => fill() });
  const copy = async (row) => {
    clearTimeout(timer);
    message = "";
    try {
      await navigator.clipboard.writeText(row.value);
      copied = row;
      timer = setTimeout(() => { copied = null; fill(); }, 1500);
    } catch {
      [copied, message] = [null, "Chrome a refusé la copie"];
    }
    fill();
  };
  // The list again, in place: the box keeps its focus while the candidate types.
  const fill = () => {
    const wanted = plain(box.value.trim());
    const shown = (rows ?? []).filter((row) => plain(`${LABELS[row.key] ?? row.key} ${row.value}`).includes(wanted));
    found.replaceChildren(...GROUPS.flatMap(([group, title]) => {
      const mine = shown.filter((row) => row.group === group);
      return mine.length ? [h("h2", {}, title), h("ul", { class: "infos-rows" }, mine.map((row) => h("li", {},
        h("div", { class: "info" }, h("span", { class: "note" }, LABELS[row.key] ?? row.key), h("span", { class: "value" }, row.value)),
        copyButton(copied === row, () => copy(row)))))] : [];
    }), message && h("p", { class: "note" }, message));
  };
  const open = async () => {
    const mine = ++opening;
    [rows, message, copied, box.value] = [[], "", null, ""];
    fill();
    redraw();
    try {
      const read = await call(`/api/browser/copilot/${id}/infos`);
      if (mine !== opening) return;
      if (read.ok) rows = read.data;
      else message = `applAI a répondu ${read.status} : réessaie dans un instant.`;
    } catch {
      if (mine !== opening) return;
      message = "applAI ne répond pas : réessaie dans un instant.";
    }
    fill();
  };
  const close = () => { opening++; rows = null; clearTimeout(timer); redraw(); };
  const screen = [button("‹ Tout", close), h("h2", {}, "Mes infos"), box, found]; // the same nodes at each draw: the panel leaves them in place
  const nodes = () => rows === null ? [] : screen;
  return { nodes, open };
}
