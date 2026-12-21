// The side panel's answers: the application's drafted answers and its letter by their question, one
// picked at a time, its text as paragraphs with its count, whether the page shows it and a copy
// button, and its remark's box. A click outlines its field in the page; « Ajuster » (the box) or a
// quick remark (« Plus court ») posts the rewrite with one remark on it (applai.texts.correct), on
// the passage selected in the answer's text when there is one (only_passage), else on the whole
// text; « 3 variantes » asks for three
// versions (applai.texts.variants) and « Choisir » posts the one picked. Either wakes the code-fill
// loop (code_fill.js), which puts the new text in the page. applAI hands the new text to the loop's
// next read, so a field the candidate typed in by hand keeps their text: both texts are shown and
// nothing is posted before « Remplacer ».
import { button, h } from "../popup.js";
import { markField } from "./page.js";

const START = "applai-code-fill"; // code_fill.js's start of a loop
export const shownOf = (answer) => answer.edited_text || answer.text; // as applAI reads it
export const onPageAs = (answer) => answer.field_label ?? answer.label; // label: a question asked, if one was
export const same =(a, b) => a.replace(/\s+/g, " ").trim() === b.replace(/\s+/g, " ").trim();

const QUICK = ["Plus court", "Plus concret", "Plus personnel"]; // remarks one click posts
const paragraphsOf = (text) => text.split(/\n\s*\n/).map((part) => part.trim()).filter(Boolean);
const ICONS = { // inline, 16 px
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
};
const copyButton = (copied, onclick) => {
  const copy = h("button", { class: "copy", type: "button", title: "Copier", "aria-label": "Copier", onclick });
  const name = copied ? "check" : "copy";
  copy.innerHTML = `<svg data-icon="${name}" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;
  return copy;
};

let watching = null; // the one « selectionchange » listener: a panel opened again takes the place of the last
let focusing = null; // the one « focus » listener, likewise

// What it shows (applicationId, tabId, call, redraw: the panel's draw, first: the draft read first,
// back: reads the overview's page again): nodes() are the answer picked alone, none when no answer
// is; answers() are the draft's and pick(a) picks one; refresh() reads the draft again, false when
// applAI does not answer; take(d) holds the draft d.
export function answersSection({ applicationId: id, tabId, call, redraw, first, back }) {
  const box = h("textarea", { rows: 3, placeholder: "Demande un changement…", "aria-label": "Ce que tu veux changer" }), keep = h("input", { type: "checkbox" });
  const only = h("input", { type: "checkbox" }), scope = h("label", { class: "keep" }); // scope: empty until a passage is selected
  let draft = first, picked = null, message = "", hand = null, again = null, running = false, passage = null, versions = null, current = null;
  let onPage = null, copied = false, timer = 0; // onPage: the text of the picked answer's field in the page; copied: the check shows
  let edits = 0; // the answers changed by the candidate: a draft read before the last is out of date
  const inPage = (answer, mark) => chrome.scripting.executeScript({ target: { tabId }, func: markField, args: [null, onPageAs(answer), mark] })
    .then(([read]) => read?.result ?? null, () => null); // a page Chrome does not script
  // What the mouse selected in the text shown, kept: a click in the box takes the selection away.
  const look = () => {
    const chosen = getSelection(), text = chosen?.rangeCount && !chosen.isCollapsed && chosen.toString().trim();
    if (!text || !current?.contains(chosen.getRangeAt(0).commonAncestorContainer)) return;
    [passage, only.checked] = [text, true];
    scope.replaceChildren(only, "Seulement ce passage");
  };
  const forget = () => { passage = null; scope.replaceChildren(); };
  if (watching) document.removeEventListener("selectionchange", watching);
  document.addEventListener("selectionchange", (watching = look));
  // What the page's field holds, kept for the answer picked: read when it is picked and when the panel takes the focus.
  const readPage = async (answer, mark) => {
    const read = await inPage(answer, mark);
    if (picked !== answer.id) return;
    onPage = read?.value?.trim() ? read.value : null;
    redraw();
  };
  if (focusing) window.removeEventListener("focus", focusing);
  window.addEventListener("focus", (focusing = () => { const answer = draft.answers.find((a) => a.id === picked); if (answer) readPage(answer, false); }));
  const copy = async (answer) => {
    clearTimeout(timer);
    message = "";
    try {
      await navigator.clipboard.writeText(shownOf(answer));
      copied = true;
      timer = setTimeout(() => { copied = false; redraw(); }, 1500);
    } catch {
      [copied, message] = [false, "Chrome a refusé la copie"];
    }
    redraw();
  };
  const asking = (answer) => h("div", { class: "ask" },
    h("div", { class: "shown" },
      (current = h("div", { class: "current" }, paragraphsOf(shownOf(answer)).map((text) => h("p", {}, text)))),
      copyButton(copied, () => copy(answer))),
    h("p", { class: "note meta" }, h("span", {}, `${shownOf(answer).length} caractères · ${paragraphsOf(shownOf(answer)).length} paragraphes`),
      onPage !== null && h("span", {}, same(onPage, shownOf(answer)) ? "Identique à la page" : "Modifiée dans la page")),
    scope,
    h("div", { class: "send" }, box, !running && button("Ajuster", () => adjust(answer), "start")),
    h("label", { class: "keep" }, keep, "Retenir pour la suite"),
    hand !== null && h("div", { class: "block warn" }, h("strong", {}, "Tu as modifié ce champ dans la page"),
      h("p", {}, "Dans la page :"), h("p", { class: "text" }, hand), h("p", {}, "Rédigé par applAI :"), h("p", { class: "text" }, shownOf(answer)),
      h("p", {}, "« Remplacer » remplace le texte de la page par celui d'applAI, ajusté ou choisi."),
      h("div", { class: "actions" }, button("Remplacer", () => again()))),
    running ? h("p", { class: "note" }, "Rédaction en cours…")
      : h("div", { class: "actions" }, QUICK.map((text) => button(text, () => guarded(answer, () => rewrite(answer, text)))), button("3 variantes", () => ask(answer))),
    versions && h("div", { class: "variants" }, versions.map((version, n) => h("div", { class: "block" },
      h("p", { class: "text" }, version.text), version.warnings.map((warning) => h("p", { class: "note" }, warning)),
      h("div", { class: "actions" }, button("Choisir", () => choose(answer, n), "start")))),
      h("div", { class: "actions" }, button("Garder l'actuelle", () => { versions = null; redraw(); }))),
    message && h("p", { class: "note" }, message));
  const nodes = () => {
    const answer = draft.answers.find((a) => a.id === picked);
    return answer ? [button("‹ Tout", leave), h("h2", {}, answer.label), asking(answer)] : [];
  };
  const leave = async () => { // the overview shows again, its page read again first
    await back();
    picked = null;
    redraw();
  };
  const pick = (answer) => {
    [picked, message, hand, versions, onPage, copied] = [answer.id, "", null, null, null, false];
    forget();
    redraw();
    readPage(answer, true);
  };
  // What changes the page's field: a field typed in by hand is shown beside applAI's text first.
  const guarded = async (answer, act) => {
    if (running) return; // a second click while the page is read posts nothing
    [message, hand] = ["", null];
    running = true;
    const read = await inPage(answer, false);
    running = false;
    if (read?.value && !same(read.value, shownOf(answer))) {
      [hand, again] = [read.value, act]; // « Remplacer » goes on, and the page's text goes
      return redraw();
    }
    await act();
  };
  const adjust = (answer) => {
    if (box.value.trim()) return guarded(answer, () => rewrite(answer));
    message = "Écris ce que tu veux changer";
    redraw();
  };
  // One call to applAI: its reply to done, else its message; the loop (code_fill.js) is woken when the page gets a text.
  const post = async (path, body, done, wake, down) => {
    [running, hand, message] = [true, null, ""];
    redraw();
    try {
      const answered = await call(path, body, "POST");
      if (answered.ok) {
        done(answered.data);
        edits++;
        if (wake) chrome.runtime.sendMessage({ type: START, applicationId: id, tabId }).catch(() => {});
      } else message = typeof answered.data?.detail === "string" ? answered.data.detail : `applAI a refusé (${answered.status}).`;
    } catch {
      message = down;
    }
    running = false;
    redraw();
  };
  const unchanged = "applAI ne répond pas : rien n'a changé dans la page.";
  const rewrite = (answer, quick = null) => { // a quick remark leaves the box as it is
    const text = quick ?? box.value.trim(), part = only.checked && passage !== null && shownOf(answer).includes(passage);
    const remark = { answer_id: answer.id, passage: part ? passage : shownOf(answer), text, keep: keep.checked, only_passage: part };
    return post(`/api/applications/${id}/rewrite`, { remarks: [remark] }, (data) => {
      [draft, message] = [data, "Réponse ajustée : applAI la met dans la page."];
      if (quick === null) box.value = "";
      forget();
    }, true, unchanged);
  };
  const ask = (answer) => {
    const instruction = box.value.trim();
    versions = null; // a failed ask leaves no earlier ones to pick
    return post(`/api/applications/${id}/answers/${answer.id}/variants`, instruction ? { instruction } : {}, (data) => { versions = data; }, false, unchanged);
  };
  const choose = (answer, n) => guarded(answer, () => post(`/api/applications/${id}/answers/${answer.id}/variants/${n}`, {}, (data) => {
    [draft, versions, box.value, message] = [data, null, "", "Variante choisie : applAI la met dans la page."];
    forget();
  }, true, unchanged));
  // The draft read again, unless the candidate changed an answer since it began.
  const refresh = async () => {
    const before = edits, fresh = await call(`/api/applications/${id}/draft`);
    if (!fresh.ok) return false;
    if (before === edits && !running) draft = fresh.data;
    return true;
  };
  // The draft applAI answered another section's post with (question.js): an older read does not put it back.
  const take = (fresh) => { [draft, edits] = [fresh, edits + 1]; };
  return { nodes, refresh, pick, take, answers: () => draft.answers };
}
