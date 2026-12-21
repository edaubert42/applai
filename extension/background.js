// The applAI extension's service worker: it reads offer pages with this Chrome's session, locks the
// tabs of the filling agents against sending (ADR 0011), and submits only what the candidate
// authorized (ADR 0003). The form_filler agent, and on copilot code_fill.js, fill the forms. Setup: docs/extension.md.
import { APPLAI, send } from "./background/connection.js";
import { readApplyPages, readPages } from "./background/reads.js";
import { readAtsSearch, readGlassdoor, readMatches } from "./background/scan_reads.js";
import { reportTabs, sleep } from "./background/tabs.js";
import {
  clearLocksOnStartup, lastLocks, LOCK, lockAnswer, lockedTabs, lockEntry, lockLost, readingEntry, syncLocks, tabLeft,
} from "./background/send_lock.js";
import { COPILOT_SEND, copilotSend, flushCopilotSends, sendForms, shownFields } from "./background/sends.js";

export const READ = "read-pages";
export const WAKE = "applai-wake"; // the type of the message applAI's page sends (wake.js)
const RELOAD = "applai-reload"; // the type of the message its Relancer button sends (wake.js)
const SEARCHES_WITHIN_MS = 900_000; // 15 searches with 5 to 10 s pauses; a longer one is stuck
const ROUND_WITHIN_MS = 300_000; // a round, then the next alarm starts another

// lock.js's messages from a copilot tab (send_lock.js locks the tabs, ADR 0011; sends.js watches its send).
const COPILOT_FIELDS = "applai-copilot-fields";
const COPILOT_SAVED = "applai-copilot-saved"; // lock.js: the page is left
export async function copilotFields(tabId, fields, fetch = globalThis.fetch, browser = globalThis.chrome, known = lastLocks) {
  const entry = Array.isArray(fields) ? await readingEntry(tabId, browser, known) : null;
  if (entry) await send(fetch, browser, `/api/browser/copilot/${entry.applicationId}/fields`, { fields });
}

// What the candidate typed in a copilot tab (ADR 0014), for « Réessayer ». A save applAI did not
// take stays in memory and chrome.storage.local (Chrome stops idle workers), posted again each minute.
const COPILOT_SAVED_PREFIX = "copilot-saved:";
const pendingCopilotSaves = new Map();
const pagesOf = (value) => (Array.isArray(value) ? (value.every(Array.isArray) ? value : [value]) : []);

async function postCopilotSaved(id, page, fetch, browser, pending) {
  const queue = [...pagesOf(pending.get(id))];
  if (page && JSON.stringify(queue.at(-1)) !== JSON.stringify(page)) queue.push(page);
  const key = `${COPILOT_SAVED_PREFIX}${id}`;
  while (queue.length) {
    const posted = await send(fetch, browser, `/api/browser/copilot/${id}/saved`, { fields: queue[0] });
    if (!posted || posted.status >= 500) break;
    queue.shift(); // taken, or refused (gone, sent, invalid): never posted again
  }
  if (queue.length) {
    pending.set(id, queue);
    await browser.storage.local.set({ [key]: queue }).catch(() => {}); // kept in memory meanwhile
  } else {
    pending.delete(id);
    await browser.storage.local.remove(key).catch(() => {});
  }
}

export async function copilotSaved(
  tabId, fields, fetch = globalThis.fetch, browser = globalThis.chrome, known = lastLocks, pending = pendingCopilotSaves,
) {
  const entry = Array.isArray(fields) && fields.length ? await readingEntry(tabId, browser, known) : null;
  if (entry) await postCopilotSaved(entry.applicationId, fields, fetch, browser, pending);
}

// Each minute: post again the saves not taken, then save the fields of each copilot tab ready.
export async function saveEdits(
  fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep, known = lastLocks, pending = pendingCopilotSaves,
) {
  let stored = {};
  try { stored = (await browser.storage.local.get(null)) ?? {}; } catch { /* retry memory entries */ }
  const ids = new Set(pending.keys());
  for (const [key, fields] of Object.entries(stored)) {
    const id = key.startsWith(COPILOT_SAVED_PREFIX) ? Number(key.slice(COPILOT_SAVED_PREFIX.length)) : NaN;
    if (!Number.isInteger(id) || !Array.isArray(fields)) continue;
    if (!pending.has(id)) pending.set(id, pagesOf(fields)); // Chrome stopped the worker meanwhile
    ids.add(id);
  }
  for (const id of ids) await postCopilotSaved(id, null, fetch, browser, pending);
  let tabs;
  try { tabs = Object.entries(await lockedTabs(browser, known)); } catch { return; }
  for (const [tabId, raw] of tabs) {
    const entry = lockEntry(raw);
    if (!entry?.reads) continue;
    try {
      const tab = await browser.tabs.get(Number(tabId));
      const fields = tab?.status === "complete" ? await shownFields(tab, browser, wait) : null;
      if (fields?.length) await postCopilotSaved(entry.applicationId, fields, fetch, browser, pending);
    } catch { /* the tab is gone: nothing to save */ }
  }
}

if (globalThis.chrome?.alarms) {
  // Chrome may clear alarms when it restarts: set the minute's one again when it is missing.
  chrome.alarms.get(READ).then((alarm) => alarm ?? chrome.alarms.create(READ, { periodInMinutes: 1 }));
  // A minute may not be enough to read every form: never two rounds at once, unless one has run
  // for 5 min, which is then stuck.
  let reading = null;
  const round = async (steps) => {
    if (reading && Date.now() - reading.at < ROUND_WITHIN_MS) return;
    const mine = (reading = { at: Date.now() });
    try {
      for (const step of steps) await step();
    } finally {
      if (reading === mine) reading = null; // a stuck round ending does not unlock a newer one
    }
  };
  // Flush pending copilot sends before syncing locks so a delivered send unlocks its tab in the same round.
  // The ATS searches are not in it (searchAts): their pauses never hold the round.
  const ALL = [saveEdits, readPages, readMatches, readGlassdoor, readApplyPages, flushCopilotSends, syncLocks, sendForms, reportTabs];
  // The ATS searches pause for minutes: they run on their own guard, never holding the round's.
  let searching = null;
  const searchAts = async () => {
    if (searching && Date.now() - searching < SEARCHES_WITHIN_MS) return;
    const mine = (searching = Date.now());
    try {
      await readAtsSearch();
    } finally {
      if (searching === mine) searching = null;
    }
  };
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name !== READ) return;
    round(ALL);
    searchAts();
  });
  // The wake and the reload of applAI's page (wake.js): only a message with that type and nothing else,
  // from a page at applAI's own origin. The wake asks for the send lock's tabs, which starts the
  // form_filler at once (#598), and never a send; the reload
  // reloads the extension from its folder (Relancer, on applAI's services), which sends nothing.
  // lock.js's messages (applai-lock, applai-copilot-fields, -saved, -send) come from this
  // extension's own content script in a tab.
  chrome.runtime.onMessage.addListener((message, sender, answer) => {
    if (!message || typeof message !== "object") return;
    const ownTab = sender?.id === chrome.runtime.id && sender.tab?.id !== undefined;
    if (message.type === COPILOT_FIELDS) {
      if (ownTab) copilotFields(sender.tab.id, message.fields, globalThis.fetch, chrome);
      return;
    }
    if (message.type === COPILOT_SAVED) {
      if (ownTab) copilotSaved(sender.tab.id, message.fields, globalThis.fetch, chrome);
      return;
    }
    if (message.type === COPILOT_SEND) {
      if (!ownTab) return;
      const url = sender.frameId ? (sender.tab?.url || message.url) : (message.url || sender.tab?.url);
      copilotSend(sender.tab.id, {
        fields: message.fields ?? null,
        readError: Boolean(message.readError),
        url: typeof url === "string" ? url : "",
        beforeText: typeof message.beforeText === "string" ? message.beforeText : "",
      }, globalThis.fetch, chrome);
      return;
    }
    if (Object.keys(message).join() !== "type") return;
    if (message.type === LOCK) {
      if (!ownTab) return;
      lockAnswer(sender.tab.id, chrome).then(answer);
      return true; // answered once the locks are read
    }
    if (![WAKE, RELOAD].includes(message.type)) return;
    if (!sender?.url || new URL(sender.url).origin !== new URL(APPLAI).origin) return;
    if (message.type === RELOAD) chrome.runtime.reload();
    else round([syncLocks]);
  });
  // Installed, reloaded or updated: ask applAI for its pages at once, so applAI sees it connected
  // within seconds, not at the next alarm. It reads pages only: it sends nothing.
  chrome.runtime.onInstalled.addListener(() => round([readPages]));
  chrome.runtime.onStartup?.addListener(() => clearLocksOnStartup());
  // A tab that loads may be a filling agent's: its lock is set at once, not at the next round.
  chrome.tabs.onUpdated.addListener((tabId, info) => {
    if (info?.url) tabLeft(tabId, info.url, globalThis.fetch, chrome);
    if (info?.status) syncLocks();
  });
  chrome.tabs.onRemoved.addListener((tabId) => lockLost(tabId, globalThis.fetch, chrome));
}
