// The applications whose tab the candidate asked for with « Postuler » on a notification (notifications.js):
// code_fill.js opens every tab behind the others, then this brings theirs to the front, with its window.
// Each is kept in chrome.storage.session, so a worker Chrome stopped loses none, until its tab shows. With
// no tab after LATE_MS, checked at the minute's alarm, a notification says why, once; one that ended, or
// whose offer the site closed, is said at once and forgotten. It only shows tabs: it sends nothing (ADR 0003).
import { applaiFetch } from "./connection.js";
import { lockedTabs, lockEntry } from "./send_lock.js";

const FRONT = "front:"; // the key's start, then the application's id: { at, windowId, told }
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

export const askFront = (applicationId, windowId, browser) =>
  browser.storage.session.set({ [FRONT + applicationId]: { at: Date.now(), windowId } });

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
      const { windowId } = await browser.tabs.get(id);
      await browser.tabs.update(id, { active: true });
      await browser.windows.update(windowId, { focused: true });
      await browser.storage.session.remove(FRONT + applicationId);
      await browser.notifications.clear(TAB + applicationId); // no longer true
      return true;
    } catch { /* closed since */ }
  }
  return false;
}

// Show each tab asked for that is there, or say why it is not; listed: the applications applAI asks a tab for.
export async function showFronts(listed, fetch, browser, known) {
  for (const [applicationId, front] of await frontsAsked(browser)) {
    if (await showTab(applicationId, browser, known) || front.told) continue;
    const { over, ...why } = await whyNoTab(applicationId, listed, fetch, browser);
    if (!over && Date.now() - front.at < LATE_MS) continue;
    await notify(TAB + applicationId, why, browser);
    if (over) await browser.storage.session.remove(FRONT + applicationId);
    else await browser.storage.session.set({ [FRONT + applicationId]: { ...front, told: true } });
  }
}

async function whyNoTab(applicationId, listed, fetch, browser) {
  const accepted = "L'offre est acceptée, mais aucun onglet ne s'est ouvert";
  let read;
  try {
    const answer = await applaiFetch(fetch, browser, `/api/applications/${applicationId}/review`);
    if (!answer.ok) return { title: `applAI a répondu ${answer.status}`, message: `${accepted}.` };
    read = await answer.json();
  } catch {
    return { title: "applAI ne répond pas", message: `${accepted} : relance applAI.` };
  }
  const offer = `${read.title}, ${read.company}`, follow = `${offer} : ouvre applAI pour suivre la candidature.`;
  const over = { over: true, message: `${offer} : aucun onglet ne s'ouvre.` };
  if (read.state in ENDED) return { ...over, title: ENDED[read.state] };
  if (listed.has(applicationId)) return { title: "Formulaire pas encore ouvert", message: `${offer} : son onglet ne s'ouvre pas, l'extension réessaie chaque minute.` };
  const looking = read.state === "created" && !read.form_url && !read.copilot_tab_closed;
  if (looking && read.offer_closed) return { ...over, title: "Offre fermée par le site" };
  return { title: looking ? "Formulaire pas encore trouvé" : "Aucun onglet ouvert", message: follow };
}
