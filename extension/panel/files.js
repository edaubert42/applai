// The side panel's files: the ones the form gets, from copilot's status, each saying whether the page
// holds it, in a file input or by its name beside a control to choose a file (page.js's seenFiles).
// One it holds has « Aperçu », another « Joindre ici » (also on its screen, to replace it):
// the worker (code_fill.js's attachFile) fetches it and attaches it, under its name, to the page's
// file slot picked among those readForm lists (the only one by default), with no download. It posts
// nothing to applAI and sends nothing (ADR 0003).
import { button, h } from "../popup.js";
import { putBy } from "./answers.js";
import { markSlot } from "./page.js";

const ATTACH = "applai-attach"; // code_fill.js's attach of one file, answered when the page has it
const ATTACHED = {
  attached: "Joint.",
  refused: "Pas maintenant : applAI remplit cet onglet, ou ce n'est plus celui de la candidature.",
  file_not_served: "Pas joint : fichier indisponible.",
  not_held: "La page n'a pas pris le fichier : choisis l'emplacement de nouveau.",
};
// Where an agent put the CV and the letter in one field: one attached alone would take the other out.
const ALONE = "Pas joint : cette case prend le CV et la lettre, « Joindre ici » n'y laisserait que l'un des deux. Relance le remplissage dans applAI : il y met les deux.";
const HIDDEN = "Ce site cache sa case : ouvre l'aperçu, enregistre le PDF, puis choisis-le avec le bouton du site.";

// What it shows (applicationId, tabId, redraw: the panel's draw, current: the status read last,
// page(): the page's fields as last read, inPage(): the files it shows, reread() reads both again
// (overview.js), preview: links a file's PDF, viewOf(slot): what opens its screen, none when it has
// none): nodes() are its section, names() the names to look for, unseen() whether one is not seen,
// readSlots() reads the page's slots, join(slot) is a file's « Joindre ici », how it went and whether
// the page has an older one (stale), or never takes it alone, for its screen, attachNew(f) attaches the one rendered again,
// renewed(slot) only marks it so.
export function filesSection({ applicationId: id, tabId, redraw, current, page, inPage, reread, preview, viewOf }) {
  let picked = null, notes = {}, joining = null; // the slot picked, what each file says, the attach under way
  const was = new Map(); // whether each file was seen: its note is of that state
  // The files rendered again that the page has not taken yet: what it holds is the old one. Kept in
  // chrome.storage.session, one key a file, for the next opening of the panel, with the fills stored
  // by then: in a page code does not fill, a later fill attached the new one (one that ran meanwhile
  // is not stored: applai.form.form_filler).
  const renewed = new Map(), keyOf = (slot) => `copilot-renewed:${tabId}:${id}:${slot}`;
  const old = (slot) => renewed.has(slot) && !(current().by_code === false && current().fill_count > renewed.get(slot).fills);
  const renew = async (slot, is) => {
    const mark = { fills: current().fill_count ?? 0 };
    if (is) renewed.set(slot, mark);
    else renewed.delete(slot);
    await (is ? chrome.storage.session.set({ [keyOf(slot)]: mark }) : chrome.storage.session.remove(keyOf(slot))).catch(() => {}); // kept in this opening
  };
  // The page's file slots, by readForm's index; the only one is picked, a picked one the page lost is not.
  const slots = () => (page() ?? []).map(({ label, type, file }, index) => ({ label, type, file, index })).filter((s) => s.type === "file");
  const slotOf = (all) => all.find((s) => s.index === picked?.index && s.label === picked.label) ?? (all.length === 1 ? all[0] : null);
  const together = () => current().by_code === false && current().letter_with_cv;
  // One file for both is named for both (fill_files.both).
  const both = () => together() && `CV_${current().files.find((f) => f.slot === "cover_letter")?.name}`;
  const holding = (f) => slots().find((s) => s.file?.split(", ").some((name) => name === f.name || name === both()));
  const names = () => [...current().files.map((f) => f.name), both()].filter(Boolean);
  const there = (f) => Boolean(holding(f) || inPage()?.seen.some((name) => name === f.name || name === both()));
  const chooser = () => Boolean(inPage()?.chooser);
  // A page with no slot nor button left: the site took what the fill attached.
  const seen = (f) => page() !== null && (there(f) || (!slots().length && !chooser() && f.attached && current().state === "filled"));
  const joined = (f) => !old(f.slot) && seen(f);
  const unseen = () => current().files.some((f) => !seen(f));
  const noteOf = (f) => {
    if (page()) {
      if (was.has(f.slot) && was.get(f.slot) !== seen(f)) delete notes[f.slot];
      was.set(f.slot, seen(f));
    }
    return notes[f.slot];
  };
  const kind = (f) => {
    const name = f.slot !== "cv" ? "Lettre" : f.warning ? "CV non adapté" : "CV";
    if (!page()) return name;
    if (joined(f)) return `${name} · joint`;
    if (old(f.slot) && there(f)) return `${name} · ancienne version dans la page`;
    if (!f.attached && current().filled != null) return `${name} · non joint, le site garde le sien`;
    return `${name} · ${slots().length || chooser() ? "pas dans la page" : "aucun emplacement dans la page"}`;
  };
  const mark = (index) => chrome.scripting.executeScript({ target: { tabId }, func: markSlot, args: [null, index, true] }).catch(() => {});
  const rowOf = (f) => {
    const view = viewOf(f.slot), name = view ? button(f.name, view, "open") : f.name, note = noteOf(f);
    const look = () => (view ? button("Aperçu", view) : preview.link(f.slot));
    return h("li", { class: "file" }, h("span", { class: "pdf" }, "PDF"),
      h("div", {}, h("div", { class: "name", title: f.name }, name), h("div", { class: "kind" }, kind(f))),
      joined(f) ? look() : button("Joindre ici", () => attach(f)),
      note && h("p", { class: "note" }, note), note === HIDDEN && h("div", { class: "note actions" }, look()));
  };
  const nodes = () => {
    const status = current(), all = slots();
    return [
      h("h2", {}, "Fichiers"),
      status.files.length ? h("ul", { class: "files" }, status.files.map(rowOf)) : !status.cv_error && h("p", { class: "note" }, "Les fichiers ne sont pas encore prêts."),
      status.cv_error && h("p", { class: "note" }, `CV : ${status.cv_error}`),
      all.length > 1 && !status.files.every(joined) && h("div", { class: "slots" }, h("p", { class: "note" }, "Emplacement dans la page"),
        all.map((s) => button(s.label, () => useSlot(s), s === slotOf(all) ? "answer picked" : "answer"))),
    ];
  };
  const readSlots = async () => {
    for (const { slot } of current().files) {
      const mark = (await chrome.storage.session.get(keyOf(slot)))[keyOf(slot)];
      if (mark && !renewed.has(slot)) renewed.set(slot, mark);
    }
    await reread();
    const slot = slotOf(slots());
    if (slot) await mark(slot.index);
  };
  const useSlot = (s) => {
    [picked, notes] = [s, {}];
    redraw();
    mark(s.index);
  };
  // « Joindre ici »: the worker puts the file, under its name, in the slot picked; it posts nothing to applAI.
  const join = async (f) => {
    notes = together() ? { [f.slot]: putBy(current()) === "agent" ? ATTACHED.refused : ALONE } : {};
    redraw();
    if (together()) return;
    await readSlots();
    const slot = holding(f) ?? slotOf(slots()); // the one that holds it, before the one picked
    if (!slot) notes[f.slot] = slots().length ? "Choisis un emplacement" : chooser() ? HIDDEN : "Aucun emplacement de fichier dans la page";
    else {
      const sent = { type: ATTACH, applicationId: id, tabId, slot: f.slot, index: slot.index, label: slot.label };
      const before = renewed.get(f.slot);
      const reply = await chrome.runtime.sendMessage(sent).catch(() => null);
      const overtaken = renewed.get(f.slot) !== before; // rendered again meanwhile: the page may hold the old one
      if (reply === "attached" && !overtaken) await renew(f.slot, false);
      if (reply !== "attached" || !overtaken) notes[f.slot] = ATTACHED[reply] ?? "applAI ne répond pas : rien n'a été joint.";
      await reread();
    }
    was.delete(f.slot); // the note just written is of the page as it is now
    redraw();
  };
  const attach = async (f) => {
    if (joining) return; // a second click while the page is read or the file fetched attaches once
    joining = join(f).finally(() => { joining = null; });
    await joining;
  };
  // A file rendered again waits for the attach under way, then goes: it is never dropped. That attach
  // may have put the old one: the file is marked again after it.
  const attachNew = async (f) => {
    delete notes[f.slot];
    renew(f.slot, true);
    redraw();
    while (joining) await joining;
    await renew(f.slot, true);
    await attach(f);
  };
  const own = (name) => {
    const f = current().files.find((one) => one.slot === name);
    const note = f && noteOf(f);
    return { again: f && button("Joindre ici", () => attach(f)), stale: old(name), alone: together() || (!slots().length && chooser()), note: note && h("p", { class: "note" }, note) };
  };
  const markNew = (slot) => { // a file the candidate attaches again, when they want to
    delete notes[slot];
    renew(slot, true);
  };
  return { nodes, names, unseen, readSlots, attachNew, join: own, renewed: markNew };
}
