// The side panel beside a copilot tab's page, opened from the extension's window (popup.js). It
// opens on an overview of the application: what the page shows filled and what is left to the
// candidate, its drafted answers and its letter by their question and the files the form gets,
// read from the route the Correct screen reads and from copilot's status.
// Each section lives in its own module of panel/: overview.js (the counts, « Pour toi », the rows),
// answers.js (one answer alone: « Ajuster », « 3 variantes », « Remplacer »), cv.js (the CV's
// screen: title line, intro, what changed), files.js (« Joindre ici »), preview.js (a
// file's PDF in its screen), infos.js (« Mes infos »: the profile's values to copy),
// question.js (« Nouvelle réponse », which the menu's click on a box opens it on: background/menu.js),
// lock.js (an agent's tab: why its send is locked, Take over), offer.js (an accepted
// offer's page, before copilot takes its application);
// page.js holds what runs in the page. This module opens the panel, follows the tab's lock, reads the
// status again while something is missing and the page while a file is not seen in it, and draws the
// sections one under the other. It sends nothing (ADR 0003).
import { FRONT } from "./background/fronts.js";
import { QUESTION } from "./background/menu.js";
import { LOCKS_KEY, lockEntry } from "./background/send_lock.js";
import { COPILOT_SEND_PREFIX } from "./background/sends.js";
import { APPLAI, call, contactNote, h, statusPath } from "./popup.js";
import { answersSection } from "./panel/answers.js";
import { cvSection } from "./panel/cv.js";
import { filesSection } from "./panel/files.js";
import { infosSection } from "./panel/infos.js";
import { ENDED, entryOf, lockSection, NONE, sendSection, sentence } from "./panel/lock.js";
import { offerNodes } from "./panel/offer.js";
import { overviewSection } from "./panel/overview.js";
import { previewSection } from "./panel/preview.js";
import { questionSection } from "./panel/question.js";
import { readLanguage, t } from "./texts.js";

const POLL_MS = 2000;
const pause = () => new Promise((resolve) => setTimeout(resolve, POLL_MS));
// The page's own words, set as a view is drawn, so the panel never shows two languages.
const dress = () => {
  document.documentElement.lang = t("lang");
  document.querySelector("header .state")?.replaceChildren(h("i", { class: "dot" }), t("panel.copilot"));
};

// The active tab's copilot application, its answers and files; else, in a tab locked by an agent's,
// whether its send is and why (lock.js); else that there is none. The menu's click on a box of that
// tab (given, else kept in chrome.storage.session) opens it on « Nouvelle réponse », once: it is
// taken from the storage.
let latest = 0; // the last opening: a reply to an earlier one draws nothing
let relocked = null; // what the last opening does when its tab's lock changes; none: it opens again
let awaited = null; // the last opening's tab, and the menu's ask on it, while it finds no application
export async function openPanel(view, given = null) {
  const mine = ++latest, current = () => mine === latest, reopen = () => openPanel(view);
  relocked = awaited = null;
  const wait = (value) => { if (current()) awaited = value; }; // an earlier opening leaves the last one's
  const show = (...nodes) => {
    if (mine !== latest) return;
    dress();
    const next = nodes.flat().filter(Boolean);
    // A node drawn again stays in the page: taken out and back, a box loses its focus and a PDF loads again.
    for (const node of [...view.childNodes]) if (!next.includes(node)) node.remove();
    let at = view.firstChild;
    for (const node of next) {
      if (node === at) at = at.nextSibling;
      else view.insertBefore(node, at);
    }
  };
  const say = (text) => show(h("p", { class: "note" }, text));
  try {
    await readLanguage(); // here only: an open panel keeps its language
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab?.url?.startsWith(`${APPLAI}/`)) return say(t("panel.own_page"));
    const stored = (await chrome.storage.session.get(QUESTION))[QUESTION];
    const ask = given ?? (stored?.tabId === tab?.id ? stored : null);
    if (ask) await chrome.storage.session.remove(QUESTION);
    wait({ tabId: tab?.id, ask }); // before the reads: the window may record a start while they run
    const key = `copilot-tab:${tab?.id}`;
    // The page the filler took the tab to is no longer the offer: the window's click kept which one it was.
    const kept = (await chrome.storage.session.get(key))[key];
    const url = kept?.url ?? (tab?.pendingUrl || tab?.url || ""), entry = await entryOf(tab?.id);
    const refused = (code) => say(t("panel.answered", { status: code }));
    let path = statusPath(url, kept?.card), status = null;
    if (/^https?:\/\//.test(url) && (!entry || entry.copilot)) {
      const found = await call(path);
      if (!found.ok && found.status !== 404) return refused(found.status);
      if (found.ok && found.data.offer && !entry) return void followOffer(current, path, found.data, show, reopen);
      if (found.ok && (found.data.language !== null || found.data.state in ENDED)) status = found.data;
    }
    if (entry && (!status || status.state in ENDED)) { // an agent's tab, or one whose offer's URL was not kept
      wait(null); // the window starts nothing there, and lock.read() keeps the offer itself
      const lock = lockSection({ tabId: tab.id, show, current, reopen });
      const now = await lock.read();
      if (!current()) return;
      if (now?.refused) return refused(now.refused);
      if (!now) return say(sentence(NONE));
      if (now.line) {
        lock.draw(now);
        relocked = lock.refresh;
        return void followLock(current, lock);
      }
      [path, status] = [now.path, now.status];
    }
    if (!status || status.state in ENDED) return say(sentence(ENDED[status?.state] ?? NONE));
    wait(null);
    const draft = await call(`/api/applications/${status.application_id}/draft`);
    if (!draft.ok) return refused(draft.status);
    if (!current()) return;
    const panel = sections(show, tab.id, status, draft.data, ask, { entry, reopen, path });
    let following = false;
    const watch = async () => {
      if (following) return;
      following = true;
      await follow(current, path, panel, reopen);
      following = false;
    };
    relocked = async () => {
      const now = await entryOf(tab.id);
      if (!current()) return;
      if (!now?.copilot) return reopen(); // sent, or no longer copilot's
      panel.lock(now);
      watch();
    };
    watch();
    followFiles(current, panel);
  } catch {
    const report = await unrecorded().catch(() => null);
    say(t(!report ? "panel.stopped" : report.path === "/unconfirmed" ? "panel.send_unconfirmed_not_recorded" : "panel.send_not_recorded"));
  }
}

// The send of the candidate's in the window's tab that applAI has not taken yet: the worker posts it
// again each minute (background/sends.js). With `changes`, whether they concern it.
async function unrecorded(changes = null) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const key = `${COPILOT_SEND_PREFIX}${(await entryOf(tab?.id))?.applicationId}`;
  return changes ? key in changes : (await chrome.storage.local.get(key))[key];
}

// Shows an accepted offer and reads it again every POLL_MS, until copilot takes its application, or it
// ends: the panel then opens again. applAI down for now: it stays as it was.
async function followOffer(current, path, first, show, reopen) {
  for (let drawn = "", status = first; ;) {
    if (JSON.stringify(status) !== drawn) show(...offerNodes(status));
    drawn = JSON.stringify(status);
    await pause();
    if (!current()) return;
    const read = await call(path).catch(() => null);
    if (!current()) return;
    if (read?.status === 404 || (read?.ok && !read.data.offer)) return reopen();
    if (read?.ok) status = read.data;
  }
}

// Reads the application of an agent's tab again every POLL_MS, until nothing more will change.
async function followLock(current, lock) {
  while (!lock.over()) {
    await pause();
    if (!current()) return;
    await lock.refresh();
  }
}

// Whether nothing more will arrive: the files and answers are all there (the fill is planned), a step
// failed, the candidate took over, or the application is sent or dropped.
const settled = (status) => status.state in ENDED || status.failed != null || status.filled != null || status.taken_over === true;

// Reads the status again every POLL_MS while the files or the answers are not all there, a page an
// agent fills may still change (panel.waits), or applAI looks for a company contact, as long as the
// panel is the last one opened; a read applAI does not answer is read again.
async function follow(current, path, panel, reopen) {
  while (!settled(panel.status()) || panel.waits() || panel.status().contact?.checking) {
    await pause();
    if (!current()) return;
    try {
      const read = await call(path), there = settled(panel.status());
      if (read.status === 404) return;
      if (!read.ok) continue;
      if (read.data.state in ENDED) return reopen(); // sent, from any state: the tab says so
      // All there and unchanged: not drawn again, so the box the candidate types in keeps its focus.
      if (!there || JSON.stringify(read.data) !== JSON.stringify(panel.status())) await panel.update(read.data);
    } catch { /* applAI is down for now: the panel stays as it was */ }
  }
}

// Looks at the page again every POLL_MS while a file is not seen in it, as long as the panel is the
// last one opened.
async function followFiles(current, panel) {
  for (;;) {
    await pause();
    if (!current()) return;
    try {
      await panel.look();
    } catch { /* the page is gone: the panel stays as it was */ }
  }
}

// The overview and the files, one under the other, or the answer picked or the CV's screen alone, or
// « Nouvelle réponse » on the menu's ask; update() draws them again when the status is read, lock()
// when the tab's lock changed.
function sections(show, tabId, first, draft, ask, { entry, reopen, path }) {
  let status = first;
  // An agent's page: who puts a changed text or file there, and after which fill, is read once applAI
  // stored the change, not up to POLL_MS before.
  const change = async (...args) => {
    const answered = await call(...args);
    if (!answered.ok || status.by_code !== false || !settled(status)) return answered;
    const read = await call(path).catch(() => null); // applAI down since: as read last
    if (read?.ok) status = read.data;
    return answered;
  };
  // The company contact, changed in place: a redraw would take the focus from the box the candidate types in.
  const contacts = h("div", { class: "contacts" });
  const tell = () => contacts.replaceChildren(...[contactNote(status)].filter(Boolean));
  const redraw = () => {
    const alone = question.nodes().length ? question.nodes() : [...list.nodes(), ...cv.nodes(), ...infos.nodes()];
    tell();
    if (alone.length) show(alone);
    else show(status.contact && contacts, send.nodes(), overview.nodes(), cv.row(), files.nodes(), overview.entry());
  };
  const shared = { applicationId: status.application_id, redraw, current: () => status };
  const send = sendSection({ ...shared, tabId, entry, reopen });
  const preview = previewSection(shared);
  const list = answersSection({ ...shared, tabId, call: change, preview, join: (slot) => files.join(slot), renewed: (slot) => files.renewed(slot), first: draft, back: () => overview.read() });
  const overview = overviewSection({ ...shared, tabId, draft: list.draft, pick: list.pick, infos: () => infos.open(), names: () => files.names() });
  const infos = infosSection({ ...shared, call });
  const files = filesSection({ ...shared, tabId, page: overview.page, inPage: overview.files, reread: overview.read, preview, viewOf: (slot) => (slot === "cv" ? cv.open : list.reader()) });
  const cv = cvSection({ ...shared, call: change, draft: list.draft, preview, files, back: () => overview.read() });
  const back = (fresh) => { if (fresh) list.refresh(fresh); return overview.read(); };
  const question = questionSection({ ...shared, tabId, call, back });
  if (ask) question.open(ask);
  redraw();
  files.readSlots().then(redraw, () => {}); // what the page shows, its file slots too
  // The status read again, and the draft with it, unless the candidate changed an answer since it began.
  const update = async (read) => {
    const now = JSON.stringify(read);
    if (status.contact && read.contact && now !== JSON.stringify(status) && now === JSON.stringify({ ...status, contact: read.contact })) {
      status = read; // the contact alone changed
      return tell();
    }
    if (!await list.refresh()) return;
    status = read;
    redraw();
  };
  // In an agent's page a send, a fill again, its end or its failure may come at any time.
  const look = async () => { if (files.unseen() && await overview.read(true)) redraw(); };
  return { update, look, status: () => status, waits: () => status.by_code === false && !(status.state in ENDED), lock: send.lock };
}

// The menu's click on a box while the panel is open: it opens again on it, when it is its window's tab.
export const onAsk = (view) => async (changes, area) => {
  const ask = area === "session" ? changes[QUESTION]?.newValue : null;
  if (!ask) return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab?.id === ask.tabId) openPanel(view, ask);
};

// The window opens the panel before its start is answered: it opens again once the window records
// the application of its tab, on the menu's ask if it had one; as once « Postuler » accepted an offer,
// maybe its tab's (background/fronts.js).
export const onKept = (view) => async (changes, area) => {
  const keys = area === "session" ? Object.keys(changes).filter((key) => changes[key].newValue && !changes[key].oldValue) : [];
  if (awaited && keys.some((key) => key === `copilot-tab:${awaited.tabId}` || key.startsWith(FRONT))) await openPanel(view, awaited.ask);
};

// The tab went to another page while the panel had no application to fill in it: it opens again.
export const onMoved = (view) => async (tabId, { url }) => {
  if (url && tabId === awaited?.tabId) await openPanel(view, awaited.ask);
};

// The worker wrote the tabs' locks: when the window's tab has another one than before, it is drawn again.
export const onLocks = (view) => async (changes, area) => {
  const locks = area === "local" ? changes[LOCKS_KEY] : null;
  if (!locks) return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const [before, now] = [locks.oldValue, locks.newValue].map((tabs) => JSON.stringify(lockEntry(tabs?.[tab?.id])));
  if (before !== now) await (relocked ?? (() => openPanel(view)))();
};

// A send waits for applAI, or applAI took it: the panel says so.
export const onSend = (view) => async (changes, area) => {
  if (area === "local" && await unrecorded(changes)) await openPanel(view);
};

if (location.pathname.endsWith("/panel.html")) {
  const view = document.getElementById("view");
  openPanel(view);
  chrome.tabs.onActivated.addListener(() => openPanel(view)); // the panel follows its window's tab
  chrome.tabs.onUpdated.addListener(onMoved(view));
  chrome.storage.onChanged.addListener(onAsk(view));
  chrome.storage.onChanged.addListener(onLocks(view));
  chrome.storage.onChanged.addListener(onKept(view));
  chrome.storage.onChanged.addListener(onSend(view));
}
