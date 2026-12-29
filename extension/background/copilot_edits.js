// What the candidate types in a copilot tab (ADR 0014), kept by applAI for « Réessayer »: the fields
// lock.js reads and the saves, posted again each minute when applAI did not take them.
import { send } from "./connection.js";
import { candidateEntry, lastLocks, lockedTabs, lockEntry, readingEntry } from "./send_lock.js";
import { shownFields } from "./sends.js";
import { sleep } from "./tabs.js";

// lock.js's messages from a copilot tab (send_lock.js locks the tabs, ADR 0011; sends.js watches its send).
export const COPILOT_FIELDS = "applai-copilot-fields";
export const COPILOT_SAVED = "applai-copilot-saved"; // lock.js: the page is left
export async function copilotFields(tabId, fields, fetch = globalThis.fetch, browser = globalThis.chrome, known = lastLocks) {
  const entry = Array.isArray(fields) ? await candidateEntry(tabId, browser, known) : null;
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
