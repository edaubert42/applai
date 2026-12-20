// The applAI extension's service worker: it reads offer pages with this Chrome's session, locks the
// tabs of the filling agents against sending (ADR 0011), and submits only what the candidate
// authorized (ADR 0003). The form_filler agent, and on copilot code_fill.js, fill the forms. Setup: docs/extension.md.
import { matchesDrawn, readForm, readHtml } from "./forms.js";
import { hideOverlay, showOverlay } from "./overlay.js";
import { isConfirmed, submitForm } from "./send.js";

export const APPLAI = "http://127.0.0.1:8000"; // applai serve's address
const VERSION_HEADER = "X-ApplAI-Extension";
const SHIPPED_HEADER = "X-ApplAI-Shipped-Extension"; // the version in applAI's extension/manifest.json
const RELOADED_FOR = "reloaded-for"; // chrome.storage.local: the shipped version it last reloaded for
export const READ = "read-pages";
export const WAKE = "applai-wake"; // the type of the message applAI's page sends (wake.js)
const RELOAD = "applai-reload"; // the type of the message its Relancer button sends (wake.js)
const LOADED_WITHIN_MS = 30_000; // a form's tab, then it is reported as not loaded
const SEARCHES_WITHIN_MS = 900_000; // 15 searches with 5 to 10 s pauses; a longer one is stuck
const ROUND_WITHIN_MS = 300_000; // a round, then the next alarm starts another
const DRAWN_WITHIN_MS = 15_000; // WTTJ's matches page, then its HTML is read as it is
const TRIES = 3; // a page may draw its form after it loads: read it again 2 s later

// Ask applAI for the pages to read, fetch each with the browser's cookies, send back its HTML.
// JobTeaser's, WTTJ's, Google's, Workday's, Workable's and HelloWork's, as the manifest's host permissions, and LinkedIn's offers already read once, which applAI asks for once a day to see if they closed.
// Google, Workday, Workable and HelloWork draw their pages with JavaScript (a challenge for HelloWork's, a refusal for Workday's): read in an inactive tab instead.
// A page that fails is reported:
// applAI asks for it again only after its next scan, never every minute.
export async function readPages(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let pages;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/pages");
    if (!asked.ok) return;
    pages = await asked.json();
  } catch {
    return; // applAI is not running
  }
  for (const { offer_id, url } of pages) {
    if (!onAllowedHost(url)) continue;
    let path = "", body;
    try {
      if (drawnByScript(url)) {
        body = { html: await inTab(url, browser, wait, (tab) => htmlOf(tab, browser, wait)) };
      } else {
        const page = await fetch(url, { credentials: "include" });
        // A session that expired answers 200 with a sign-in page: that is a failure, not the offer.
        if (page.ok && !leftTheOffer(page, url)) body = { html: await page.text() };
        else [path, body] = ["/failure", { status: page.status }];
      }
    } catch {
      [path, body] = ["/failure", {}]; // not fetched
    }
    await send(fetch, browser, `/api/browser/pages/${offer_id}${path}`, body);
  }
}

// Ask applAI for the LinkedIn, JobTeaser and Welcome to the Jungle offer pages whose Postuler link
// it needs, fetch each once with the browser's cookies (no click, no tab), send back its HTML, or
// the failure: applAI never asks twice. A page redirected, to a sign-in, is a failure with no status. A board offer's
// Google Jobs search, drawn by script, is read in an inactive tab instead, as readPages does.
export async function readApplyPages(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let pages;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/apply-links");
    if (!asked.ok) return;
    pages = await asked.json();
  } catch {
    return; // applAI is not running
  }
  for (const { application_id, url } of pages) {
    if (!onApplyHost(url) && !onGoogle(url)) continue;
    let path = "", body;
    try {
      if (onGoogle(url)) {
        body = { html: await inTab(url, browser, wait, (tab) => htmlOf(tab, browser, wait)) };
      } else {
        const page = await fetch(url, { credentials: "include" });
        if (page.ok && !leftTheOffer(page, url)) body = { html: await page.text() };
        else [path, body] = ["/failure", page.ok ? {} : { status: page.status }];
      }
    } catch {
      [path, body] = ["/failure", {}]; // not fetched
    }
    await send(fetch, browser, `/api/browser/apply-links/${application_id}${path}`, body);
  }
}

// During a scan, applAI asks once for Welcome to the Jungle's matches, shown only when signed in.
// Each page is read in an inactive tab, with the candidate's session, and its HTML posted; applAI
// answers its new offers and the next page, which it alone chooses. It stops with no next page,
// after MAX_MATCH_PAGES, or at a page that fails, reported: applAI asks again at its next scan.
const MAX_MATCH_PAGES = 20;
export async function readMatches(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let url;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/wttj-matches");
    if (!asked.ok) return;
    ({ url } = await asked.json());
  } catch {
    return; // applAI is not running
  }
  for (let page = 1; page <= MAX_MATCH_PAGES && url && onHosts(url, ["https://*.welcometothejungle.com/*"]); page++) {
    let html;
    try {
      html = await inTab(url, browser, wait, (tab) => matchesHtmlOf(tab, browser, wait));
    } catch {
      await send(fetch, browser, "/api/browser/wttj-matches/failure", {});
      return;
    }
    const posted = await send(fetch, browser, "/api/browser/wttj-matches", { page, url, html });
    const read = posted?.ok ? await posted.json().catch(() => null) : null;
    url = read?.next_page;
  }
}

// During a scan, applAI gives the company whose Glassdoor rating it wants; the search for it is
// read in an inactive tab, with the candidate's session, and its HTML posted (no HTML: the tab did
// not load). applAI answers the next company, or none: once a page could not be read, or enough
// were read in this scan. MAX_RATINGS only bounds this round.
const MAX_RATINGS = 20;
export async function readGlassdoor(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let asked;
  try {
    const answer = await applaiFetch(fetch, browser, "/api/browser/glassdoor");
    if (!answer.ok) return;
    asked = await answer.json();
  } catch {
    return; // applAI is not running
  }
  for (let read = 0; read < MAX_RATINGS && asked?.company && onHosts(asked.url, ["https://*.glassdoor.fr/*"]); read++) {
    let html;
    try {
      html = await inTab(asked.url, browser, wait, (tab) => htmlOf(tab, browser, wait));
    } catch {
      html = undefined;
    }
    const posted = await send(fetch, browser, "/api/browser/glassdoor", { company: asked.company, html });
    asked = posted?.ok ? await posted.json().catch(() => null) : null;
    if (asked?.logo) await readGlassdoorLogo(fetch, browser, asked.logo);
  }
}

// A logo applAI names, for a company with none: Glassdoor's media host answers 403 to applAI, so it
// is fetched with the candidate's session and its bytes posted in base64. A logo off that host is
// never fetched; one that fails is not posted, and applAI keeps nothing.
const GLASSDOOR_MEDIA = "https://media.glassdoor.com"; // as the manifest's host permission
async function readGlassdoorLogo(fetch, browser, { company, url }) {
  let body;
  try {
    if (new URL(url).origin !== GLASSDOOR_MEDIA) return;
    const image = await fetch(url, { credentials: "include" });
    if (!image.ok) return;
    const bytes = new Uint8Array(await image.arrayBuffer());
    let binary = "";
    for (let at = 0; at < bytes.length; at += 0x8000) binary += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
    const type = (image.headers.get("Content-Type") ?? "").split(";")[0].trim();
    body = { company, type, data: btoa(binary) };
  } catch {
    return; // not a URL, or not fetched
  }
  await send(fetch, browser, "/api/browser/glassdoor/logo", body);
}

// During a scan, applAI gives the Google site: search on an ATS it wants read (applai.watch.ats_search);
// its first page is read in an inactive tab, with the candidate's session, and its HTML posted (no
// HTML: the tab did not load). applAI answers the next search, or none: once a page was blocked, or
// enough were read in this scan. 5 to 10 s pass between two searches; MAX_SEARCHES only bounds this round.
const MAX_SEARCHES = 15;
export async function readAtsSearch(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let asked;
  try {
    const answer = await applaiFetch(fetch, browser, "/api/browser/ats-search");
    if (!answer.ok) return;
    asked = await answer.json();
  } catch {
    return; // applAI is not running
  }
  for (let read = 0; read < MAX_SEARCHES && asked?.query && onHosts(asked.url, ["https://*.www.google.com/*"]); read++) {
    if (read) await wait(5000 + Math.random() * 5000);
    let html;
    try {
      html = await inTab(asked.url, browser, wait, (tab) => htmlOf(tab, browser, wait));
    } catch {
      html = undefined;
    }
    const posted = await send(fetch, browser, "/api/browser/ats-search", { query: asked.query, html });
    asked = posted?.ok ? await posted.json().catch(() => null) : null;
  }
}

// Only a page it fetches, never a tab: these offer pages are not forms.
function onApplyHost(url) {
  try {
    const { protocol, hostname } = new URL(url);
    return protocol === "https:" && [".linkedin.com", ".jobteaser.com", ".welcometothejungle.com"].some((host) => `.${hostname}`.endsWith(host));
  } catch {
    return false; // not a URL
  }
}

// Whether a fetch was redirected to another host or path than the offer's; JobTeaser adds, or cuts, a slug.
function leftTheOffer(page, url) {
  if (!page.redirected) return false;
  try {
    const [to, from] = [new URL(page.url), new URL(url)];
    const [path, base] = [to.pathname.replace(/\/$/, ""), from.pathname.replace(/\/$/, "")];
    const rest = (long, short) => (short !== "" && long.startsWith(short) ? long.slice(short.length) : null);
    // The same path, the offer's with a slug added, or with the end of its slug cut ("-x", never "/x": not
    // a parent page): "/job-offers/12" is not "/job-offers/123-x", and the root is no prefix.
    const added = /^[-/]/.test(rest(path, base) ?? ""), cut = /^-[^/]*$/.test(rest(base, path) ?? "");
    return to.host !== from.host || !(path === base || added || cut);
  } catch {
    return true; // no readable final URL: do not trust the page
  }
}

// Open url in an inactive applAI tab, run work there once it has loaded, then close the tab.
async function inTab(url, browser, wait, work) {
  if (!onHosts(url, browser.runtime.getManifest().host_permissions)) throw new Error("not_allowed");
  const tab = await browser.tabs.create({ url, active: false });
  try {
    await groupTab(tab, browser);
    await loaded(tab, browser, wait);
    return await framed(tab, browser, () => work(tab));
  } finally {
    await browser.tabs.remove(tab.id).catch(() => {}); // the candidate closed it already
  }
}

export async function loaded(tab, browser, wait) {
  for (let waited = 0; (await browser.tabs.get(tab.id)).status !== "complete"; waited += 500) {
    if (waited >= LOADED_WITHIN_MS) throw new Error("not_loaded");
    await wait(500);
  }
}

// Google's script draws the jobs after the page loads.
async function htmlOf(tab, browser, wait) {
  await wait(2000);
  const [read] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: readHtml });
  return read?.result ?? "";
}

// The matches page's script draws its cards well after the page loads: check every second, up to
// DRAWN_WITHIN_MS, then read the page as it is (applAI records wttj_no_card).
async function matchesHtmlOf(tab, browser, wait) {
  for (let waited = 0; waited < DRAWN_WITHIN_MS; waited += 1000) {
    const [seen] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: matchesDrawn });
    if (seen?.result) break;
    await wait(1000);
  }
  const [read] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: readHtml });
  return read?.result ?? "";
}

// A click's result until applAI has taken it: submit is never clicked twice for one application.
// Kept in chrome.storage.local, as Chrome stops an idle service worker and may itself close; this
// in-memory copy covers a storage write that failed.
const pendingSendReports = new Map();
const sendReportKey = (applicationId) => `send-report:${applicationId}`;

// Submit forms explicitly authorized by the candidate, using only already-open tabs (ADR 0003).
// A stored result is posted again and nothing is clicked; a storage read that fails clicks nothing.
export async function sendForms(
  fetch = globalThis.fetch,
  browser = globalThis.chrome,
  wait = sleep,
  pending = pendingSendReports,
) {
  let sends;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/sends");
    if (!asked.ok) return;
    sends = await asked.json();
  } catch { return; }
  for (const { application_id, url } of sends) {
    const key = sendReportKey(application_id);
    let report = pending.get(application_id) ?? (await browser.storage.local.get(key))[key];
    if (!report) {
      let path = "", body = {};
      try {
        const tab = ((await browser.tabs.query({})) ?? []).find((t) => sameFormUrl(t.url, url));
        if (!tab) [path, body] = ["/failure", { reason: "no_tab" }];
        else {
          await groupTab(tab, browser); // the candidate may have moved it out of the group
          [path, body] = await framed(tab, browser, async () => {
            const fields = await shownFields(tab, browser, wait);
            const [ran] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: submitForm });
            const res = ran?.result;
            if (!res?.ok) return ["/failure", { reason: res?.reason ?? "not_sent" }];
            if (!(await confirmedIn(tab.id, url, res.beforeText ?? "", browser, wait))) {
              return ["/failure", { reason: "not_confirmed" }];
            }
            return ["", fields ? { fields } : {}];
          });
        }
      } catch {
        [path, body] = ["/failure", { reason: "not_sent" }];
      }
      report = { path, body };
      pending.set(application_id, report);
      await browser.storage.local.set({ [key]: report }).catch(() => {}); // kept in memory meanwhile
    }
    const posted = await send(fetch, browser, `/api/browser/sends/${application_id}${report.path}`, report.body);
    if (posted && (posted.ok || posted.status === 404 || posted.status === 409)) {
      pending.delete(application_id);
      await browser.storage.local.remove(key).catch(() => {}); // posted again next pass, then removed
    }
  }
}

// The tab's fields just before the send, so applAI records what the candidate changed there. It
// only reads: readForm, opening nothing (ADR 0003, 0011). Null when it fails or takes over READ_MS.
const READ_MS = 2000;
async function shownFields(tab, browser, wait) {
  const read = browser.scripting.executeScript({ target: { tabId: tab.id }, func: readForm, args: [null, false, true] })
    .then(([done]) => (Array.isArray(done?.result) ? done.result.map(({ label, value, file }) => ({ label, value, file })) : null),
      () => null);
  return Promise.race([read, wait(READ_MS).then(() => null)]);
}

// The send lock of the filling agents' tabs (ADR 0011). applAI lists each agent's tab until final
// validation; lock.js, in every page and frame, asks the service worker whether its tab is locked,
// answered from the tabs last listed: kept in chrome.storage.local, as Chrome stops an idle service
// worker, and in memory, which covers a storage write that failed. A lifted tab stays there, marked
// lifted and never locked again, until its application is sent or dropped: then it is closed.
const LOCKS_KEY = "send-locks";
const LOST_LOCKS_KEY = "send-locks-lost"; // locks from a previous Chrome session, awaiting /failure
const LOCK = "applai-lock"; // the type of lock.js's question
const COPILOT_FIELDS = "applai-copilot-fields", COPILOT_SEND = "applai-copilot-send", COPILOT_SEND_PREFIX = "copilot-send:";
const COPILOT_SAVED = "applai-copilot-saved"; // lock.js: the page is left
export const lastLocks = { tabs: null }; // {tabId: {applicationId, reads, ...}}, none until listed
const pendingCopilotSends = new Map(), watchingCopilotSends = new Set(), latestCopilotSend = new Map();
const copilotSendKey = (id) => `${COPILOT_SEND_PREFIX}${id}`;
// A copilot lock's hosts, given while an agent works in its tab: the tab must stay on them. Its
// allowedHosts, given for every lock: a « Postuler » link to them opens the form (lock.js).
const hostsOf = (hosts, key = "hosts") =>
  (Array.isArray(hosts) && hosts.every((h) => typeof h === "string") ? { [key]: hosts } : {});
// Copilot (ADR 0014): while an agent reads or fills in the tab (working), the tab shows the frame;
// code_fill.js fills only the candidate's tab (copilot). group: the agent's tab group, where a copilot
// tab is until it is filled, and a filling agent's tab while locked; its blank tab is closed with it.
export const lockEntry = (raw) => (typeof raw === "number" ? { applicationId: raw, reads: false }
  : raw && typeof raw.applicationId === "number"
    ? { applicationId: raw.applicationId, reads: Boolean(raw.reads), ...hostsOf(raw.hosts),
      ...hostsOf(raw.allowedHosts, "allowedHosts"), ...(raw.copilot === true ? { copilot: true } : {}),
      ...(raw.working === true ? { working: true } : {}), ...(Number.isInteger(raw.group) ? { group: raw.group } : {}),
      ...(raw.lifted === true ? { lifted: true } : {}), ...(blanksOf(raw.blanks) ? { blanks: raw.blanks } : {}) }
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
const COPILOT_FRAME = "applAI remplit cet onglet · Attends la fin pour modifier";

// The tab group of a copilot agent's blank tab, which its hook reports; undefined when none.
async function agentGroup(tabId, browser) {
  if (typeof tabId !== "number") return undefined;
  const tab = await browser.tabs.get(tabId).catch(() => null);
  return tab?.groupId >= 0 ? tab.groupId : undefined;
}

export async function lockedTabs(browser, known) {
  return known.tabs ?? (await browser.storage.local.get(LOCKS_KEY))[LOCKS_KEY] ?? {};
}

async function readingEntry(tabId, browser, known = lastLocks) {
  const entry = lockEntry((await lockedTabs(browser, known).catch(() => ({})))[String(tabId)]);
  return entry?.reads ? entry : null;
}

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

async function postCopilotSend(id, report, fetch, browser, pending) {
  const posted = await send(fetch, browser, `/api/browser/copilot/${id}${report.path}`, report.body);
  if (posted && (posted.ok || posted.status === 404 || posted.status === 409)) {
    pending.delete(id);
    await browser.storage.local.remove(copilotSendKey(id)).catch(() => {});
  }
}

export async function copilotSend(
  tabId, { fields = null, readError = false, url = "", beforeText = "" } = {},
  fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep,
  known = lastLocks, pending = pendingCopilotSends, watching = watchingCopilotSends,
) {
  const entry = await readingEntry(tabId, browser, known);
  if (!entry) return;
  const { applicationId } = entry, run = {};
  latestCopilotSend.set(applicationId, run); // a later click supersedes this watch: its fields are fresher
  watching.add(applicationId);
  try {
    const valid = !readError && Array.isArray(fields) ? fields : null;
    if (valid) await send(fetch, browser, `/api/browser/copilot/${applicationId}/fields`, { fields: valid });
    const confirmed = await confirmedIn(tabId, url, beforeText, browser, wait);
    if (latestCopilotSend.get(applicationId) !== run) return;
    const report = {
      path: confirmed ? "/sent" : "/unconfirmed",
      body: readError ? { read_error: true } : valid ? { fields: valid } : {},
    };
    pending.set(applicationId, report);
    await browser.storage.local.set({ [copilotSendKey(applicationId)]: report }).catch(() => {});
    await postCopilotSend(applicationId, report, fetch, browser, pending);
  } finally {
    if (latestCopilotSend.get(applicationId) === run) { latestCopilotSend.delete(applicationId); watching.delete(applicationId); }
  }
}

export async function flushCopilotSends(
  fetch = globalThis.fetch, browser = globalThis.chrome, pending = pendingCopilotSends, watching = watchingCopilotSends,
) {
  let stored = {};
  try { stored = (await browser.storage.local.get(null)) ?? {}; } catch { /* retry memory entries */ }
  const reports = new Map(pending);
  for (const [key, report] of Object.entries(stored)) {
    if (!key.startsWith(COPILOT_SEND_PREFIX) || !["/sent", "/unconfirmed"].includes(report?.path)) continue;
    const id = Number(key.slice(COPILOT_SEND_PREFIX.length));
    if (Number.isInteger(id) && !reports.has(id)) reports.set(id, report);
  }
  for (const [id, report] of reports) {
    if (!watching.has(id)) await postCopilotSend(id, report, fetch, browser, pending);
  }
}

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
    const lock = await applaiFetch(fetch, browser, `/api/browser/locks/${entry.applicationId}`)
      .then((asked) => (asked.ok ? asked.json() : null)).catch(() => null);
    const open = await browser.tabs.get(Number(tabId)).then(Boolean, () => false); // closed: dropped
    if (!open) continue;
    if (lock?.status === "lifted" && lock.ended === true) ended.push([Number(tabId), entry, lock.hosts]);
    else if (lock?.status === "lifted") {
      const { applicationId, group, blanks } = entry;
      locked[tabId] = { applicationId, reads: false, lifted: true, ...(group === undefined ? {} : { group }),
        ...(blanks ? { blanks } : {}) };
      if (!entry.lifted) lifted.push(Number(tabId));
    } else {
      locked[tabId] = !lock || entry.lifted ? entry : { applicationId: entry.applicationId, reads: false };
      if (lock && entry.reads) relock.push(Number(tabId));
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
  await browser.storage.local.set({ [LOCKS_KEY]: locked }).catch(() => {});
  for (const [tab] of shown) {
    // Already off its hosts, or an earlier report failed: reported again each sync until it lands.
    if (tab.url && tab.url !== "about:blank") await tabLeft(tab.id, tab.url, fetch, browser, known);
  }
  for (const [tab, applicationId, set] of shown) {
    if (!/^https?:/.test(tab.url ?? "")) continue;
    let report = set ? null : "/set";
    try {
      await browser.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, files: ["lock.js"] });
    } catch {
      report = tab.status === "complete" ? "/failure" : null; // loading: asked again once loaded
    }
    if (report) await send(fetch, browser, `/api/browser/locks/${applicationId}${report}`, { tab_id: tab.id });
  }
  const frame = (tabId, func, args) =>
    browser.scripting.executeScript({ target: { tabId }, func, ...(args ? { args } : {}) }).catch(() => {});
  for (const [tab, , , into, wasWorking] of shown) {
    const { reads, working, group } = locked[tab.id];
    try { // never fatal: only the lock guards the send, wherever the tab is
      if (reads && group !== undefined && tab.groupId === group) await browser.tabs.ungroup(tab.id); // filled: the lock stays
      else if (!reads && into !== undefined && tab.groupId !== into) await browser.tabs.group({ groupId: into, tabIds: [tab.id] });
    } catch { /* the tab or the group is gone */ }
    if (working) await frame(tab.id, showOverlay, [COPILOT_FRAME]); // again after each load: a new page has none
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
// and drops an answer on its way. Chrome injects this function alone.
export function unlockPage() {
  const lock = globalThis.applaiSendLock;
  if (lock) [lock.asks, lock.state] = [lock.asks + 1, "free"];
}

// lock.js's question: whether the sender's tab is locked (and reads for copilot), with the hosts a
// « Postuler » link may open the form on, and copilot where code fills (ADR 0020); locked on error.
export async function lockAnswer(tabId, browser, known = lastLocks) {
  try {
    const entry = lockEntry((await lockedTabs(browser, known))[String(tabId)]);
    if (!entry || entry.lifted) return { locked: false };
    if (entry.reads) return { locked: true, reads: true };
    return { locked: true, ...hostsOf(entry.allowedHosts), ...(entry.copilot && !entry.working ? { copilot: true } : {}) };
  } catch {
    return { locked: true };
  }
}

// A locked tab closed: applAI records the failure, and the agent's next call stops it. A lifted
// tab closed is no failure: the next sync drops it.
async function lockLost(tabId, fetch, browser, known = lastLocks) {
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
async function clearLocksOnStartup(fetch = globalThis.fetch, browser = globalThis.chrome, known = lastLocks) {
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

// The title stays "ApplAI": the extension finds its open group by it, so a new one would lose the tabs.
const GROUP = { title: "ApplAI", color: "green" };

// Post the URLs of the tabs in the applAI tab group, and only those, so applAI shows whether a filled
// form's tab is still open. A group list that cannot be read posts nothing: applAI then says
// "unknown" after a while, never "closed". A post that fails changes nothing there.
export async function reportTabs(fetch = globalThis.fetch, browser = globalThis.chrome) {
  let urls;
  try {
    urls = (await groupedTabs(browser)).map((t) => t.url);
  } catch {
    return;
  }
  await send(fetch, browser, "/api/browser/tabs", { urls });
}

// The tabs in the applAI tab group, and only those. Throws when the groups cannot be listed.
async function groupedTabs(browser) {
  const groups = new Set((await browser.tabGroups.query({ title: GROUP.title })).map((g) => g.id));
  return ((await browser.tabs.query({})) ?? []).filter((t) => t.url && groups.has(t.groupId));
}

// Put a tab the extension uses in its window's applAI tab group, made when missing, so the candidate
// sees which tabs it uses. A tab already in the group is left there. Never fatal: a tab that is not
// grouped is still read, filled or submitted.
export async function groupTab(tab, browser) {
  try {
    const where = tab.windowId === undefined ? {} : { windowId: tab.windowId };
    const [group] = await browser.tabGroups.query({ ...where, title: GROUP.title });
    if (!group) {
      const created = await browser.tabs.group({ tabIds: [tab.id], createProperties: where });
      await browser.tabGroups.update(created, GROUP);
    } else if (tab.groupId !== group.id) {
      await browser.tabs.group({ groupId: group.id, tabIds: [tab.id] });
    }
  } catch { /* the tab goes on ungrouped */ }
}

// Run work while the page shows the frame of a tab in use, and remove it when the work ends, success
// or failure. A frame that cannot be drawn or removed (a page Chrome does not script) is not an error.
async function framed(tab, browser, work) {
  const run = async (func) => {
    try {
      await browser.scripting.executeScript({ target: { tabId: tab.id }, func });
    } catch { /* the page is gone or not scriptable */ }
  };
  await run(showOverlay);
  try {
    return await work();
  } finally {
    await run(hideOverlay);
  }
}

async function confirmedIn(tabId, url, beforeText, browser, wait) {
  for (let tries = 0; tries <= TRIES; tries++) {
    if (tries) await wait(1000);
    try {
      const tab = await browser.tabs.get(tabId);
      if (tab?.url && !sameFormUrl(tab.url, url)) return true;
      if (tab?.status === "complete") {
        const [chk] = await browser.scripting.executeScript({
          target: { tabId }, func: isConfirmed, args: [url, beforeText],
        });
        if (chk?.result) return true;
      }
    } catch { /* tab may be navigating */ }
  }
  return false;
}

function sameFormUrl(a, b) {
  if (!a || !b) return false;
  try {
    const u1 = new URL(a), u2 = new URL(b);
    return u1.origin === u2.origin && u1.pathname.replace(/\/$/, "") === u2.pathname.replace(/\/$/, "") && u1.search === u2.search;
  } catch { return a === b; }
}

export async function applaiFetch(fetch, browser, path, options = {}) {
  const version = browser?.runtime?.getManifest?.()?.version;
  const headers = { ...options.headers, ...(version ? { [VERSION_HEADER]: version } : {}) };
  const answer = await fetch(`${APPLAI}${path}`, Object.keys(headers).length ? { ...options, headers } : options);
  await reloadIfOutdated(answer, version, browser);
  return answer;
}

const numbers = (version) => (/^\d+(\.\d+)*$/.test(version ?? "") ? version.split(".").map(Number) : null);

function olderThan(a, b) {
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    if ((a[i] ?? 0) !== (b[i] ?? 0)) return (a[i] ?? 0) < (b[i] ?? 0);
  }
  return false;
}

const reloading = new Set(); // the browsers whose answers are being checked: calls together reload once

// applai serve copies extension/ into the folder Chrome loads from; an extension older than the
// version applAI says it ships reloads from that folder, once per shipped version: when the copy
// failed, the same version comes again and the extension stays as it is, no loop.
async function reloadIfOutdated(answer, version, browser) {
  const shipped = answer?.headers?.get?.(SHIPPED_HEADER);
  const mine = numbers(version), newer = numbers(shipped);
  if (!mine || !newer || !olderThan(mine, newer) || !browser?.runtime?.reload || reloading.has(browser)) return;
  reloading.add(browser);
  try {
    const kept = await browser.storage.local.get(RELOADED_FOR);
    if (kept[RELOADED_FOR] === shipped) return;
    await browser.storage.local.set({ [RELOADED_FOR]: shipped }); // before the reload: it ends this worker
    browser.runtime.reload();
  } catch {
    // The version could not be kept: reloading again and again is worse than staying as it is.
  } finally {
    reloading.delete(browser);
  }
}

export async function send(fetch, browser, path, body) {
  try {
    return await applaiFetch(fetch, browser, path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    return null; // applAI stopped meanwhile: it asks for it again
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// Whether url is https on a host of the manifest's "https://*.host/*" patterns.
function onHosts(url, patterns) {
  try {
    const { protocol, hostname } = new URL(url);
    const hosts = patterns.map((pattern) => pattern.match(/^https:\/\/\*\.([^/]+)\/\*$/)?.[1]);
    return protocol === "https:" && hosts.some((host) => host && `.${hostname}`.endsWith(`.${host}`));
  } catch {
    return false; // not a URL
  }
}

const HOSTS = [".jobteaser.com", ".welcometothejungle.com", ".google.com", ".google.fr", ".myworkdayjobs.com", ".workable.com", ".hellowork.com", ".linkedin.com"]; // LinkedIn: to see if an offer closed
const GOOGLE = ["https://*.google.com/*", "https://*.google.fr/*"];
const onGoogle = (url) => onHosts(url, GOOGLE);
const drawnByScript = (url) => onHosts(url, [...GOOGLE, "https://*.myworkdayjobs.com/*", "https://*.workable.com/*", "https://*.hellowork.com/*"]);

function onAllowedHost(url) {
  try {
    const { protocol, hostname } = new URL(url);
    return protocol === "https:" && HOSTS.some((host) => `.${hostname}`.endsWith(host));
  } catch {
    return false; // not a URL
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
