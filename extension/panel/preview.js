// The side panel's preview: a file's PDF (the CV, the letter) shown in its screen, in an iframe on
// the URL applAI serves it at, so the candidate reads what the form gets without leaving the page.
// applAI is asked for the file first (a GET: its route answers HEAD with 404); a file it no longer
// serves says so and shows no frame. It reads only and sends nothing (ADR 0003).
import { APPLAI, h } from "../popup.js";

const FIT = "#toolbar=0&navpanes=0&view=FitH"; // Chrome's viewer: no toolbar, no thumbnails, the page as wide as the panel
const SAYS = { gone: "Fichier indisponible", down: "applAI ne répond pas : l'aperçu n'est pas chargé." };

// What it shows (redraw: the panel's draw, current: the status read last): has(slot) says whether the
// status lists that file, open(slot) loads it, nodes(slot) is its frame, always the same node till it
// loads again, or why there is none; rendered(slot) says applAI rendered that file again, so it loads
// again; link(slot) opens its PDF in a tab.
export function previewSection({ redraw, current }) {
  let slot = null, reply = null, asked = false, opens = 0, frame = null; // the file open, applAI's reply, whether it was asked, the openings begun, its iframe
  const renders = {}; // how many times each file was rendered again since the panel opened
  const fileOf = (name) => current().files.find((f) => f.slot === name);
  const has = (name) => fileOf(name) !== undefined;
  const urlOf = (f) => APPLAI + f.url + (renders[f.slot] ? `?rendered=${renders[f.slot]}` : "");
  const load = async () => {
    const mine = ++opens;
    asked = true;
    let answer = "down";
    try {
      const got = await fetch(urlOf(fileOf(slot)));
      got.body?.cancel().catch(() => {}); // the PDF is the frame's to read, not this check's
      answer = got.ok ? "ok" : "gone";
    } catch { /* applAI is down: said below */ }
    if (mine !== opens) return; // another opening meanwhile
    reply = answer;
    redraw();
  };
  const open = (name) => {
    opens++;
    [slot, reply, asked] = [name, null, false];
    redraw(); // nodes() loads it, now or once the status lists it
  };
  const rendered = (name) => {
    renders[name] = (renders[name] ?? 0) + 1;
    if (slot === name) return open(name);
  };
  const link = (name) => h("a", { class: "voir", href: urlOf(fileOf(name)), target: "_blank", rel: "noopener" }, "Ouvrir le PDF");
  const nodes = (name) => {
    if (!has(name)) return [];
    if (slot === name && !asked) load();
    if (slot !== name || reply !== "ok") return [h("p", { class: "note" }, SAYS[slot === name ? reply : null] ?? "Chargement de l'aperçu…")];
    const src = urlOf(fileOf(name)) + FIT;
    if (frame?.getAttribute("src") !== src) frame = h("iframe", { class: "preview", src, title: fileOf(name).name });
    return [frame];
  };
  return { nodes, has, open, rendered, link };
}
