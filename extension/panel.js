// The side panel beside a copilot tab's page, opened from the extension's window (popup.js). It
// lists the application's drafted answers and its letter by their question, read from the route the
// Correct screen reads, and the files the form gets, from copilot's status. A click on one outlines
// its field in the page; « Ajuster » posts the rewrite with one remark on it (applai.texts.correct),
// on the passage selected in the answer's text when there is one (only_passage), else on the whole
// text; « 3 variantes » asks for three versions (applai.texts.variants) and « Choisir » posts the one
// picked. Either wakes the code-fill loop (code_fill.js), which puts the new text in the page. applAI
// hands the new text to the loop's next read, so a field the candidate typed in by hand keeps their
// text: both texts are shown and nothing is posted before « Remplacer ». Each file has « Joindre ici »:
// the worker (code_fill.js's attachFile) fetches it and attaches it, under its name, to the page's file
// slot picked among those readForm lists (the only one by default), with no download. The CV's title line
// (copilot's status) has « Garder », which records it accepted, and « Modifier », which posts the text typed:
// applAI checks it and renders the CV again, then the panel attaches it as « Joindre ici » does; a refusal
// is shown and nothing is attached. It sends nothing (ADR 0003).
import { readForm } from "./forms.js";
import { call, file, h, statusPath } from "./popup.js";

const START = "applai-code-fill"; // code_fill.js's start of a loop
const ATTACH = "applai-attach"; // code_fill.js's attach of one file, answered when the page has it
const ATTACHED = {
  attached: "Joint.",
  refused: "Pas maintenant : applAI remplit cet onglet, ou ce n'est plus celui de la candidature.",
  file_not_served: "Pas joint : fichier indisponible.",
  not_held: "La page n'a pas pris le fichier : choisis l'emplacement de nouveau.",
};
const POLL_MS = 2000;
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

// Run in the page, alone: the file input readForm lists at index (its order, forms.js's constants and
// helpers as fill.js has them), outlined and scrolled to when mark is true, the one outlined before put
// back; whether the field at that index is a file input.
export function markSlot(root, index, mark) {
  root ??= document;
  const SKIPPED = ["hidden", "submit", "button", "reset", "image"], KEY = "applaiOutline";
  const LISTBOX = 'button[aria-haspopup="listbox"]', COMBOBOX = '[role="combobox"]';
  const CAPTCHA = 'iframe[src*="captcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha';
  const RESPONSES = ["g-recaptcha-response", "h-captcha-response", "cf-turnstile-response"];
  const shown = (el) => !el.hidden && !el.closest('[hidden], [aria-hidden="true"]') && el.checkVisibility?.() !== false;
  const widgetOf = (node) => {
    if (!node.matches(`${LISTBOX}, ${COMBOBOX}`) || node.parentElement?.closest(`${LISTBOX}, ${COMBOBOX}`)) return false;
    const input = node.matches(LISTBOX) ? null : node.matches("input") ? node : node.querySelector("input");
    return (input || node.matches(LISTBOX)) && shown(node) && !node.disabled && !input?.disabled;
  };
  const yearOf = (c) => c.getAttribute("data-automation-id") === "dateSectionMonth-input"
    ? c.closest('[data-automation-id="dateInputWrapper"]')?.querySelector('input[data-automation-id="dateSectionYear-input"]') ?? null : null;
  const found = [...root.querySelectorAll(`input, select, textarea, ${LISTBOX}, ${COMBOBOX}`)]
    .filter((c) => !(RESPONSES.includes(c.name) || RESPONSES.includes(c.id) || c.closest(CAPTCHA)));
  const widgets = new Set(found.filter(widgetOf));
  const usable = found.filter((c) => widgets.has(c) || (c.matches("input, select, textarea") && !c.closest(COMBOBOX) && !c.disabled &&
    !SKIPPED.includes(c.type) && (shown(c) || [...(c.labels ?? [])].some(shown))));
  const years = new Set(usable.map(yearOf)), visible = usable.filter((c) => !years.has(c));
  const formOf = (c) => c.form ?? c.closest("form");
  const forms = new Set(visible.map(formOf).filter(Boolean));
  const withFile = [...forms].filter((f) => visible.some((c) => formOf(c) === f && c.tagName === "INPUT" && c.type === "file"));
  const controls = forms.size > 1 && withFile.length === 1 ? visible.filter((c) => formOf(c) === withFile[0]) : visible;
  const keyOf = (c) => `${widgets.has(c) ? "select" : c.tagName === "INPUT" ? (yearOf(c) ? "month" : c.type) : c.tagName} ${c.name}`;
  const sharing = new Map(), seen = new Set();
  for (const c of controls) sharing.set(keyOf(c), (sharing.get(keyOf(c)) ?? 0) + 1);
  const entries = controls.filter((c) => { // a group of radios or checkboxes sharing a name is one field
    if (!(["radio", "checkbox"].includes(c.type) && !widgets.has(c) && c.name && sharing.get(keyOf(c)) > 1)) return true;
    return !seen.has(keyOf(c)) && Boolean(seen.add(keyOf(c)));
  });
  const slot = entries[index]?.matches('input[type="file"]') ? entries[index] : null;
  if (mark) {
    for (const old of root.querySelectorAll("[data-applai-outline]")) {
      old.style.outline = old.dataset[KEY];
      delete old.dataset[KEY];
    }
    if (slot) {
      slot.dataset[KEY] = slot.style.outline;
      slot.style.outline = "3px solid #1a73e8";
      slot.scrollIntoView?.({ behavior: "smooth", block: "center" });
    }
  }
  return Boolean(slot);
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
    const path = statusPath(url, kept?.card);
    const status = await call(path);
    const copilot = status.ok && status.data.language !== null && !ENDED.includes(status.data.state);
    if (status.status === 404 || (status.ok && !copilot)) return say(NO_COPILOT);
    if (!status.ok) return say(`applAI a répondu ${status.status} : réessaie dans un instant.`);
    const draft = await call(`/api/applications/${status.data.application_id}/draft`);
    if (!draft.ok) return say(`applAI a répondu ${draft.status} : réessaie dans un instant.`);
    const update = answers(show, tab.id, status.data, draft.data);
    follow(() => mine === latest, path, status.data, update);
  } catch {
    say("applAI ne répond pas : relance-le, puis rouvre ce panneau.");
  }
}

// Whether nothing more will arrive: the files and answers are all there (the fill is planned), a step
// failed, or the application is sent or dropped.
const settled = (status) => ENDED.includes(status.state) || status.failed != null || status.filled != null;

// Reads the status again every POLL_MS while the files or the answers are not all there, as long as
// the panel is the last one opened; a read applAI does not answer is read again.
async function follow(current, path, status, update) {
  while (!settled(status)) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    if (!current()) return;
    try {
      const read = await call(path);
      if (read.status === 404) return;
      if (read.ok && await update(read.data)) status = read.data;
    } catch { /* applAI is down for now: the panel stays as it was */ }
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
  let edits = 0; // the answers changed by the candidate: a draft read before the last is out of date
  let slots = [], slot = null, notes = {}, joining = false; // the page's file slots, the one picked, what each file says
  let typed = false, titleNote = "", titling = false; // the title's box typed in, what applAI answered, a post running
  const title = h("input", { type: "text", class: "title", oninput: () => { typed = true; } }); // the CV's title line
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
  const draw = () => {
    if (!typed && status.cv_title_line != null) title.value = status.cv_title_line; // the status's, till typed in
    return drawn();
  };
  const drawn = () => show(
    h("h2", {}, "Réponses"),
    draft.answers.length
      ? h("ul", { class: "answers" }, draft.answers.map((answer) => h("li", {},
        button(answer.label, () => pick(answer), answer.id === picked ? "answer picked" : "answer"), answer.id === picked && asking(answer))))
      : h("p", { class: "note" }, "Aucune réponse rédigée pour l'instant."),
    status.cv_title_line != null && [h("h2", {}, "Titre du CV"), title, titling ? h("p", { class: "note" }, "Envoi à applAI…")
      : h("div", { class: "actions" }, button("Garder", keepTitle), button("Modifier", editTitle, "start")),
    titleNote && h("p", { class: "note" }, titleNote)],
    h("h2", {}, "Fichiers transmis"),
    status.files.length ? h("ul", { class: "files" }, status.files.map((f) => file(f,
      button("Joindre ici", () => attach(f)), notes[f.slot] && h("p", { class: "note" }, notes[f.slot])))) : !status.cv_error && h("p", { class: "note" }, "Les fichiers ne sont pas encore prêts."),
    status.cv_error && h("p", { class: "note" }, `CV : ${status.cv_error}`),
    slots.length > 0 && h("div", { class: "slots" }, h("p", { class: "note" }, "Emplacement dans la page"),
      slots.map((s) => button(s.label, () => useSlot(s), s === slot ? "answer picked" : "answer"))),
  );
  // The page's file slots, by readForm's index; the only one is picked, a picked one the page lost is not.
  const readSlots = async () => {
    const [read] = await chrome.scripting.executeScript({ target: { tabId }, func: readForm, args: [null, false, false] }).catch(() => []);
    slots = (Array.isArray(read?.result) ? read.result : []).map(({ label, type }, index) => ({ label, type, index })).filter((s) => s.type === "file");
    slot = slots.find((s) => s.index === slot?.index && s.label === slot.label) ?? (slots.length === 1 ? slots[0] : null);
    if (slot) await chrome.scripting.executeScript({ target: { tabId }, func: markSlot, args: [null, slot.index, true] }).catch(() => {});
  };
  const useSlot = (s) => {
    [slot, notes] = [s, {}];
    draw();
    chrome.scripting.executeScript({ target: { tabId }, func: markSlot, args: [null, s.index, true] }).catch(() => {});
  };
  // « Joindre ici »: the worker puts the file, under its name, in the slot picked; it posts nothing to applAI.
  const attach = async (f) => {
    if (joining) return; // a second click while the page is read or the file fetched attaches once
    [joining, notes] = [true, {}];
    await readSlots();
    if (!slot) notes[f.slot] = slots.length ? "Choisis un emplacement" : "Aucun emplacement de fichier dans la page";
    else {
      const sent = { type: ATTACH, applicationId: id, tabId, slot: f.slot, index: slot.index, label: slot.label };
      const reply = await chrome.runtime.sendMessage(sent).catch(() => null);
      notes[f.slot] = ATTACHED[reply] ?? "applAI ne répond pas : rien n'a été joint.";
    }
    joining = false;
    draw();
  };
  // « Garder » and « Modifier »: one post at a time; an edit applAI kept rendered the CV again, attached in its slot.
  const titleCall = async (path, body, said) => {
    if (titling) return; // a second click while applAI answers posts nothing
    [titling, titleNote] = [true, ""];
    draw();
    let answered = null;
    try {
      answered = await call(path, body, "POST");
      const refused = typeof answered.data?.detail === "string" ? answered.data.detail : `applAI a refusé (${answered.status}).`;
      titleNote = answered.ok ? said : refused;
    } catch {
      titleNote = "applAI ne répond pas : le titre n'a pas changé.";
    }
    titling = false;
    draw();
    const cv = status.files.find((f) => f.slot === "cv");
    if (answered?.ok && body && cv) await attach(cv);
  };
  const keepTitle = () => titleCall(`/api/applications/${id}/cv/headline/keep`, undefined, "Titre gardé.");
  const editTitle = () => titleCall(`/api/applications/${id}/cv/headline`, { text: title.value.trim() }, "Titre modifié : le CV est refait.");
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
        edits++;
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
  readSlots().then(draw, () => {}); // the slots, once the page is read
  // The status read again, and the draft with it, unless the candidate changed an answer since it began.
  return async (read) => {
    const before = edits, fresh = await call(`/api/applications/${id}/draft`);
    if (!fresh.ok) return false;
    status = read;
    if (before === edits && !running) draft = fresh.data;
    draw();
    return true;
  };
}

if (location.pathname.endsWith("/panel.html")) {
  const view = document.getElementById("view");
  openPanel(view);
  chrome.tabs.onActivated.addListener(() => openPanel(view)); // the panel follows its window's tab
}
