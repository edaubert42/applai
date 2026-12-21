// The side panel beside a copilot tab's page, opened from the extension's window (popup.js). It
// opens on an overview of the application: what the page shows filled and what is left to the
// candidate, its drafted answers and its letter by their question and the files the form gets,
// read from the route the Correct screen reads and from copilot's status.
// Each section lives in its own module of panel/: overview.js (the counts, « Pour toi », the rows),
// answers.js (one answer alone: « Ajuster », « 3 variantes », « Remplacer »), cv.js (the CV's
// screen: title line, intro, what changed), files.js (« Joindre ici »), preview.js (« Aperçu »: a
// file's PDF in place of the screen), infos.js (« Mes infos »: the profile's values to copy),
// question.js (« Nouvelle réponse », which the menu's click on a box opens it on: background/menu.js);
// page.js holds what runs in the page. This module
// opens the panel, reads the status again while something is missing, and draws the sections one under the other. It sends nothing (ADR 0003).
import { QUESTION } from "./background/menu.js";
import { call, h, statusPath } from "./popup.js";
import { answersSection } from "./panel/answers.js";
import { cvSection } from "./panel/cv.js";
import { filesSection } from "./panel/files.js";
import { infosSection } from "./panel/infos.js";
import { overviewSection } from "./panel/overview.js";
import { previewSection } from "./panel/preview.js";
import { questionSection } from "./panel/question.js";

const POLL_MS = 2000;
const ENDED = ["sent", "dropped"];
const NO_COPILOT = "Cet onglet n'est pas un onglet copilot : applAI n'y remplit aucune candidature.";

// The active tab's copilot application, its answers and files; else why there are none. The menu's
// click on a box of that tab (given, else kept in chrome.storage.session) opens it on « Nouvelle
// réponse », once: it is taken from the storage.
let latest = 0; // the last opening: a reply to an earlier one draws nothing
export async function openPanel(view, given = null) {
  const mine = ++latest;
  const show = (...nodes) => {
    if (mine !== latest) return;
    const next = nodes.flat().filter(Boolean);
    // A node already in its place stays there: taken out and back, a box loses its focus and a PDF loads again.
    next.forEach((node, n) => {
      const there = view.childNodes[n];
      if (!there) view.append(node);
      else if (there !== node) there.replaceWith(node);
    });
    while (view.childNodes.length > next.length) view.lastChild.remove();
  };
  const say = (text) => show(h("p", { class: "note" }, text));
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const stored = (await chrome.storage.session.get(QUESTION))[QUESTION];
    const ask = given ?? (stored?.tabId === tab?.id ? stored : null);
    if (ask) await chrome.storage.session.remove(QUESTION);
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
    const update = sections(show, tab.id, status.data, draft.data, ask);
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

// The overview and the files, one under the other, or the answer picked or the CV's screen alone, or
// « Nouvelle réponse » on the menu's ask; what draws them again when the status is read.
function sections(show, tabId, first, draft, ask) {
  let status = first;
  const redraw = () => {
    const alone = question.nodes().length ? question.nodes() : [...list.nodes(), ...cv.nodes(), ...infos.nodes()];
    if (preview.showing()) { // a file's PDF, in place of the screen
      if (!preview.drawn()) show(preview.nodes());
    } else if (alone.length) show(alone);
    else show(overview.nodes(), cv.row(), files.nodes(), overview.entry());
  };
  const shared = { applicationId: status.application_id, redraw, current: () => status };
  const preview = previewSection({ ...shared, attach: (f) => files.attach(f), note: (slot) => files.note(slot) });
  const list = answersSection({ ...shared, tabId, call, preview, first: draft, back: () => overview.read() });
  const overview = overviewSection({ ...shared, tabId, draft: list.draft, pick: list.pick, infos: () => infos.open() });
  const infos = infosSection({ ...shared, call });
  const files = filesSection({ ...shared, tabId, page: overview.page, reread: overview.read, preview, openCv: () => cv.open() });
  const cv = cvSection({ ...shared, call, draft: list.draft, preview, files, back: () => overview.read() });
  const back = (fresh) => { if (fresh) list.refresh(fresh); return overview.read(); };
  const question = questionSection({ ...shared, tabId, call, back });
  if (ask) question.open(ask);
  redraw();
  files.readSlots().then(redraw, () => {}); // what the page shows, its file slots too
  // The status read again, and the draft with it, unless the candidate changed an answer since it began.
  return async (read) => {
    if (!await list.refresh()) return false;
    status = read;
    redraw();
    return true;
  };
}

// The menu's click on a box while the panel is open: it opens again on it, when it is its window's tab.
export const onAsk = (view) => async (changes, area) => {
  const ask = area === "session" ? changes[QUESTION]?.newValue : null;
  if (!ask) return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab?.id === ask.tabId) openPanel(view, ask);
};

if (location.pathname.endsWith("/panel.html")) {
  const view = document.getElementById("view");
  openPanel(view);
  chrome.tabs.onActivated.addListener(() => openPanel(view)); // the panel follows its window's tab
  chrome.storage.onChanged.addListener(onAsk(view));
}
