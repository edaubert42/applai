// The side panel's preview: a file's PDF (the CV, the letter) shown inside the panel, in an iframe on
// the URL applAI serves it at, in place of the screen's content, so the candidate reads what the form
// gets without leaving the page. applAI is asked for the file first (a GET: its route answers HEAD
// with 404); a file it no longer serves says so and shows no frame. It reads only and sends nothing
// (ADR 0003).
import { APPLAI, button, h } from "../popup.js";

const FIT = "#toolbar=0&navpanes=0&view=FitH"; // Chrome's viewer: no toolbar, no thumbnails, the page as wide as the panel
const SAYS = { gone: "Fichier indisponible", down: "applAI ne répond pas : l'aperçu n'est pas chargé." };

// What it shows (redraw: the panel's draw, current: the status read last, attach(f): « Joindre ici »
// on the file f, note(slot): how that went): nodes() are the screen
// while showing(); has(slot) says whether the status lists that file, open(slot) opens its preview,
// rendered(slot) says applAI rendered that file again, so its preview loads again; link(slot) opens its PDF.
export function previewSection({ redraw, current, attach, note }) {
  let said; // the note drawn
  let slot = null, reply = null, opens = 0, frame = null; // the file open, applAI's reply (null while asked), the openings begun, its iframe
  const renders = {}; // how many times each file was rendered again since the panel opened
  const fileOf = () => current().files.find((f) => f.slot === slot);
  const has = (name) => current().files.some((f) => f.slot === name);
  const showing = () => fileOf() !== undefined;
  const urlOf = (f) => APPLAI + f.url + (renders[f.slot] ? `?rendered=${renders[f.slot]}` : "");
  // Whether the frame is on screen as it should be: taking it out and back in would reload the PDF.
  const drawn = () => said === note(slot) && reply === "ok" && frame?.isConnected === true && frame.getAttribute("src") === urlOf(fileOf()) + FIT;
  const open = async (name) => {
    const mine = ++opens;
    [slot, reply] = [name, null];
    redraw();
    let answer = "down";
    try {
      const got = await fetch(urlOf(fileOf()));
      got.body?.cancel().catch(() => {}); // the PDF is the frame's to read, not this check's
      answer = got.ok ? "ok" : "gone";
    } catch { /* applAI is down: said below */ }
    if (mine !== opens) return; // closed, or another file opened, meanwhile
    reply = answer;
    redraw();
  };
  const close = () => {
    [slot, reply] = [null, null];
    opens++;
    redraw();
  };
  const rendered = (name) => {
    renders[name] = (renders[name] ?? 0) + 1;
    if (slot === name) return open(name);
  };
  const link = (name) => h("a", { class: "voir", href: urlOf(current().files.find((f) => f.slot === name)), target: "_blank", rel: "noopener" }, "Ouvrir le PDF");
  const nodes = () => {
    const f = fileOf(), url = urlOf(f);
    said = note(slot);
    if (reply === "ok" && frame?.getAttribute("src") !== url + FIT) frame = h("iframe", { class: "preview", src: url + FIT, title: f.name });
    return [button("Fermer l'aperçu", close), h("h2", {}, f.name),
      said && h("p", { class: "note" }, said),
      reply === "ok" && frame, reply === "ok" && h("div", { class: "actions" }, link(slot), button("Joindre ici", () => attach(f))),
      reply !== "ok" && h("p", { class: "note" }, SAYS[reply] ?? "Chargement de l'aperçu…")];
  };
  return { nodes, showing, drawn, has, open, rendered, link };
}
