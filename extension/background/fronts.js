// The applications whose tab the candidate asked for with « Postuler » on a notification (notifications.js):
// it opens the offer's page in front at once, and code_fill.js takes that tab to the form while it still
// shows the offer; it opens every other tab behind, then this brings theirs to the front, with its window.
// Each is kept in chrome.storage.session, so a worker Chrome stopped loses none, until its tab shows. With
// no form after LATE_MS, checked at the minute's alarm, a notification says why, once; one that ended, or
// whose offer the site closed, is said at once and forgotten. It only shows tabs: it sends nothing (ADR 0003).
import { applaiFetch } from "./connection.js";
import { lockedTabs, lockEntry } from "./send_lock.js";

export const FRONT = "front:"; // the key's start, then the application's id: { at, windowId, tabId (the offer's page), told }
const LATE_MS = 120_000;
const ENDED = { sent: "Candidature déjà envoyée", refused: "Candidature déjà refusée par l'entreprise", dropped: "Candidature déjà abandonnée" };
export const TAB = "tab:"; // the start of its notification's id, then the application's
export const opened = new Map(); // application id: the tab code_fill.js opened, not locked yet

// Whether Chrome took the notification; the same id replaces the one shown.
export const notify = (id, options, browser) => browser.notifications
  .create(id, { type: "basic", iconUrl: browser.runtime.getURL("icon-128.png"), ...options }).then(() => true, () => false);

// A tab in the window given, else, when it is closed since or none was known, in the last one used.
// With no window at all, one is opened for a tab the candidate clicked for.
export async function openIn(windowId, options, browser, clicked = true) {
  const create = () => browser.tabs.create(options);
  try {
    return await (windowId === undefined ? create() : browser.tabs.create({ ...options, windowId }).catch(create));
  } catch (refused) {
    if (!clicked) throw refused;
    return (await browser.windows.create({ url: options.url })).tabs[0];
  }
}

// What opens, keeps or shows an application's tab runs one after the other: never two tabs for it.
const turns = new Map(); // application id: the last one's end
export function inTurn(applicationId, work) {
  const turn = (turns.get(applicationId) ?? Promise.resolve()).then(work);
  turns.set(applicationId, turn.catch(() => {}));
  return turn;
}

async function bring(tabId, browser) {
  const { windowId } = await browser.tabs.get(tabId);
  await browser.tabs.update(tabId, { active: true });
  await browser.windows.update(windowId, { focused: true });
}

// The tab « Postuler » opened on the offer's page, while it still shows it: applAI knows the offer by the
// tab's URL. Null once it was closed or shows another page; throws, with the tab, when applAI does not say.
export async function offerTab(applicationId, fetch, browser) {
  const { tabId } = (await frontsAsked(browser)).get(applicationId) ?? {};
  const tab = tabId === undefined ? null : await browser.tabs.get(tabId).catch(() => null);
  const page = tab?.pendingUrl || tab?.url;
  if (!page) return null;
  const answer = await applaiFetch(fetch, browser, `/api/browser/copilot?${new URLSearchParams({ url: page })}`).catch(() => null);
  if (!answer?.ok && answer?.status !== 404) throw Object.assign(new Error("not_answered"), { tab });
  const { application_id: shown, offer } = await answer.json();
  return shown === applicationId ? { ...tab, page, title: offer?.title, company: offer?.company } : null;
}

// « Postuler » accepted: true once the application's copilot tab is in front; else its offer's page is, in
// the tab an earlier click opened or in a new one, kept for its form.
export async function askFront(applicationId, offerUrl, windowId, fetch, browser, known) {
  if (await showTab(applicationId, browser, known)) return true;
  let tab = await offerTab(applicationId, fetch, browser).catch((unsaid) => unsaid.tab); // unsure: no second one opens
  if (/^https?:/.test(offerUrl ?? "")) tab ??= await openIn(windowId, { url: offerUrl }, browser).catch(() => null);
  const front = { at: Date.now(), windowId, ...(tab ? { tabId: tab.id } : {}) };
  await browser.storage.session.set({ [FRONT + applicationId]: front }).catch(() => {}); // not kept: the form's tab opens behind
  if (tab) await bring(tab.id, browser).catch(() => {}); // closed since
  return false;
}

export async function frontsAsked(browser) {
  try {
    const kept = Object.entries(await browser.storage.session.get(null)).filter(([key]) => key.startsWith(FRONT));
    return new Map(kept.map(([key, front]) => [Number(key.slice(FRONT.length)), front]));
  } catch {
    return new Map(); // storage unreadable: the tabs open behind, as « Intéressé »'s
  }
}

// Bring the application's tab to the front with its window: the last copilot one locked for it (never
// the form_reader's), else the one just opened, else one whose lock ended. False when it has none.
export async function showTab(applicationId, browser, known) {
  const tabs = await lockedTabs(browser, known).catch(() => ({}));
  const kept = (flag) => Object.keys(tabs).filter((id) => {
    const entry = lockEntry(tabs[id]);
    return entry?.[flag] && entry.applicationId === applicationId;
  }).reverse().map(Number);
  for (const id of [...kept("copilot"), opened.get(applicationId), ...kept("wasCopilot")]) {
    try {
      await bring(id, browser);
      await browser.storage.session.remove(FRONT + applicationId);
      await browser.notifications.clear(TAB + applicationId); // no longer true
      return true;
    } catch { /* closed since */ }
  }
  return false;
}

// Show each tab asked for that is there, or say why it is not; listed: the applications applAI asks a tab for.
export async function showFronts(listed, fetch, browser, known) {
  const each = async (applicationId) => {
    const front = (await frontsAsked(browser)).get(applicationId); // read in its turn: a click may have changed it
    if (!front || await showTab(applicationId, browser, known) || front.told) return;
    const { over, ...why } = await whyNoTab(applicationId, listed, fetch, browser);
    if (!over && Date.now() - front.at < LATE_MS) return;
    await notify(TAB + applicationId, why, browser);
    if (over) await browser.storage.session.remove(FRONT + applicationId);
    else await browser.storage.session.set({ [FRONT + applicationId]: { ...front, told: true } });
  };
  for (const id of (await frontsAsked(browser)).keys()) await inTurn(id, () => each(id));
}

async function whyNoTab(applicationId, listed, fetch, browser) {
  const accepted = "L'offre est acceptée, mais son formulaire ne s'est pas ouvert"; // its page may be
  let read;
  try {
    const answer = await applaiFetch(fetch, browser, `/api/applications/${applicationId}/review`);
    if (!answer.ok) return { title: `applAI a répondu ${answer.status}`, message: `${accepted}.` };
    read = await answer.json();
  } catch {
    return { title: "applAI ne répond pas", message: `${accepted} : relance applAI.` };
  }
  const offer = `${read.title}, ${read.company}`, follow = `${offer} : ouvre applAI pour suivre la candidature.`;
  const over = { over: true, message: `${offer} : aucun formulaire ne s'ouvre.` };
  if (read.state in ENDED) return { ...over, title: ENDED[read.state] };
  if (listed.has(applicationId)) return { title: "Formulaire pas encore ouvert", message: `${offer} : son formulaire ne s'ouvre pas, l'extension réessaie chaque minute.` };
  const looking = read.state === "created" && !read.form_url && !read.copilot_tab_closed;
  if (looking && read.offer_closed) return { ...over, title: "Offre fermée par le site" };
  return { title: looking ? "Formulaire pas encore trouvé" : "Formulaire non ouvert", message: follow };
}
