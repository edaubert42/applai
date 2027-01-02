// The side panel's CV screen, opened by the overview's CV row: its PDF, the title line and the
// intro of copilot's status, and what CV tailoring changed for the offer (the draft's, read only).
// « Garder » records the title accepted; « Modifier » posts the text typed: applAI checks it and
// renders the CV again, then the panel attaches it as « Joindre ici » does; a refusal is shown and
// nothing is attached. It sends nothing (ADR 0003).
import { button, h, head } from "../popup.js";
import { lookup, t } from "../texts.js";
import { refusalOf } from "./lock.js";

const detail = (c) => (c.op === "reorder" ? c.new_items?.slice(0, 3).join(", ") : c.op === "drop" ? c.old_text : c.op === "reword" ? c.edited_text || c.new_text : ""); // under a change's words

// What it shows (applicationId, call, redraw: the panel's draw, current: the status read last,
// draft: the draft read last, preview: the CV's « Aperçu » and PDF, files: attaches the CV and says
// how it went, back: reads the overview's page again): nodes() are the screen once opened by open() (the
// overview's CV row), none before; row() is that way in while the status lists no CV file.
export function cvSection({ applicationId: id, call, redraw, current, draft, preview, files, back }) {
  let opened = false, posting = null, introPut = false; // the screen shown; the box whose post is running; the candidate put their own intro
  const boxOf = (input, ...more) => {
    const label = h("span", { class: "note" });
    const box = { input, label, card: h("div", { class: "box" }, h("div", { class: "line" }, label, ...more), input), typed: false, note: "" }; // the box typed in, what applAI answered
    input.addEventListener("input", () => { box.typed = true; redraw(); });
    return box;
  };
  const title = boxOf(h("input", { type: "text", class: "title", "aria-label": t("cv.title.label") }), button(t("cv.title.keep"), () => keepTitle(), "back"));
  const intro = boxOf(h("textarea", { class: "intro", rows: 4, "aria-label": t("cv.intro.label") }));
  const section = (box, heading, value, modify) => {
    if (value == null) return [];
    if (!box.typed) box.input.value = value; // the status's, till typed in
    box.label.textContent = heading;
    return [box.card, posting === box && h("p", { class: "note" }, t("cv.sending")),
      box.typed && !posting && h("div", { class: "actions" }, button(t("cv.modify"), modify, "start")), box.note && h("p", { class: "note" }, box.note)];
  };
  // One post at a time (applAI renders one CV at a time); an edit it kept rendered the CV again, attached in its slot.
  const post = async (box, path, body, said, unchanged) => {
    if (posting) return; // a second click while applAI answers posts nothing
    [posting, box.note] = [box, ""];
    redraw();
    let answered = null;
    try {
      answered = await call(`/api/applications/${id}/cv/${path}`, body, "POST");
      box.note = answered.ok ? said : refusalOf(answered);
    } catch {
      box.note = unchanged;
    }
    posting = null;
    redraw();
    if (!answered?.ok || !body) return;
    if (box === intro) introPut = true;
    preview.rendered("cv"); // the CV was rendered again
    const read = reread(box); // its changes too, while it is attached
    const cv = current().files.find((f) => f.slot === "cv");
    if (cv) await files.attachNew(cv);
    await read;
  };
  // Kept apart from the answers' draft, which is not replaced while an answer's post runs.
  let own = null, reads = 0; // the draft read after the last edit, the reads begun
  const reread = async (box) => {
    const mine = ++reads;
    const fresh = await call(`/api/applications/${id}/draft`).catch(() => null);
    if (mine !== reads) return; // an older read answered last is dropped
    if (fresh?.ok) own = fresh.data;
    else box.note += ` ${t("cv.not_read")}`;
    redraw();
  };
  const keepTitle = () => post(title, "headline/keep", undefined, t("cv.title.kept"), t("cv.title.stopped"));
  const editTitle = () => post(title, "headline", { text: title.input.value.trim() }, t("cv.title.changed"), t("cv.title.stopped"));
  const editIntro = () => post(intro, "intro", { text: intro.input.value.trim() }, t("cv.intro.changed"), t("cv.intro.stopped"));
  // What CV tailoring changed that the CV holds: not a change rejected, nor an intro dropped to fit one page.
  const held = () => {
    const { cv_changes: all, cv_warning: warning } = own ?? draft();
    return all.filter((c) => c.status !== "rejected" && !(c.op === "intro" && warning?.includes("cv_intro_over_one_page")));
  };
  // The tailored intro was refused for its words: the CV has its contract's, till the candidate's own.
  const refusedIntro = () => !introPut && (own ?? draft()).cv_warning?.includes("cv_intro_refused");
  const open = () => {
    opened = true;
    redraw();
    preview.open("cv");
  };
  const leave = async () => { // the overview shows again, its page read again first
    await back();
    opened = false;
    redraw();
  };
  const ofOffer = ({ cv_headline: line, title: offer }) => Boolean(line) && offer.toLowerCase().includes(line.toLowerCase()); // not a title the candidate typed
  const editable = () => (current().cv_title_line ?? current().cv_intro) != null;
  const row = () => !preview.has("cv") && editable() && button("CV", open, "answer");
  const nodes = () => {
    if (!opened) return [];
    const changes = held(), { again, note, alone } = files.join("cv");
    const cv = current().files.find((f) => f.slot === "cv");
    return [
      head("CV", leave, cv && h("span", { class: "note" }, t(cv.warning ? "cv.unfit" : "cv.fits"))),
      ...preview.nodes("cv"),
      ...section(title, t(title.typed || !ofOffer(own ?? draft()) ? "cv.title.heading" : "cv.title.from_offer"), current().cv_title_line, editTitle),
      ...section(intro, t(changes.some((c) => c.op === "intro") ? "cv.intro.tailored" : "cv.intro.heading"), current().cv_intro, editIntro),
      refusedIntro() && h("p", { class: "note" }, t("cv.intro.refused")),
      changes.length > 0 && h("h2", {}, t("cv.changes")),
      changes.length > 0 && h("ul", { class: "changes" }, changes.map((c) => h("li", { class: "dot in" }, lookup(`cv.change.${c.op}`) ?? c.op, detail(c) && h("p", { class: "note" }, detail(c))))),
      cv && h("div", { class: "actions" }, preview.link("cv"), again),
      note,
      editable() && h("p", { class: "note" }, t(alone ? "cv.after.alone" : "cv.after")),
    ];
  };
  return { nodes, row, open };
}
