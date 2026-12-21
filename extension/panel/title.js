// The side panel's CV title line (copilot's status). « Garder » records it accepted; « Modifier »
// posts the text typed: applAI checks it and renders the CV again, then the panel attaches it as
// « Joindre ici » does; a refusal is shown and nothing is attached.
import { button, h } from "../popup.js";

// What it shows (applicationId, call, redraw: the panel's draw, current: the status read last, attach:
// the files' « Joindre ici », rendered: the CV's preview loads again): nodes() are its section, none
// while the status has no title line.
export function titleSection({ applicationId: id, call, redraw, current, attach, rendered }) {
  let typed = false, titleNote = "", titling = false; // the title's box typed in, what applAI answered, a post running
  const title = h("input", { type: "text", class: "title", oninput: () => { typed = true; } }); // the CV's title line
  const nodes = () => {
    const status = current();
    if (status.cv_title_line == null) return [];
    if (!typed) title.value = status.cv_title_line; // the status's, till typed in
    return [h("h2", {}, "Titre du CV"), title, titling ? h("p", { class: "note" }, "Envoi à applAI…")
      : h("div", { class: "actions" }, button("Garder", keepTitle), button("Modifier", editTitle, "start")),
    titleNote && h("p", { class: "note" }, titleNote)];
  };
  // « Garder » and « Modifier »: one post at a time; an edit applAI kept rendered the CV again, attached in its slot.
  const titleCall = async (path, body, said) => {
    if (titling) return; // a second click while applAI answers posts nothing
    [titling, titleNote] = [true, ""];
    redraw();
    let answered = null;
    try {
      answered = await call(path, body, "POST");
      const refused = typeof answered.data?.detail === "string" ? answered.data.detail : `applAI a refusé (${answered.status}).`;
      titleNote = answered.ok ? said : refused;
    } catch {
      titleNote = "applAI ne répond pas : le titre n'a pas changé.";
    }
    titling = false;
    redraw();
    if (!answered?.ok || !body) return;
    rendered(); // the CV was rendered again
    const cv = current().files.find((f) => f.slot === "cv");
    if (cv) await attach(cv);
  };
  const keepTitle = () => titleCall(`/api/applications/${id}/cv/headline/keep`, undefined, "Titre gardé.");
  const editTitle = () => titleCall(`/api/applications/${id}/cv/headline`, { text: title.value.trim() }, "Titre modifié : le CV est refait.");
  return { nodes };
}
