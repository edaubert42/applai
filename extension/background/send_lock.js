// The worker's side of the send lock: src/applai/chrome/send_lock.py is applAI's.
import { readLanguage, t } from "../texts.js";
import { applaiFetch, send } from "./connection.js";
import { hideOverlay, showNotice, showOverlay } from "./overlay.js";

// The send lock of the filling agents' tabs (ADR 0011). applAI lists each agent's tab until final
// validation; lock.js, in every page and frame, asks the service worker whether its tab is locked,
// answered from the tabs last listed: kept in chrome.storage.local, as Chrome stops an idle service
// worker, and in memory, which covers a storage write that failed. A lifted tab stays there, marked
// lifted and never locked again, until its application is sent or dropped: then it is closed.
export const LOCKS_KEY = "send-locks";
const LOST_LOCKS_KEY = "send-locks-lost"; // locks from a previous Chrome session, awaiting /failure
export const LOCK = "applai-lock"; // the type of lock.js's question
export const CANCELLED = "applai-lock-cancelled"; // of its message once a page, a click of the candidate's cancelled
export const lastLocks = { tabs: null }; // {tabId: {applicationId, reads, ...}}, none until listed
// A copilot lock's hosts, given while an agent works in its tab: the tab must stay on them. Its
// allowedHosts, given for every lock: a « Postuler » link to them opens the form (lock.js).
const hostsOf = (hosts, key = "hosts") =>
  (Array.isArray(hosts) && hosts.every((h) => typeof h === "string") ? { [key]: hosts } : {});
// Copilot (ADR 0014): while an agent reads or fills in the tab (working), the tab shows the frame;
// code_fill.js fills only the candidate's tab (copilot). group: the agent's tab group, where a copilot
// tab is until it is filled, and a filling agent's tab while locked; its blank tab is closed with it.
// wasCopilot: a copilot tab whose lock failed or was lifted, which code no longer fills (fronts.js shows it).
export const lockEntry = (raw) => (typeof raw === "number" ? { applicationId: raw, reads: false }
  : raw && typeof raw.applicationId === "number"
    ? { applicationId: raw.applicationId, reads: Boolean(raw.reads), ...hostsOf(raw.hosts),
      ...hostsOf(raw.allowedHosts, "allowedHosts"), ...(raw.copilot === true ? { copilot: true } : {}),
      ...(raw.working === true ? { working: true } : {}), ...(Number.isInteger(raw.group) ? { group: raw.group } : {}),
      ...(raw.lifted === true ? { lifted: true } : {}), ...(raw.wasCopilot === true ? { wasCopilot: true } : {}), ...(blanksOf(raw.blanks) ? { blanks: raw.blanks } : {}) }
    : null);
// Chrome shows a tab's URL only with the "tabs" permission or host permissions for its page: with
// <all_urls>, a tab whose URL it hides shows no web page. It runs no script in a blank tab nor in a
// chrome:// one, so it cannot tell them apart: the group's blank tabs are those showing no page when
// the agent's tab is first locked (blanks), or the one the hook reports (group_tab_id).
const BLANK_URLS = ["about:blank", "chrome://newtab/"];
const noPage = (tab) => BLANK_URLS.includes(tab.url) || (!tab.url && !tab.pendingUrl);
const blanksOf = (ids) => Array.isArray(ids) && ids.length > 0 && ids.every(Number.isInteger);
async function groupBlanks(group, tabId, browser) {
  const grouped = (await browser.tabs.query({ groupId: group }).catch(() => [])) ?? [];
  return grouped.filter((t) => t.id !== tabId && noPage(t)).map((t) => t.id);
}
// The tab group of a copilot agent's blank tab, which its hook reports; undefined when none.
async function agentGroup(tabId, browser) {
  if (typeof tabId !== "number") return undefined;
  const tab = await browser.tabs.get(tabId).catch(() => null);
  return tab?.groupId >= 0 ? tab.groupId : undefined;
}

export async function lockedTabs(browser, known) {
  return known.tabs ?? (await browser.storage.local.get(LOCKS_KEY))[LOCKS_KEY] ?? {};
}

export async function readingEntry(tabId, browser, known = lastLocks) {
  const entry = lockEntry((await lockedTabs(browser, known).catch(() => ({})))[String(tabId)]);
  return entry?.reads ? entry : null;
}

// The copilot tab whose lock.js reports a click of the candidate's (ADR 0024): ready for them (reads)
// or before that, though an agent started since the click, which went through.
export async function candidateEntry(tabId, browser, known = lastLocks) {
  const entry = lockEntry((await lockedTabs(browser, known).catch(() => ({})))[String(tabId)]);
  return entry && !entry.lifted && (entry.reads || entry.copilot || entry.wasCopilot) ? entry : null;
}
// Whether a trusted event in the tab is the candidate's: copilot's, its lock failed or not, no agent in it.
const theirs = (entry) => Boolean((entry?.copilot || entry?.wasCopilot) && !entry.working);

// Ask applAI for the agents' tabs; run lock.js again in every frame of each tab that shows a web
// page, and report the lock set, or failed when the tab is gone or its loaded page cannot run it.
// A blank new tab sends nothing: lock.js locks the page it loads. A tab applAI no longer lists is
// unlocked (unlockPage) only once its application passed final validation; one whose lock failed,
// or that a later agent's replaced, stays locked until it closes. applAI stopped: nothing changes.
// Runs may overlap, and one may hang: none waits for another, but a run that listed the locks
// before a later run wrote them stops there, so it never drops a tab the hook just set.
// Copilot: the candidate's tab joins the group of the agent's blank tab, and leaves it with
// tabs.ungroup once filled (send: candidate), its lock kept; it shows the frame while working.
// A tab lifted is kept, unlocked, until applAI says its application ended (sent or dropped): it is
// then closed with its group's blank tabs, unless the candidate took it off the lock's hosts.
export async function syncLocks(fetch = globalThis.fetch, browser = globalThis.chrome, known = lastLocks) {
  if (known.starting) await known.starting;
  let listed, before, run;
  try {
    if (!(await flushLostLocks(fetch, browser))) return;
    run = known.runs = (known.runs ?? 0) + 1;
    const asked = await applaiFetch(fetch, browser, "/api/browser/locks");
    if (!asked.ok) return;
    listed = await asked.json();
    before = await lockedTabs(browser, known);
  } catch {
    return; // applAI stopped or storage unreadable: fail closed and leave locks as they were
  }
  await readLanguage(browser); // the frame's
  const locked = {}, shown = [];
  for (const { application_id, tab_id, set, send: sendMode, hosts, allowed_hosts, group_tab_id, working, copilot } of listed) {
    const tab = await browser.tabs.get(tab_id).catch(() => null);
    if (!tab) await send(fetch, browser, `/api/browser/locks/${application_id}/failure`, { tab_id });
    else {
      const was = lockEntry(before[tab_id]), into = await agentGroup(group_tab_id, browser);
      // A filling agent's tab opens in its agent's group; a copilot tab is the candidate's, in theirs.
      const own = copilot || !(tab.groupId >= 0) ? undefined : tab.groupId;
      const group = into ?? (was?.applicationId === application_id ? was.group : undefined) ?? own;
      // Taken once, as the lock starts: a tab opened in the group later is the candidate's.
      const blanks = typeof group_tab_id === "number" ? [group_tab_id]
        : was?.applicationId === application_id ? was.blanks : own === undefined ? [] : await groupBlanks(own, tab_id, browser);
      locked[tab_id] = { applicationId: application_id, reads: sendMode === "candidate", ...hostsOf(hosts),
        ...hostsOf(allowed_hosts, "allowedHosts"), ...(working === true ? { working: true } : {}), ...(group === undefined ? {} : { group }),
        ...(blanksOf(blanks) ? { blanks } : {}), ...(copilot === true ? { copilot: true } : {}) };
      shown.push([tab, application_id, set, into, Boolean(was?.working)]);
    }
  }
  const lifted = [], relock = [], unframe = [], ended = [];
  for (const [tabId, raw] of Object.entries(before).filter(([id]) => !(id in locked))) {
    const { working, ...entry } = lockEntry(raw) ?? {};
    if (entry.applicationId === undefined) continue;
    if (working) unframe.push(Number(tabId));
    const past = entry.copilot || entry.wasCopilot ? { wasCopilot: true } : {};
    const lock = await applaiFetch(fetch, browser, `/api/browser/locks/${entry.applicationId}`)
      .then((asked) => (asked.ok ? asked.json() : null)).catch(() => null);
    const open = await browser.tabs.get(Number(tabId)).then(Boolean, () => false); // closed: dropped
    if (!open) continue;
    if (lock?.status === "lifted" && lock.ended === true) ended.push([Number(tabId), entry, lock.hosts]);
    else if (lock?.status === "lifted") {
      const { applicationId, group, blanks } = entry;
      locked[tabId] = { applicationId, reads: false, lifted: true, ...(group === undefined ? {} : { group }),
        ...(blanks ? { blanks } : {}), ...past };
      if (!entry.lifted) lifted.push(Number(tabId));
    } else {
      // applAI not answering: whether an agent works there stays as it was. A lock that failed under an
      // agent still running stays shut to every click until a later answer says it ended.
      const works = (lock ? lock.working : working) === true ? { working: true } : {};
      locked[tabId] = !lock || entry.lifted ? { ...entry, ...works } : { applicationId: entry.applicationId, reads: false, ...past, ...works };
      if (lock && (entry.reads || theirs(lockEntry(raw)) !== theirs(locked[tabId]))) relock.push(Number(tabId));
    }
  }
  if (run < (known.written ?? 0)) return; // a later run listed and wrote the locks
  known.written = run;
  // A run that wrote the locks since `before` was read dropped, and closed, the tabs it found ended.
  const closing = ended.filter(([tabId]) => !known.tabs || String(tabId) in known.tabs);
  // An overlapping run may have framed a tab since `before` was read: hide it too, listed or not.
  for (const entry of shown) entry[4] = Boolean(lockEntry(known.tabs?.[entry[0].id])?.working || entry[4]);
  for (const [tabId, raw] of Object.entries(known.tabs ?? {})) {
    const id = Number(tabId);
    if (lockEntry(raw)?.working && !shown.some(([tab]) => tab.id === id) && !unframe.includes(id)) unframe.push(id);
  }
  known.tabs = locked; // before any page runs lock.js again: its question is answered locked
  // Not stored: not reported set, so the agent waits for the next sync. A silent worker's pages read the store (ADR 0025).
  const stored = await browser.storage.local.set({ [LOCKS_KEY]: locked }).then(() => true, () => false);
  for (const [tab] of shown) {
    // Already off its hosts, or an earlier report failed: reported again each sync until it lands.
    if (tab.url && tab.url !== "about:blank") await tabLeft(tab.id, tab.url, fetch, browser, known);
  }
  for (const [tab, applicationId, set] of shown) {
    if (!/^https?:/.test(tab.url ?? "")) continue;
    let report = set || !stored ? null : "/set";
    try {
      await browser.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, files: ["lock.js"] });
    } catch {
      report = tab.status === "complete" ? "/failure" : null; // loading: asked again once loaded
    }
    // working: the page was locked against every click, for the agent applAI said works there.
    const works = report === "/set" && locked[tab.id].working ? { working: true } : {};
    if (report) await send(fetch, browser, `/api/browser/locks/${applicationId}${report}`, { tab_id: tab.id, ...works });
  }
  const frame = (tabId, func, args) =>
    browser.scripting.executeScript({ target: { tabId }, func, ...(args ? { args } : {}) }).catch(() => {});
  for (const [tab, , , into, wasWorking] of shown) {
    const { reads, working, group } = locked[tab.id];
    try { // never fatal: only the lock guards the send, wherever the tab is
      if (reads && group !== undefined && tab.groupId === group) await browser.tabs.ungroup(tab.id); // filled: the lock stays
      else if (!reads && into !== undefined && tab.groupId !== into) await browser.tabs.group({ groupId: into, tabIds: [tab.id] });
    } catch { /* the tab or the group is gone */ }
    if (working) await frame(tab.id, showOverlay, [t("frame.copilot")]); // again after each load: a new page has none
    else if (wasWorking) await frame(tab.id, hideOverlay);
  }
  for (const tabId of relock) {
    await browser.scripting.executeScript({ target: { tabId, allFrames: true }, files: ["lock.js"] }).catch(() => {});
  }
  for (const [tabId, { lifted: wasLifted, group, blanks: seenBlank = [] }, hosts] of closing) {
    const tab = await browser.tabs.get(tabId).catch(() => null);
    if (!tab) continue; // closed meanwhile
    if (!onLockHosts(tab.url, hosts)) { // the candidate reused it: kept open, unlocked
      if (!wasLifted) lifted.push(tabId);
      continue;
    }
    const blanks = []; // still in the agent's group, still showing no web page
    for (const id of seenBlank) {
      const blank = await browser.tabs.get(id).catch(() => null);
      if (blank && group !== undefined && blank.groupId === group && noPage(blank)) blanks.push(id);
    }
    for (const id of [tabId, ...blanks]) {
      await browser.tabs.remove(id).catch(() => {}); // the candidate closed it already
    }
  }
  for (const tabId of lifted) {
    await browser.scripting.executeScript({ target: { tabId, allFrames: true }, func: unlockPage })
      .catch(() => {}); // the tab is gone, or shows a page lock.js never ran in
  }
  for (const tabId of unframe) await frame(tabId, hideOverlay);
}

// Run in every frame of a tab whose lock final validation lifted: lock.js there lets sends through,
// and drops an answer on its way; so does the lock a reload of the extension left there. Chrome
// injects this function alone.
export function unlockPage() {
  const lock = globalThis.applaiSendLock;
  if (lock) [lock.asks, lock.state] = [lock.asks + 1, "free"];
  globalThis.dispatchEvent?.(new Event("applai-lock-lifted"));
}

// lock.js's question: whether the sender's tab is locked (and reads for copilot), with the hosts a
// « Postuler » link may open the form on, and copilot in a copilot tab no agent works in, where the
// candidate's clicks pass (ADR 0020, 0024); locked on error.
export async function lockAnswer(tabId, browser, known = lastLocks) {
  try {
    const entry = lockEntry((await lockedTabs(browser, known))[String(tabId)]);
    if (!entry || entry.lifted) return { locked: false };
    if (entry.reads) return { locked: true, reads: true };
    return { locked: true, ...hostsOf(entry.allowedHosts), ...(theirs(entry) ? { copilot: true } : {}) };
  } catch {
    return { locked: true };
  }
}

// lock.js cancelled a click of the candidate's: the tab's page says why, whatever frame it was in,
// and names the panel's Take over; nothing in a tab whose lock went off since.
export async function sayCancelled(tabId, browser, known = lastLocks) {
  const { locked } = await lockAnswer(tabId, browser, known);
  if (!locked) return;
  await readLanguage(browser);
  await browser.scripting.executeScript({ target: { tabId }, func: showNotice, args: [t("lock.cancelled")] }).catch(() => {});
}

// A locked tab closed: applAI records the failure, and the agent's next call stops it. A lifted
// tab closed is no failure: the next sync drops it.
export async function lockLost(tabId, fetch, browser, known = lastLocks) {
  const entry = lockEntry((await lockedTabs(browser, known).catch(() => ({})))[tabId]);
  if (entry && !entry.lifted) await send(fetch, browser, `/api/browser/locks/${entry.applicationId}/failure`, { tab_id: tabId });
}

// A copilot tab an agent works in went to a URL off its lock's hosts: applAI records it, ends the
// lock, and the agent's next call stops it. A tab without hosts is not checked.
export async function tabLeft(tabId, url, fetch = globalThis.fetch, browser = globalThis.chrome, known = lastLocks) {
  const entry = lockEntry((await lockedTabs(browser, known).catch(() => ({})))[String(tabId)]);
  if (!entry?.hosts) return;
  if (!onLockHosts(url, entry.hosts)) {
    await send(fetch, browser, `/api/browser/locks/${entry.applicationId}/failure`, { tab_id: tabId, reason: "left_site" });
  }
}

export function onLockHosts(url, hosts) {
  try {
    const { protocol, hostname } = new URL(url);
    return /^https?:$/.test(protocol) && Array.isArray(hosts) && hosts.includes(hostname);
  } catch {
    return false; // not a URL: off the hosts
  }
}

// Report locks lost to a Chrome restart before any sync can match a reused tab id; keep unreported ones.
async function flushLostLocks(fetch, browser) {
  const lost = (await browser.storage.local.get(LOST_LOCKS_KEY))[LOST_LOCKS_KEY] ?? {};
  const entries = Object.entries(lost);
  if (!entries.length) return true;
  const left = {};
  for (const [tabId, raw] of entries) {
    const entry = lockEntry(raw);
    if (!entry) continue;
    const res = await send(fetch, browser, `/api/browser/locks/${entry.applicationId}/failure`, { tab_id: Number(tabId) });
    if (!res || res.status >= 500) left[tabId] = raw;
  }
  await browser.storage.local.set({ [LOST_LOCKS_KEY]: left }).catch(() => {});
  return Object.keys(left).length === 0;
}

// Chrome restarted: tab ids reset per browser session, so move stored locks to send-locks-lost until
// reported. A lifted one is dropped: its tab is neither locked nor closed any more.
export async function clearLocksOnStartup(fetch = globalThis.fetch, browser = globalThis.chrome, known = lastLocks) {
  const work = (async () => {
    try {
      const prev = Object.fromEntries(Object.entries(await lockedTabs(browser, known)).filter(([, raw]) => !lockEntry(raw)?.lifted));
      const lost = (await browser.storage.local.get(LOST_LOCKS_KEY))[LOST_LOCKS_KEY] ?? {};
      await browser.storage.local.set({ [LOST_LOCKS_KEY]: { ...lost, ...prev } });
      known.written = known.runs = (known.runs ?? 0) + 1;
      known.tabs = {};
      await browser.storage.local.set({ [LOCKS_KEY]: {} });
      await flushLostLocks(fetch, browser);
    } catch { /* storage unreadable: fail closed */ }
  })();
  known.starting = work;
  try { await work; } finally { if (known.starting === work) known.starting = null; }
}
