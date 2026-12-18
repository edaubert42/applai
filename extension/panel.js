// The side panel beside a copilot tab's page, opened from the extension's window (popup.js). It
// lists the application's drafted answers and its letter by their question, read from the route the
// Correct screen reads, and the files the form gets, from copilot's status. A click on one outlines
// its field in the page; « Ajuster » posts the rewrite with one remark on it (applai.texts.correct),
// then wakes the code-fill loop (code_fill.js), which puts the new text in the page. applAI hands the
// new text to the loop's next read, so a field the candidate typed in by hand keeps their text:
// both texts are shown and nothing is posted before « Remplacer ». It sends nothing (ADR 0003).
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

// The answers, one picked at a time with its remark's box, and the files.
function answers(show, tabId, status, first) {
  const id = status.application_id, box = h("textarea", { rows: 3 }), keep = h("input", { type: "checkbox" });
  let draft = first, picked = null, message = "", hand = null, running = false;
  const button = (label, onclick, kind = "ghost") => h("button", { class: kind, type: "button", onclick }, label);
  const inPage = (answer, mark) => chrome.scripting.executeScript({ target: { tabId }, func: markField, args: [null, answer.label, mark] })
    .then(([read]) => read?.result ?? null, () => null); // a page Chrome does not script
  const asking = (answer) => h("div", { class: "ask" },
    h("label", {}, "Ce que tu veux changer", box),
    h("label", { class: "keep" }, keep, "Retenir pour la suite"),
    hand !== null && h("div", { class: "block warn" }, h("strong", {}, "Tu as modifié ce champ dans la page"),
      h("p", {}, "Dans la page :"), h("p", { class: "text" }, hand), h("p", {}, "Rédigé par applAI :"), h("p", { class: "text" }, shownOf(answer)),
      h("p", {}, "« Remplacer » ajuste le texte d'applAI et le met à la place du tien."),
      h("div", { class: "actions" }, button("Remplacer", () => rewrite(answer)))),
    running ? h("p", { class: "note" }, "Rédaction en cours…") : button("Ajuster", () => adjust(answer), "start"),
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
    [picked, message, hand] = [answer.id, "", null];
    draw();
    inPage(answer, true);
  };
  const adjust = async (answer) => {
    if (running) return; // a second click while the page is read posts nothing
    [message, hand] = ["", null];
    if (!box.value.trim()) {
      message = "Écris ce que tu veux changer";
      return draw();
    }
    running = true;
    const read = await inPage(answer, false);
    running = false;
    if (read?.value && !same(read.value, shownOf(answer))) {
      hand = read.value; // typed in by hand: the rewrite starts from applAI's text and replaces it
      return draw();
    }
    await rewrite(answer);
  };
  const rewrite = async (answer) => {
    [running, hand, message] = [true, null, ""];
    draw();
    const remark = { answer_id: answer.id, passage: shownOf(answer), text: box.value.trim(), keep: keep.checked };
    try {
      const answered = await call(`/api/applications/${id}/rewrite`, { remarks: [remark] });
      if (answered.ok) {
        [draft, box.value, message] = [answered.data, "", "Réponse ajustée : applAI la met dans la page."];
        chrome.runtime.sendMessage({ type: START, applicationId: id, tabId }).catch(() => {});
      } else message = typeof answered.data?.detail === "string" ? answered.data.detail : `applAI a refusé (${answered.status}).`;
    } catch {
      message = "applAI ne répond pas : rien n'a changé dans la page.";
    }
    running = false;
    draw();
  };
  draw();
}

if (location.pathname.endsWith("/panel.html")) {
  const view = document.getElementById("view");
  openPanel(view);
  chrome.tabs.onActivated.addListener(() => openPanel(view)); // the panel follows its window's tab
}
