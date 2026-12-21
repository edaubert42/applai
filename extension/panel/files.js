// The side panel's files: the ones the form gets, from copilot's status. Each has « Joindre ici »:
// the worker (code_fill.js's attachFile) fetches it and attaches it, under its name, to the page's
// file slot picked among those readForm lists (the only one by default), with no download. It posts
// nothing to applAI and sends nothing (ADR 0003).
import { readForm } from "../forms.js";
import { button, file, h } from "../popup.js";
import { markSlot } from "./page.js";

const ATTACH = "applai-attach"; // code_fill.js's attach of one file, answered when the page has it
const ATTACHED = {
  attached: "Joint.",
  refused: "Pas maintenant : applAI remplit cet onglet, ou ce n'est plus celui de la candidature.",
  file_not_served: "Pas joint : fichier indisponible.",
  not_held: "La page n'a pas pris le fichier : choisis l'emplacement de nouveau.",
};

// What it shows (applicationId, tabId, redraw: the panel's draw, current: the status read last,
// preview: opens a file's « Aperçu », openCv: the CV's screen): nodes() are its section, readSlots()
// reads the page's slots, attachNew(f) attaches the file f rendered again and note(slot) says how it went.
export function filesSection({ applicationId: id, tabId, redraw, current, preview, openCv }) {
  let slots = [], slot = null, notes = {}, joining = null; // the page's file slots, the one picked, what each file says, the attach under way
  const mark = (index) => chrome.scripting.executeScript({ target: { tabId }, func: markSlot, args: [null, index, true] }).catch(() => {});
  const rowOf = (f) => {
    const row = file(f, h("div", { class: "actions" }, button("Joindre ici", () => attach(f)), button("Aperçu", () => preview.open(f.slot))), notes[f.slot] && h("p", { class: "note" }, notes[f.slot]));
    if (f.slot === "cv") row.querySelector(".name").replaceChildren(button(f.name, openCv, "open")); // the CV's screen
    return row;
  };
  const nodes = () => {
    const status = current();
    return [
      h("h2", {}, "Fichiers transmis"),
      status.files.length ? h("ul", { class: "files" }, status.files.map(rowOf)) : !status.cv_error && h("p", { class: "note" }, "Les fichiers ne sont pas encore prêts."),
      status.cv_error && h("p", { class: "note" }, `CV : ${status.cv_error}`),
      slots.length > 0 && h("div", { class: "slots" }, h("p", { class: "note" }, "Emplacement dans la page"),
        slots.map((s) => button(s.label, () => useSlot(s), s === slot ? "answer picked" : "answer"))),
    ];
  };
  // The page's file slots, by readForm's index; the only one is picked, a picked one the page lost is not.
  const readSlots = async () => {
    const [read] = await chrome.scripting.executeScript({ target: { tabId }, func: readForm, args: [null, false, false] }).catch(() => []);
    slots = (Array.isArray(read?.result) ? read.result : []).map(({ label, type }, index) => ({ label, type, index })).filter((s) => s.type === "file");
    slot = slots.find((s) => s.index === slot?.index && s.label === slot.label) ?? (slots.length === 1 ? slots[0] : null);
    if (slot) await mark(slot.index);
  };
  const useSlot = (s) => {
    [slot, notes] = [s, {}];
    redraw();
    mark(s.index);
  };
  // « Joindre ici »: the worker puts the file, under its name, in the slot picked; it posts nothing to applAI.
  const join = async (f) => {
    notes = {};
    redraw();
    await readSlots();
    if (!slot) notes[f.slot] = slots.length ? "Choisis un emplacement" : "Aucun emplacement de fichier dans la page";
    else {
      const sent = { type: ATTACH, applicationId: id, tabId, slot: f.slot, index: slot.index, label: slot.label };
      const reply = await chrome.runtime.sendMessage(sent).catch(() => null);
      notes[f.slot] = ATTACHED[reply] ?? "applAI ne répond pas : rien n'a été joint.";
    }
    redraw();
  };
  const attach = async (f) => {
    if (joining) return; // a second click while the page is read or the file fetched attaches once
    joining = join(f).finally(() => { joining = null; });
    await joining;
  };
  // A file rendered again waits for the attach under way, then goes: it is never dropped.
  const attachNew = async (f) => {
    delete notes[f.slot];
    redraw();
    while (joining) await joining;
    await attach(f);
  };
  return { nodes, readSlots, attachNew, note: (name) => notes[name] };
}
