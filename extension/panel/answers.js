// The side panel's answers: the application's drafted answers and its letter by their question, one
// picked at a time, its text as paragraphs with its count, whether the page shows it and a copy
// button, and its remark's box. A click outlines its field in the page; « Ajuster » (the box) or a
// quick remark (« Plus court ») posts the rewrite with one remark on it (applai.texts.correct), on
// the passage selected in the answer's text when there is one (only_passage), else on the whole
// text. A letter of two paragraphs or more shows each as a card with a box to tick: a ticked card has
// its own remark and one click posts them all (only_passage, unless a remark on the whole text is typed
// too: the whole text is then drafted again, that remark its instruction). « 3 variantes » asks for three
// versions (applai.texts.variants) and « Choisir » posts the one picked. Either wakes the code-fill
// loop (code_fill.js), which puts the new text in the page. applAI hands the new text to the loop's
// next read, so a field the candidate typed in by hand keeps their text: both texts are shown and
// nothing is posted before « Remplacer ». A letter the form gets as a file has two sides, its PDF
// (« Aperçu », preview.js) and its paragraphs. In a page code does not fill (an agent did, by_code
// false), only a fill again puts the new text there (putBy): else the candidate is told to copy it, or
// to attach the letter's new PDF, no loop is woken and what the page holds is never said replaced.
import { readForm } from "../forms.js";
import { button, h, head, segmented, worded } from "../popup.js";
import { isOne, lookup, t } from "../texts.js";
import { refusalOf } from "./lock.js";
import { markSlot } from "./page.js";

const START = "applai-code-fill"; // code_fill.js's start of a loop
export const shownOf = (answer) => answer.edited_text || answer.text; // as applAI reads it
// The answer's field among those readForm lists: the nth under its own label (label: a question asked, if one was).
export const fieldOf = (answer, fields) => fields.filter((f) => f.label === (answer.field_label ?? answer.label))[answer.field_nth ?? 0];
export const same = (a, b) => a.replace(/\s+/g, " ").trim() === b.replace(/\s+/g, " ").trim();

// Who puts a new text in the page: "applai", code or the fill still to plan; in a page an agent fills,
// "agent" while its fill is asked or runs, "stopped" once that one failed, else "candidate", as in one taken over.
export const putBy = ({ by_code: byCode, state, filling_again: again, by_hand: byHand, fill_error: failed, taken_over: taken }) => {
  if (taken && !again) return "candidate";
  if (byCode !== false || ["created", "form_captured", "drafted"].includes(state)) return "applai";
  if (!again && (state !== "answers_checked" || byHand)) return "candidate";
  return failed ? "stopped" : "agent";
};
// The remarks one click posts, as their buttons read.
const quickOf = (kind) => [t("answers.quick.shorter"), t("answers.quick.concrete"), t(kind === "cover_letter" ? "answers.quick.less_formal" : "answers.quick.personal")];
const paragraphsOf = (text) => text.split(/\n\s*\n/).map((part) => part.trim()).filter(Boolean);
const ICONS = { // inline, 16 px
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  send: '<path d="M12 19V5M6 11l6-6 6 6"/>',
};
const iconButton = (name, label, onclick, kind) => {
  const icon = h("button", { class: kind, type: "button", title: label, "aria-label": label, onclick });
  icon.innerHTML = `<svg data-icon="${name}" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;
  return icon;
};
export const copyButton = (copied, onclick) => iconButton(copied ? "check" : "copy", t("answers.copy"), onclick, "copy");

let watching = null; // the one « selectionchange » listener: a panel opened again takes the place of the last
let focusing = null; // the one « focus » listener, likewise

// What it shows (applicationId, tabId, call, redraw: the panel's draw, current: the status read last,
// preview: the letter's PDF, join: its « Joindre ici », renewed: marks it rendered again (files.js),
// first: the draft read first, back: reads the overview's page again): nodes() are the answer picked alone, none when no answer is; draft() is the draft, pick(a)
// picks an answer and reader() is what opens the letter on its PDF, none with no letter to pick;
// refresh() reads the draft again, false when applAI does not answer, or takes the one given (question.js).
export function answersSection({ applicationId: id, tabId, call, redraw, current: status, preview, join, renewed, first, back }) {
  const box = h("textarea", { rows: 3, placeholder: t("answers.change.placeholder"), "aria-label": t("answers.change.label") }), keep = h("input", { type: "checkbox" });
  const only = h("input", { type: "checkbox" }), scope = h("label", { class: "keep" }); // scope: empty until a passage is selected
  let draft = first, picked = null, message = "", hand = null, again = null, running = false, passage = null, versions = null, current = null;
  let reading = false; // the letter's PDF shown, not its paragraphs
  let onPage = null, copied = false, timer = 0; // onPage: the text of the picked answer's field in the page; copied: the check shows
  const ticked = new Set(), notes = new Map(); // the paragraphs ticked, and each one's remark box (kept while unticked)
  let edits = 0; // the answers changed by the candidate: a draft read before the last is out of date
  const run = (func, ...args) => chrome.scripting.executeScript({ target: { tabId }, func, args: [null, ...args] })
    .then(([read]) => read?.result ?? null, () => null); // a page Chrome does not script
  const inPage = async (answer, mark) => {
    const fields = await run(readForm, false, true) ?? [], field = fieldOf(answer, fields);
    if (mark) await run(markSlot, fields.indexOf(field), true, true);
    return typeof field?.value === "string" ? field : null;
  };
  // The stretch of the text a selection covers: the cards' « § n » labels and boxes are no part of it.
  const covered = (range, text) => {
    let at = 0, from = null, to = 0;
    for (const p of current.querySelectorAll("p")) {
      const start = text.indexOf(p.textContent, at);
      at = start + p.textContent.length;
      if (!range.intersectsNode(p)) continue;
      const part = document.createRange(), before = document.createRange();
      part.selectNodeContents(p);
      before.selectNodeContents(p);
      if (p.contains(range.startContainer)) part.setStart(range.startContainer, range.startOffset);
      if (p.contains(range.endContainer)) part.setEnd(range.endContainer, range.endOffset);
      before.setEnd(part.startContainer, part.startOffset);
      if (!part.toString().trim()) continue;
      from ??= start + before.toString().length;
      to = start + before.toString().length + part.toString().length;
    }
    return from === null ? "" : text.slice(from, to).trim();
  };
  // What the mouse selected in the text shown, kept: a click in the box takes the selection away.
  const look = () => {
    const chosen = getSelection(), range = chosen?.rangeCount && !chosen.isCollapsed && chosen.getRangeAt(0);
    if (!range || !current?.contains(range.commonAncestorContainer)) return;
    const answer = draft.answers.find((a) => a.id === picked), text = answer && covered(range, shownOf(answer));
    if (!text) return;
    [passage, only.checked] = [text, true];
    scope.replaceChildren(only, t("answers.passage"));
  };
  const forget = () => { passage = null; scope.replaceChildren(); ticked.clear(); notes.clear(); };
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
      [copied, message] = [false, t("answers.copy_refused")];
    }
    redraw();
  };
  const card = (text, n) => {
    if (!notes.has(n)) notes.set(n, h("textarea", { rows: 2, placeholder: t("answers.change.placeholder"), "aria-label": t("answers.remark", { n: n + 1 }) }));
    return h("div", { class: ticked.has(n) ? "card ticked" : "card" },
      h("label", { class: "tick" }, `§ ${n + 1}`, h("input", { type: "checkbox", checked: ticked.has(n), onchange: (event) => { ticked[event.target.checked ? "add" : "delete"](n); redraw(); } })),
      h("p", {}, text), ticked.has(n) && notes.get(n));
  };
  const filed = (answer) => answer.kind === "cover_letter" && preview.has("cover_letter"); // the form takes it as a file
  // What is said of a text adjusted or picked, by who puts it in the page now, until a later fill is
  // stored: that one put it there. The PDF the candidate attaches is said by toReplace.
  const adjusted = (answer, said) => {
    const fills = status().fill_count, file = filed(answer);
    if (file && putBy(status()) !== "applai") {
      renewed("cover_letter");
      preview.rendered("cover_letter");
    }
    return () => {
      const by = putBy(status()), done = status().by_code === false && status().fill_count > fills;
      return done || (file && by === "candidate") ? "" : t("answers.said", { said, put: lookup(`answers.put.${by}`) ?? by });
    };
  };
  const told = () => { // the message, one of adjusted's as the status is now
    const text = typeof message === "function" ? message() : message;
    return text && h("p", { class: "note" }, text);
  };
  const replacing = (stale) => stale && putBy(status()) === "candidate" && h("p", { class: "note" }, t(status().letter_with_cv ? "answers.letter.refill" : "answers.letter.replace"));
  const toReplace = (answer) => {
    const { again: attach, note, stale } = filed(answer) && putBy(status()) === "candidate" ? join("cover_letter") : {};
    return [replacing(stale), stale && !status().letter_with_cv && h("div", { class: "actions" }, attach), note];
  };
  const cardsOf = (answer) => answer.kind === "cover_letter" && paragraphsOf(shownOf(answer)).length > 1;
  const asking = (answer) => {
    const parts = paragraphsOf(shownOf(answer)), cards = cardsOf(answer), chosen = [...ticked].sort((a, b) => a - b);
    const named = chosen.map((n) => `§ ${n + 1}`), last = named.pop(), whole = t("answers.whole"); // whole: the box of a letter shown as cards
    const list = named.length ? t("answers.and", { first: named.join(", "), last }) : last;
    const label = list ? t("answers.rewrite", { list }) : t("answers.rewrite_all");
    box.setAttribute("aria-label", cards ? whole : t("answers.change.label"));
    const variants = !running && button(t("answers.variants"), () => ask(answer));
    const quick = running ? h("p", { class: "note" }, t("answers.drafting"))
      : h("div", { class: "actions quick" }, quickOf(answer.kind).map((text) => button(text, () => guarded(answer, () => rewrite(answer, text)))));
    const length = shownOf(answer).length;
    return h("div", { class: "ask" },
    (current = h("div", { class: cards ? "current" : "current box" }, cards ? parts.map(card) : parts.map((text) => h("p", {}, text)))),
    h("p", { class: "note meta" }, h("span", {}, `${t(isOne(length) ? "answers.characters.one" : "answers.characters", { n: length })} · ${t(isOne(parts.length) ? "answers.paragraphs.one" : "answers.paragraphs", { n: parts.length })}`),
      onPage !== null && (same(onPage, shownOf(answer)) ? h("span", { class: "same" }, t("answers.same")) : h("span", {}, t("overview.answer.edited")))),
    !cards && h("div", { class: "actions" }, copyButton(copied, () => copy(answer)), variants),
    !cards && quick,
    scope,
    cards ? h("label", {}, whole, box) : h("div", { class: "send" }, box, !running && iconButton("send", t("answers.adjust"), () => adjust(answer), "start")),
    cards ? quick : h("p", { class: "note hint" }, t("answers.hint")),
    h("label", { class: "keep" }, keep, t("answers.keep")),
    cards && !running && button(label, () => adjustCards(answer, chosen), "start"),
    cards && variants,
    hand !== null && h("div", { class: "block warn" }, h("strong", {}, t("answers.hand.title")),
      h("p", {}, t("answers.hand.page")), h("p", { class: "text" }, hand), h("p", {}, t("answers.hand.applai")), h("p", { class: "text" }, shownOf(answer)),
      h("p", {}, t("answers.hand.help")),
      h("div", { class: "actions" }, button(t("answers.hand.replace"), () => again()))),
    versions && h("div", { class: "variants" }, versions.map((version, n) => h("div", { class: "block" },
      h("p", { class: "text" }, version.text), version.warnings.map((warning) => h("p", { class: "note" }, worded(warning))),
      h("div", { class: "actions" }, button(t("answers.choose"), () => choose(answer, n), "start")))),
      h("div", { class: "actions" }, button(t("answers.keep_current"), () => { versions = null; redraw(); }))),
    toReplace(answer),
    told());
  };
  const nodes = () => {
    const answer = draft.answers.find((a) => a.id === picked);
    if (!answer) return [];
    const copying = copyButton(copied, () => copy(answer));
    const sides = filed(answer) && segmented("letter", [["pdf", t("files.preview")], ["text", t("answers.side.text")]], reading ? "pdf" : "text", (side) => read(side === "pdf"));
    if (!sides || !reading) return [head(answer.label, leave, cardsOf(answer) && copying), sides, asking(answer)];
    const { again: attach, note, stale } = join("cover_letter");
    return [head(answer.label, leave), sides, ...preview.nodes("cover_letter"), replacing(stale),
      h("div", { class: "actions" }, preview.link("cover_letter"), copying, button(t("answers.adjust"), () => read(false)), attach), note, told()];
  };
  const read = (pdf) => {
    reading = pdf;
    redraw();
    if (pdf) preview.open("cover_letter");
  };
  const reader = () => {
    const letter = draft.answers.find((a) => a.kind === "cover_letter");
    return letter && (() => { pick(letter); read(true); });
  };
  const leave = async () => { // the overview shows again, its page read again first
    await back();
    picked = null;
    redraw();
  };
  const pick = (answer) => {
    [picked, message, hand, versions, onPage, copied, reading] = [answer.id, "", null, null, null, false, false];
    forget();
    redraw();
    readPage(answer, true);
  };
  // What changes the page's field: a field typed in by hand is shown beside applAI's text first.
  const guarded = async (answer, act) => {
    if (running) return; // a second click while the page is read posts nothing
    if (putBy(status()) !== "applai") return act(); // the text itself replaces nothing there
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
    message = t("answers.write");
    redraw();
  };
  const adjustCards = (answer, chosen) => { // each ticked paragraph needs its remark; none ticked, the whole text does
    const blank = chosen.find((n) => !notes.get(n)?.value.trim());
    if (blank !== undefined) message = t("answers.write_at", { n: blank + 1 });
    else if (chosen.length || box.value.trim()) return guarded(answer, () => rewrite(answer, null, chosen));
    else message = t("answers.write");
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
        if (wake && putBy(status()) === "applai") chrome.runtime.sendMessage({ type: START, applicationId: id, tabId }).catch(() => {});
      } else {
        if (answered.data?.detail === "refused_changed") { // it says to read the text: the one applAI has now
          const fresh = await call(`/api/applications/${id}/draft`);
          if (fresh.ok) await refresh(fresh.data);
        }
        message = refusalOf(answered);
      }
    } catch {
      message = down;
    }
    running = false;
    redraw();
  };
  const unchanged = t("answers.unchanged");
  const rewrite = (answer, quick = null, chosen = []) => { // a quick remark leaves the box as it is
    const text = quick ?? box.value.trim(), part = only.checked && passage !== null && shownOf(answer).includes(passage);
    const remarks = chosen.length
      ? chosen.map((n) => ({ answer_id: answer.id, passage: paragraphsOf(shownOf(answer))[n], text: notes.get(n).value.trim(), keep: keep.checked, only_passage: !text }))
      : [{ answer_id: answer.id, passage: part ? passage : shownOf(answer), text, keep: keep.checked, only_passage: part }];
    return post(`/api/applications/${id}/rewrite`, chosen.length && text ? { remarks, instruction: text } : { remarks }, (data) => {
      [draft, message] = [data, adjusted(answer, t("answers.adjusted"))];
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
    [draft, versions, box.value, message] = [data, null, "", adjusted(answer, t("answers.chosen"))];
    forget();
  }, true, unchanged));
  // The draft read again, unless the candidate changed an answer since it began.
  const refresh = async (given = null) => {
    const before = given ? ++edits : edits, fresh = given ? { ok: true, data: given } : await call(`/api/applications/${id}/draft`);
    if (!fresh.ok) return false;
    if (before === edits && (given || !running)) {
      const [was, is] = [draft, fresh.data].map((d) => d.answers.find((a) => a.id === picked));
      // Ticks, remarks and « Remplacer » are about the old text's paragraphs.
      if (was && is && shownOf(was) !== shownOf(is)) { forget(); [message, hand] = ["", null]; }
      draft = fresh.data;
    }
    return true;
  };
  return { nodes, refresh, pick, reader, draft: () => draft };
}
