// The applications whose tab the candidate asked for with « Postuler » on a notification (notifications.js):
// it opens the offer's page in front at once, and code_fill.js takes that tab to the form while it still
// shows the offer; it opens every other tab behind, then this brings theirs to the front, with its window.
// Each is kept in chrome.storage.session, so a worker Chrome stopped loses none, until its tab shows. With
// no form after LATE_MS, checked at the minute's alarm, a notification says why, once; one that ended, or
// whose offer the site closed, is said at once and forgotten. An application the candidate resumed in applAI, which
// lists it in front, is kept the same way (resumed), from the first round that lists it until its tab shows, or
// until it is no longer listed and that was said. It only shows tabs: it sends nothing (ADR 0003).
import { lookup, readLanguage, t } from "../texts.js";
import { applaiFetch } from "./connection.js";
import { lockedTabs, lockEntry } from "./send_lock.js";

export const FRONT = "front:"; // the key's start, then the application's id: { at, windowId, tabId (the offer's page), told, resumed }
const LATE_MS = 120_000;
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

const forget = (applicationId, browser) => browser.storage.session.remove(FRONT + applicationId);

// The ask kept for the application, if any; one applAI lists as resumed is kept from now on. first: its first
// round, whose new tab opens in front; a later round's opens behind, as the candidate may be elsewhere since.
export async function frontOf(applicationId, resumed, browser) {
  const front = (await frontsAsked(browser)).get(applicationId);
  if (resumed === Boolean(front?.resumed)) return front;
  if (!resumed) return void await forget(applicationId, browser); // too long ago: listed as « Intéressé »'s only
  const asked = { at: Date.now(), tabId: front?.tabId, resumed };
  await browser.storage.session.set({ [FRONT + applicationId]: asked }).catch(() => {});
  return { ...asked, first: true };
}

// The tab applAI names as the application's, still open, when the extension knows it as such too: after a
// Chrome restart the same number may be another page's.
export async function itsTab(applicationId, tabId, browser, known) {
  if (!Number.isInteger(tabId)) return null;
  await known.starting;
  const ours = opened.get(applicationId) === tabId || lockEntry((await lockedTabs(browser, known))[tabId])?.applicationId === applicationId;
  return ours ? browser.tabs.get(tabId).catch(() => null) : null;
}

// Bring the application's tab to the front with its window: the one given, else the last copilot one locked for
// it (never the form_reader's), else the one just opened, else one whose lock ended. False when it has none.
export async function showTab(applicationId, browser, known, tabId) {
  const tabs = await lockedTabs(browser, known).catch(() => ({}));
  const kept = (flag) => Object.keys(tabs).filter((id) => {
    const entry = lockEntry(tabs[id]);
    return entry?.[flag] && entry.applicationId === applicationId;
  }).reverse().map(Number);
  for (const id of tabId === undefined ? [...kept("copilot"), opened.get(applicationId), ...kept("wasCopilot")] : [tabId]) {
    try {
      await bring(id, browser);
      await forget(applicationId, browser);
      await browser.notifications.clear(TAB + applicationId); // no longer true
      return true;
    } catch { /* closed since */ }
  }
  return false;
}

// Show each tab asked for that is there, or say why it is not; listed: the applications applAI asks a tab for,
// with whether in front, or null when it did not say. A resumed one still listed waits for its post: nothing shows.
export async function showFronts(listed, fetch, browser, known) {
  const each = async (applicationId) => {
    const front = (await frontsAsked(browser)).get(applicationId); // read in its turn: a click may have changed it
    if (!front) return;
    const { resumed = false, told } = front;
    const waits = resumed ? listed?.get(applicationId) ?? !listed : Boolean(listed?.has(applicationId));
    if (!(resumed && waits) && await showTab(applicationId, browser, known)) return;
    const ends = resumed && !waits; // its ask ended: a later one is said anew
    if (told) return void (ends && await forget(applicationId, browser));
    const { over, ...why } = await whyNoTab(applicationId, waits, resumed, fetch, browser);
    if (!over && Date.now() - front.at < LATE_MS) return;
    await notify(TAB + applicationId, why, browser);
    if (over || ends) await forget(applicationId, browser);
    else await browser.storage.session.set({ [FRONT + applicationId]: { ...front, told: true } });
  };
  for (const id of (await frontsAsked(browser)).keys()) await inTurn(id, () => each(id));
}

async function whyNoTab(applicationId, waits, resumed, fetch, browser) {
  await readLanguage(browser);
  let read;
  try {
    const answer = await applaiFetch(fetch, browser, `/api/applications/${applicationId}/review`);
    if (!answer.ok) return { title: t("notification.answered", { status: answer.status }), message: t(resumed ? "front.resumed" : "front.accepted") };
    read = await answer.json();
  } catch {
    return { title: t("notification.stopped"), message: t(resumed ? "front.resumed.restart" : "front.accepted.restart") };
  }
  const offer = `${read.title}, ${read.company}`, ended = lookup(`front.ended.${read.state}`);
  const over = { over: true, message: t("front.nothing_opens", { offer }) };
  if (ended) return { ...over, title: ended };
  if (waits) {
    return resumed ? { title: t("front.not_resumed"), message: t("front.not_resumed.message", { offer }) }
      : { title: t("front.not_open"), message: t("front.not_open.message", { offer }) };
  }
  const looking = read.state === "created" && !read.form_url && !read.copilot_tab_closed;
  if ((looking || resumed) && read.offer_closed) return { ...over, title: t("front.offer_closed") };
  return { title: t(resumed ? "front.not_resumed" : looking ? "front.not_found" : "front.no_tab"), message: t("front.follow", { offer }) };
}
