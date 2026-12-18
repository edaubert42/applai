// The side panel beside a copilot tab's page, opened from the extension's window (popup.js). It
// lists the application's drafted answers and its letter by their question, read from the route the
// Correct screen reads, and the files the form gets, from copilot's status. A click on one outlines
// its field in the page; « Ajuster » posts the rewrite with one remark on it (applai.texts.correct),
// on the passage selected in the answer's text when there is one (only_passage), else on the whole
// text; « 3 variantes » asks for three versions (applai.texts.variants) and « Choisir » posts the one
// picked. Either wakes the code-fill loop (code_fill.js), which puts the new text in the page. applAI
// hands the new text to the loop's next read, so a field the candidate typed in by hand keeps their
// text: both texts are shown and nothing is posted before « Remplacer ». It sends nothing (ADR 0003).
import { call, file, h, statusPath } from "./popup.js";

const START = "applai-code-fill"; // code_fill.js's start of a loop
const ENDED = ["sent", "dropped"];
const NO_COPILOT = "Cet onglet n'est pas un onglet copilot : applAI n'y remplit aucune candidature.";

// Run in the page, alone: the field readForm names label (forms.js's labelOf, its mark dropped, or
// its fieldset's legend), outlined and scrolled to when mark is true, the one outlined before put
// back; what it shows (a file input: null), else null when no field has that label.
export function markField(root, label, mark) {
  root ??= document; // Chrome passes null for a root it cannot send
  const MARK = /\s*[*✱]\s*$/, KEY = "applaiOutline";
  const words = (node) => (node?.textContent ?? "").replace(/\s+/g, " ").trim();
  const ownWords = (node) => {
    const copy = node.cloneNode(true); // detached: the page sees nothing
    copy.querySelectorAll("input, select, textarea").forEach((control) => control.remove());
    return words(copy);
  };
  const named = (c) => c.getAttribute("aria-label")?.trim() ||
    (c.getAttribute("aria-labelledby")?.split(/\s+/) ?? []).map((id) => words(root.getElementById(id))).join(" ").trim();
  const labelOf = (c) => named(c) || [...(c.labels ?? [])].map(ownWords).join(" ").trim() ||
    c.getAttribute("placeholder")?.trim() || c.name || c.type;
  const field = [...root.querySelectorAll('textarea, input:not([type="hidden"])')].find((c) =>
    [labelOf(c), words(c.closest("fieldset")?.querySelector("legend"))].some((l) => l.replace(MARK, "").trim() === label));
  if (mark) {
    for (const old of root.querySelectorAll("[data-applai-outline]")) {
      old.style.outline = old.dataset[KEY];
      delete old.dataset[KEY];
    }
    if (field) {
      field.dataset[KEY] = field.style.outline;
      field.style.outline = "3px solid #1a73e8";
      field.scrollIntoView?.({ behavior: "smooth", block: "center" });
    }
  }
  return field ? { value: field.type === "file" ? null : field.value } : null;
}

// The active tab's copilot application, its answers and files; else why there are none.
let latest = 0; // the last opening: a reply to an earlier one draws nothing
export async function openPanel(view) {
  const mine = ++latest;
  const show = (...nodes) => mine === latest && view.replaceChildren(...nodes.flat().filter(Boolean));
  const say = (text) => show(h("p", { class: "note" }, text));
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const key = `copilot-tab:${tab?.id}`;
    // The page the filler took the tab to is no longer the offer: the window's click kept which one it was.
    const kept = (await chrome.storage.session.get(key))[key];
    const url = kept?.url ?? tab?.url ?? "";
    if (!/^https?:\/\//.test(url)) return say(NO_COPILOT);
    const status = await call(statusPath(url, kept?.card));
    const copilot = status.ok && status.data.language !== null && !ENDED.includes(status.data.state);
    if (status.status === 404 || (status.ok && !copilot)) return say(NO_COPILOT);
    if (!status.ok) return say(`applAI a répondu ${status.status} : réessaie dans un instant.`);
    const draft = await call(`/api/applications/${status.data.application_id}/draft`);
    if (!draft.ok) return say(`applAI a répondu ${draft.status} : réessaie dans un instant.`);
    answers(show, tab.id, status.data, draft.data);
  } catch {
    say("applAI ne répond pas : relance-le, puis rouvre ce panneau.");
  }
}

const shownOf = (answer) => answer.edited_text || answer.text; // as applAI reads it
const same = (a, b) => a.replace(/\s+/g, " ").trim() === b.replace(/\s+/g, " ").trim();

let watching = null; // the one « selectionchange » listener: a panel opened again takes the place of the last

// The answers, one picked at a time with its remark's box, and the files.
function answers(show, tabId, status, first) {
  const id = status.application_id, box = h("textarea", { rows: 3 }), keep = h("input", { type: "checkbox" });
  const only = h("input", { type: "checkbox" }), scope = h("label", { class: "keep" }); // scope: empty until a passage is selected
  let draft = first, picked = null, message = "", hand = null, again = null, running = false, passage = null, versions = null, current = null;
  const button = (label, onclick, kind = "ghost") => h("button", { class: kind, type: "button", onclick }, label);
  const inPage = (answer, mark) => chrome.scripting.executeScript({ target: { tabId }, func: markField, args: [null, answer.label, mark] })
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
  const asking = (answer) => h("div", { class: "ask" },
    (current = h("p", { class: "text current" }, shownOf(answer))),
    scope,
    h("label", {}, "Ce que tu veux changer", box),
    h("label", { class: "keep" }, keep, "Retenir pour la suite"),
    hand !== null && h("div", { class: "block warn" }, h("strong", {}, "Tu as modifié ce champ dans la page"),
      h("p", {}, "Dans la page :"), h("p", { class: "text" }, hand), h("p", {}, "Rédigé par applAI :"), h("p", { class: "text" }, shownOf(answer)),
      h("p", {}, "« Remplacer » remplace le texte de la page par celui d'applAI, ajusté ou choisi."),
      h("div", { class: "actions" }, button("Remplacer", () => again()))),
    running ? h("p", { class: "note" }, "Rédaction en cours…")
      : h("div", { class: "actions" }, button("Ajuster", () => adjust(answer), "start"), button("3 variantes", () => ask(answer))),
    versions && h("div", { class: "variants" }, versions.map((version, n) => h("div", { class: "block" },
      h("p", { class: "text" }, version.text), version.warnings.map((warning) => h("p", { class: "note" }, warning)),
      h("div", { class: "actions" }, button("Choisir", () => choose(answer, n), "start")))),
      h("div", { class: "actions" }, button("Garder l'actuelle", () => { versions = null; draw(); }))),
    message && h("p", { class: "note" }, message));
  const draw = () => show(
    h("h2", {}, "Réponses"),
    draft.answers.length
      ? h("ul", { class: "answers" }, draft.answers.map((answer) => h("li", {},
        button(answer.label, () => pick(answer), answer.id === picked ? "answer picked" : "answer"), answer.id === picked && asking(answer))))
      : h("p", { class: "note" }, "Aucune réponse rédigée pour l'instant."),
    h("h2", {}, "Fichiers transmis"),
    status.files.length ? h("ul", { class: "files" }, status.files.map(file)) : h("p", { class: "note" }, "Les fichiers ne sont pas encore prêts."),
  );
  const pick = (answer) => {
    [picked, message, hand, versions] = [answer.id, "", null, null];
    forget();
    draw();
    inPage(answer, true);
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
      return draw();
    }
    await act();
  };
  const adjust = (answer) => {
    if (box.value.trim()) return guarded(answer, () => rewrite(answer));
    message = "Écris ce que tu veux changer";
    draw();
  };
  // One call to applAI: its reply to done, else its message; the loop (code_fill.js) is woken when the page gets a text.
  const post = async (path, body, done, wake, down) => {
    [running, hand, message] = [true, null, ""];
    draw();
    try {
      const answered = await call(path, body, "POST");
      if (answered.ok) {
        done(answered.data);
        if (wake) chrome.runtime.sendMessage({ type: START, applicationId: id, tabId }).catch(() => {});
      } else message = typeof answered.data?.detail === "string" ? answered.data.detail : `applAI a refusé (${answered.status}).`;
    } catch {
      message = down;
    }
    running = false;
    draw();
  };
  const unchanged = "applAI ne répond pas : rien n'a changé dans la page.";
  const rewrite = (answer) => {
    const part = only.checked && passage !== null && shownOf(answer).includes(passage);
    const remark = { answer_id: answer.id, passage: part ? passage : shownOf(answer), text: box.value.trim(), keep: keep.checked, only_passage: part };
    return post(`/api/applications/${id}/rewrite`, { remarks: [remark] }, (data) => {
      [draft, box.value, message] = [data, "", "Réponse ajustée : applAI la met dans la page."];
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
  draw();
}

if (location.pathname.endsWith("/panel.html")) {
  const view = document.getElementById("view");
  openPanel(view);
  chrome.tabs.onActivated.addListener(() => openPanel(view)); // the panel follows its window's tab
}
