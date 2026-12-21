// The applAI extension's service worker: it reads offer pages with this Chrome's session, locks the
// tabs of the filling agents against sending (ADR 0011), and submits only what the candidate
// authorized (ADR 0003). The form_filler agent, and on copilot code_fill.js, fill the forms. Setup: docs/extension.md.
import { matchesDrawn, readForm, readHtml } from "./forms.js";
import { hideOverlay, showOverlay } from "./overlay.js";
import { APPLAI, applaiFetch, send } from "./background/connection.js";
import {
  clearLocksOnStartup, lastLocks, LOCK, lockAnswer, lockedTabs, lockEntry, lockLost, readingEntry, syncLocks, tabLeft,
} from "./background/send_lock.js";
import { isConfirmed, submitForm } from "./send.js";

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

// lock.js's messages from a copilot tab (send_lock.js locks the tabs, ADR 0011).
const COPILOT_FIELDS = "applai-copilot-fields", COPILOT_SEND = "applai-copilot-send", COPILOT_SEND_PREFIX = "copilot-send:";
const COPILOT_SAVED = "applai-copilot-saved"; // lock.js: the page is left
const pendingCopilotSends = new Map(), watchingCopilotSends = new Set(), latestCopilotSend = new Map();
const copilotSendKey = (id) => `${COPILOT_SEND_PREFIX}${id}`;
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
