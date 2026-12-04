// The ApplAI extension's service worker: it reads offer pages and forms, and fills waiting forms
// with this Chrome's session, blocking every submission in code (ADR 0003). Setup: docs/extension.md.
import { fillForm, filledInView } from "./fill.js";
import { readForm, readHtml, readText } from "./forms.js";
import { hideOverlay, showOverlay, showSignIn } from "./overlay.js";
import { clickApply, signInShown, turnPage, workdayStep } from "./pages.js";
import { isConfirmed, submitForm } from "./send.js";

export const APPLAI = "http://127.0.0.1:8000"; // applai serve's address
const VERSION_HEADER = "X-ApplAI-Extension";
const READ = "read-pages";
const WAKE = "applai-wake"; // the type of the message ApplAI's page sends (wake.js)
const RELOAD = "applai-reload"; // the type of the message its Relancer button sends (wake.js)
const LOADED_WITHIN_MS = 30_000; // a form's tab, then it is reported as not loaded
const TURNED_WITHIN_MS = 10_000; // a page's button clicked, then the page is reported as not turned
const CLICKED_WITHIN_MS = 10_000; // an offer's « Postuler » clicked, then it is reported as no form
const READ_WITHIN_MS = 90_000; // a form's capture, then it is reported as not read
const ROUND_WITHIN_MS = 300_000; // a round, then the next alarm starts another
const TRIES = 3; // a page may draw its form after it loads: read it again 2 s later
const WORKDAY = ["https://*.myworkdayjobs.com/*", "https://*.myworkdaysite.com/*"];

// Ask ApplAI for the pages to read, fetch each with the browser's cookies, send back its HTML.
// JobTeaser's and Google's, as the manifest's host permissions, and LinkedIn's offers already read once,
// which ApplAI asks for once a day to see whether they closed. Google draws its jobs with
// JavaScript: its page is read in an inactive tab instead. A page that fails is reported: ApplAI
// asks for it again only after its next scan, never every minute.
export async function readPages(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let pages;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/pages");
    if (!asked.ok) return;
    pages = await asked.json();
  } catch {
    return; // ApplAI is not running
  }
  for (const { offer_id, url } of pages) {
    if (!onAllowedHost(url)) continue;
    let path = "", body;
    try {
      if (onGoogle(url)) {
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

// Ask ApplAI for the LinkedIn and JobTeaser offer pages whose Postuler link it needs, fetch each
// once with the browser's cookies (no click, no tab), send back its HTML, or the failure: ApplAI
// never asks twice. A page redirected, to a sign-in, is a failure with no status. A board offer's
// Google Jobs search, drawn by script, is read in an inactive tab instead, as readPages does.
export async function readApplyPages(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let pages;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/apply-links");
    if (!asked.ok) return;
    pages = await asked.json();
  } catch {
    return; // ApplAI is not running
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

// Ask ApplAI for the offer pages that hold no form URL; open each, on the manifest's hosts only
// (never LinkedIn's), in an inactive tab, click its « Postuler » once (pages.js: never a submit),
// and post where it lands: a tab the click opened, or the offer's tab gone to another page, within
// 10 s, once loaded. A sign-in page there is reported, its URL never posted; a landing outside the
// manifest's hosts is posted unread. Nothing is filled; every tab is closed. ApplAI asks once.
export async function clickApplyPages(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let pages;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/clicks");
    if (!asked.ok) return;
    pages = await asked.json();
  } catch {
    return; // ApplAI is not running
  }
  for (const { application_id, url } of pages) {
    if (!onHosts(url, browser.runtime.getManifest().host_permissions)) continue; // ApplAI keeps its error
    let path, body;
    try {
      [path, body] = await inTab(url, browser, wait, (tab) => landing(tab, browser, wait));
    } catch (error) {
      [path, body] = ["/failure", { reason: ["no_form", "not_loaded"].includes(error?.message) ? error.message : "not_read" }];
    }
    const sent = await send(fetch, browser, `/api/browser/clicks/${application_id}${path}`, body);
    if (sent?.status === 422) { // ApplAI refused the URL: a failure, never a page clicked every minute
      await send(fetch, browser, `/api/browser/clicks/${application_id}/failure`, { reason: "not_read" });
    }
  }
}

// Click « Postuler » in the offer's tab and wait for where it lands: the path and body to post.
async function landing(tab, browser, wait) {
  const before = withoutHash((await browser.tabs.get(tab.id)).url);
  const [clicked] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: clickApply });
  if (clicked?.result !== "clicked") throw new Error("no_form");
  let opened = null;
  try {
    for (let waited = 0; ; waited += 500) {
      opened = ((await browser.tabs.query({})) ?? []).find((t) => t.openerTabId === tab.id) ?? null;
      const shown = opened ?? (await browser.tabs.get(tab.id));
      if (opened || withoutHash(shown.pendingUrl || shown.url) !== before) {
        await loaded(shown, browser, wait);
        const { url } = await browser.tabs.get(shown.id);
        if (!/^https?:/.test(url ?? "")) throw new Error("no_form");
        if (!onHosts(url, browser.runtime.getManifest().host_permissions)) return ["", { url }]; // read nowhere
        const [signIn] = await browser.scripting.executeScript({ target: { tabId: shown.id }, func: signInShown });
        return signIn?.result ? ["/failure", { reason: "sign_in_needed" }] : ["", { url }];
      }
      if (waited >= CLICKED_WITHIN_MS) throw new Error("no_form");
      await wait(500);
    }
  } finally {
    if (opened) await browser.tabs.remove(opened.id).catch(() => {}); // the offer's tab closes in inTab
  }
}

function withoutHash(url) {
  return (url ?? "").split("#")[0];
}

// Only a page it fetches, never a tab: these offer pages are not forms.
function onApplyHost(url) {
  try {
    const { protocol, hostname } = new URL(url);
    return protocol === "https:" && [".linkedin.com", ".jobteaser.com"].some((host) => `.${hostname}`.endsWith(host));
  } catch {
    return false; // not a URL
  }
}

// Whether a fetch was redirected to another host or path than the offer's.
function leftTheOffer(page, url) {
  if (!page.redirected) return false;
  try {
    const [to, from] = [new URL(page.url), new URL(url)];
    return to.host !== from.host || to.pathname.replace(/\/$/, "") !== from.pathname.replace(/\/$/, "");
  } catch {
    return true; // no readable final URL: do not trust the page
  }
}

// Ask ApplAI for the forms to read; open each in an inactive tab, read its controls there
// (forms.js), close the tab, send the fields back, or the page's text when it shows no control
// the reader knows. A form outside the manifest's hosts is reported, never opened. ApplAI asks
// again for a failed form only after its next scan. A form whose first page turns (pages.js) is
// read page by page: page 1 is posted as such and its tab kept, where each next page ApplAI
// asks for is read once the fill turned to it.
export async function readForms(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let forms;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/forms");
    if (!asked.ok) return;
    forms = await asked.json();
  } catch {
    return; // ApplAI is not running
  }
  for (const { application_id, url, page } of forms) {
    let path = "", body;
    try {
      body = await within(READ_WITHIN_MS, page
        ? onPage(application_id, url, page, browser, wait, async (tab) => ({ ...(await fieldsIn(tab, browser, wait)), page }))
        : readIn(application_id, url, browser, wait));
    } catch (error) {
      const known = ["not_allowed", "not_loaded", "sign_in_needed"];
      const reason = known.includes(error?.message) ? error.message : "not_read";
      [path, body] = ["/failure", page ? { reason, page } : { reason }];
    }
    const sent = await send(fetch, browser, `/api/browser/forms/${application_id}${path}`, body);
    if (sent?.status === 422) {
      // ApplAI refused the fields: a failure, not a form to open again every minute
      await send(fetch, browser, `/api/browser/forms/${application_id}/failure`, page ? { reason: "not_read", page } : { reason: "not_read" });
    }
    // Page 1's tab is kept for the fill only once ApplAI has taken the post.
    if (!page && body.page && !sent?.ok) await dropTab(application_id, browser);
  }
}

// The work's result, or not_read once ms have passed: a capture that never ends must not hold the
// round. The work is not cancelled; it closes its own tab when it ends and its result is dropped.
function within(ms, work) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("not_read")), ms);
    work.then(resolve, reject).finally(() => clearTimeout(timer));
  });
}

// Open url in an inactive ApplAI tab, or use the tab given, run work there once it has loaded,
// then close the tab, unless work called keep.
async function inTab(url, browser, wait, work, given = null) {
  if (!onHosts(url, browser.runtime.getManifest().host_permissions)) throw new Error("not_allowed");
  const tab = given ?? (await browser.tabs.create({ url, active: false }));
  let kept = false;
  try {
    await groupTab(tab, browser);
    await loaded(tab, browser, wait);
    return await framed(tab, browser, () => work(tab, () => (kept = true)));
  } finally {
    if (!kept) await browser.tabs.remove(tab.id).catch(() => {}); // the candidate closed it already
  }
}

async function loaded(tab, browser, wait) {
  for (let waited = 0; (await browser.tabs.get(tab.id)).status !== "complete"; waited += 500) {
    if (waited >= LOADED_WITHIN_MS) throw new Error("not_loaded");
    await wait(500);
  }
}

// The tab of a form read page by page, and the page it shows, kept in chrome.storage.local as
// Chrome stops an idle service worker. A storage that fails keeps nothing: a new tab is opened.
const pageTabKey = (applicationId) => `page-tab:${applicationId}`;

async function keepTab(applicationId, tab, page, browser) {
  await browser.storage.local.set({ [pageTabKey(applicationId)]: { tabId: tab.id, page } }).catch(() => {});
}

async function dropTab(applicationId, browser) {
  const key = pageTabKey(applicationId);
  const kept = (await browser.storage.local.get(key).catch(() => ({})))[key];
  if (kept) await browser.tabs.remove(kept.tabId).catch(() => {});
  await browser.storage.local.remove(key).catch(() => {});
}

// Run work, framed, in the tab showing page: the tab kept for the form when it shows that page or
// an earlier one, else a new tab at the form's URL, page 1. The pages before it are turned there,
// never filled again: the site keeps what was entered. A tab that fails is left open.
async function onPage(applicationId, url, page, browser, wait, work) {
  if (!onHosts(url, browser.runtime.getManifest().host_permissions)) throw new Error("not_allowed");
  const kept = (await browser.storage.local.get(pageTabKey(applicationId)).catch(() => ({})))[pageTabKey(applicationId)];
  let tab = kept?.page <= page ? await browser.tabs.get(kept.tabId).catch(() => null) : null;
  let shown = kept?.page;
  if (!tab) {
    if (kept) await browser.tabs.remove(kept.tabId).catch(() => {}); // it shows a later page
    tab = await browser.tabs.create({ url, active: false });
    shown = 1;
    await keepTab(applicationId, tab, shown, browser);
  }
  await groupTab(tab, browser);
  await loaded(tab, browser, wait);
  return framed(tab, browser, async () => {
    await stopAtSignIn(tab, browser);
    if (onHosts(url, WORKDAY)) { // the step Workday shows, wherever the candidate signed in
      const [step] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: workdayStep });
      shown = step?.result ?? shown;
      if (shown > page) throw new Error("not_turned");
    }
    for (; shown < page; shown++) {
      if ((await turned(tab, browser, wait)) !== "next") throw new Error("not_turned");
      await keepTab(applicationId, tab, shown + 1, browser);
    }
    return work(tab);
  });
}

// A sign-in or account page, on any site: nothing is read nor typed there. Its tab stays for the
// candidate to sign in, with a note (framed).
async function stopAtSignIn(tab, browser) {
  const [found] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: signInShown });
  if (found?.result) throw new Error("sign_in_needed");
}

// A tab a sign-in page kept that finishes loading and shows no sign-in page any more: ApplAI is
// told, serves the capture or fill it paused at once, and they resume there; nothing else is
// clicked. A second resume is safe: ApplAI then serves nothing (applai.browser.signed_in).
export async function resumeOnLoad(tabId, info, browser, resume, fetch = globalThis.fetch) {
  if (info?.status !== "complete") return;
  try {
    const stored = Object.entries(await browser.storage.local.get(null));
    const [key] = stored.find(([name, kept]) => name.startsWith("page-tab:") && kept?.tabId === tabId) ?? [];
    if (!key) return;
    const [found] = await browser.scripting.executeScript({ target: { tabId }, func: signInShown });
    if (found?.result) return;
    await send(fetch, browser, `/api/browser/signed-in/${key.slice("page-tab:".length)}`, {});
    await resume();
  } catch { /* the tab is gone or not scriptable: it waits for the next scan, or Retry */ }
}

// Click the page's next button (pages.js) and wait for other fields; "final" clicks nothing.
// Its fields are compared without opening a dropdown (forms.js).
async function turned(tab, browser, wait) {
  const read = async () => JSON.stringify((await browser.scripting.executeScript({
    target: { tabId: tab.id }, func: readForm, args: [null, false],
  }))[0]?.result);
  const before = await read();
  const [found] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: turnPage, args: [true] });
  if (found?.result === "final") return "final";
  if (found?.result !== "next") throw new Error("not_turned");
  for (let waited = 0; waited < TURNED_WITHIN_MS; waited += 500) {
    try {
      if ((await browser.tabs.get(tab.id)).status === "complete" && (await read()) !== before) return "next";
    } catch { /* the page is loading */ }
    await wait(500);
  }
  throw new Error("not_turned");
}

// Google's script draws the jobs after the page loads.
async function htmlOf(tab, browser, wait) {
  await wait(2000);
  const [read] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: readHtml });
  return read?.result ?? "";
}

// A form is read in the tab a sign-in page kept, where the candidate signed in, else in a new one.
async function readIn(applicationId, url, browser, wait) {
  const key = pageTabKey(applicationId);
  const kept = (await browser.storage.local.get(key).catch(() => ({})))[key];
  const given = kept ? await browser.tabs.get(kept.tabId).catch(() => null) : null;
  return inTab(url, browser, wait, async (tab, keep) => {
    const signedIn = async () => {
      try {
        await stopAtSignIn(tab, browser);
      } catch (error) {
        keep();
        await keepTab(applicationId, tab, 1, browser);
        throw error;
      }
    };
    await signedIn();
    const read = await fieldsIn(tab, browser, wait);
    await signedIn(); // a site draws its sign-in form after the page has loaded
    const [found] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: turnPage, args: [false] });
    if (found?.result !== "next") {
      if (kept) await browser.storage.local.remove(key).catch(() => {}); // its tab is closed
      return read;
    }
    keep();
    await keepTab(applicationId, tab, 1, browser);
    return { ...read, page: 1 };
  }, given);
}

async function fieldsIn(tab, browser, wait) {
  let fields = [];
  for (let tries = 0; tries < TRIES && !fields.length; tries++) {
    if (tries) await wait(2000);
    const [read] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: readForm });
    fields = read?.result ?? [];
  }
  if (fields.length) return { fields };
  // No control it knows: ApplAI's agent reads the fields in the page's text.
  const [read] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: readText });
  return { fields, text: read?.result ?? "" };
}

// Ask ApplAI for forms to fill; fetch attachments, fill in an inactive tab (fill.js), capture a
// screenshot, leave the tab open for the candidate, and post the filled state. A form filled
// page by page is filled in the tab showing the page served, then turned (pages.js), and the
// page posted with its number; the final page is not turned, and posted with its screenshot.
export async function fillForms(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let fills;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/fills");
    if (!asked.ok) return;
    fills = await asked.json();
  } catch { return; }
  for (const { application_id, url, page, actions, labels, sections, again } of fills) {
    let path = "", body;
    try {
      // Resumed: the form's tab, when still open in the group, is shown as it is, filled again never.
      const open = again ? await tabOfForm(url, browser) : null;
      if (open) {
        await showTab(open, browser);
        [path, body] = ["/brought-forward", {}];
      } else {
        body = page
          ? await fillPage(application_id, url, page, actions, [labels, sections], fetch, browser, wait, again)
          : await fillIn(application_id, url, actions, [labels, sections], fetch, browser, wait, again);
      }
    } catch (error) {
      const known = ["not_allowed", "not_loaded", "not_turned", "sign_in_needed", "no_screenshot"];
      [path, body] = ["/failure", { reason: known.includes(error?.message) ? error.message : "not_filled" }];
    }
    const sent = await send(fetch, browser, `/api/browser/fills/${application_id}${path}`, body);
    // A final page posted without screenshot is refused by ApplAI, which keeps no_screenshot itself.
    const unseen = path === "" && body.final && !body.screenshot;
    if (sent?.status === 422 && !unseen) {
      await send(fetch, browser, `/api/browser/fills/${application_id}/failure`, { reason: "not_filled" });
    }
  }
}

async function fillIn(applicationId, url, actions, captured, fetch, browser, wait, again) {
  if (!onHosts(url, browser.runtime.getManifest().host_permissions)) throw new Error("not_allowed");
  const files = await fetchFiles(applicationId, actions, fetch, browser);
  const key = pageTabKey(applicationId);
  const stored = (await browser.storage.local.get(key).catch(() => ({})))[key];
  const tab = (stored ? await browser.tabs.get(stored.tabId).catch(() => null) : null) ?? (await browser.tabs.create({ url, active: false }));
  let kept = false;
  try {
    await groupTab(tab, browser);
    await loaded(tab, browser, wait);
    // The frame is gone before the screenshot: it shows only the page.
    const fields = await framed(tab, browser, async () => {
      await stopAtSignIn(tab, browser);
      return filledIn(tab, actions, files, captured, browser, wait);
    });
    if (!fields.length) throw new Error("not_filled"); // nothing entered: nothing to photograph, nor to keep
    // Fields entered: the tab is the filled form and stays for the candidate to check, photographed
    // or not. It is no longer a tab to reuse, so a retry fills a new tab, never this one twice.
    kept = true;
    if (stored) await browser.storage.local.remove(key).catch(() => {});
    const screenshot = await captureTab(tab, browser);
    if (!screenshot) throw new Error("no_screenshot"); // a form nobody saw filled is not reported filled
    if (again) await showTab(tab, browser).catch(() => {}); // filled: a tab not shown is still reported
    return { fields, screenshot };
  } catch (error) {
    if (error?.message === "sign_in_needed") { // the candidate signs in there
      kept = true;
      await keepTab(applicationId, tab, 1, browser); // the next fill, or the resume, reuses it
    }
    throw error;
  } finally {
    // A filled form keeps its tab: Send uses it (ADR 0003). A failed fill leaves nothing open,
    // but a sign-in page.
    if (!kept) await browser.tabs.remove(tab.id).catch(() => {}); // the candidate closed it already
  }
}

// A page filled and turned, or the final page: its tab stays open, filled or failed (ADR 0003).
async function fillPage(applicationId, url, page, actions, captured, fetch, browser, wait, again) {
  if (!onHosts(url, browser.runtime.getManifest().host_permissions)) throw new Error("not_allowed");
  const files = await fetchFiles(applicationId, actions, fetch, browser);
  const [tab, fields, found] = await onPage(applicationId, url, page, browser, wait, async (tab) => {
    const fields = await filledIn(tab, actions, files, captured, browser, wait);
    const found = await turned(tab, browser, wait);
    if (found === "next") await keepTab(applicationId, tab, page + 1, browser);
    return [tab, fields, found];
  });
  if (found === "next") return { fields, page };
  const screenshot = await captureTab(tab, browser);
  if (again) await showTab(tab, browser).catch(() => {});
  return { fields, ...(screenshot ? { screenshot } : {}), page, final: true };
}

// The tab of the ApplAI group showing this form, none when the candidate closed it.
async function tabOfForm(url, browser) {
  return (await groupedTabs(browser)).find((t) => sameFormUrl(t.url, url)) ?? null;
}

// Make a tab active in its window and focus the window: nothing in the page changes.
async function showTab(tab, browser) {
  await browser.tabs.update(tab.id, { active: true });
  if (tab.windowId !== undefined) await browser.windows.update(tab.windowId, { focused: true });
}

// captured: the labels and sections of the fields captured there, for the add-another blocks
// the page lacks (fill.js).
async function filledIn(tab, actions, files, [labels, sections], browser, wait) {
  let fields = [];
  for (let tries = 0; tries < TRIES && !fields.length; tries++) {
    if (tries) await wait(2000);
    const [done] = await browser.scripting.executeScript({
      target: { tabId: tab.id }, func: fillForm, args: [actions, files, null, labels ?? null, sections ?? null],
    });
    fields = done?.result ?? [];
  }
  return fields;
}

// A click's result until ApplAI has taken it: submit is never clicked twice for one application.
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

// The fields the tab shows just before the send, each with its label and value or file name, so
// ApplAI records what the candidate changed there (#556). It only reads: readForm without opening
// anything (ADR 0003, 0011). Null when the read fails or takes over READ_MS: the send goes on.
const READ_MS = 2000;
async function shownFields(tab, browser, wait) {
  const read = browser.scripting.executeScript({ target: { tabId: tab.id }, func: readForm, args: [null, false, true] })
    .then(([done]) => (Array.isArray(done?.result) ? done.result.map(({ label, value, file }) => ({ label, value, file })) : null),
      () => null);
  return Promise.race([read, wait(READ_MS).then(() => null)]);
}

// The send lock of the filling agents' tabs (ADR 0011). ApplAI lists each agent's tab until final
// validation; lock.js, in every page and frame, asks the service worker whether its tab is locked,
// answered from the tabs last listed: kept in chrome.storage.local, as Chrome stops an idle service
// worker, and in memory, which covers a storage write that failed.
const LOCKS_KEY = "send-locks";
const LOST_LOCKS_KEY = "send-locks-lost"; // locks from a previous Chrome session, awaiting /failure
const LOCK = "applai-lock"; // the type of lock.js's question
const lastLocks = { tabs: null }; // {tabId: applicationId}, none until listed since the worker started

async function lockedTabs(browser, known) {
  return known.tabs ?? (await browser.storage.local.get(LOCKS_KEY))[LOCKS_KEY] ?? {};
}

// Ask ApplAI for the agents' tabs; run lock.js again in every frame of each tab that shows a web
// page, and report the lock set, or failed when the tab is gone or its loaded page cannot run it.
// A blank new tab sends nothing: lock.js locks the page it loads. A tab ApplAI no longer lists is
// unlocked (unlockPage) only once its application passed final validation; one whose lock failed,
// or that a later agent's replaced, stays locked until it closes. ApplAI stopped: nothing changes.
// Runs may overlap, and one may hang: none waits for another, but a run that listed the locks
// before a later run wrote them stops there, so it never drops a tab the hook just set.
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
    return; // ApplAI stopped or storage unreadable: fail closed and leave locks as they were
  }
  const locked = {}, shown = [];
  for (const { application_id, tab_id, set } of listed) {
    const tab = await browser.tabs.get(tab_id).catch(() => null);
    if (!tab) await send(fetch, browser, `/api/browser/locks/${application_id}/failure`, { tab_id });
    else { locked[tab_id] = application_id; shown.push([tab, application_id, set]); }
  }
  const lifted = [];
  for (const [tabId, applicationId] of Object.entries(before).filter(([id]) => !(id in locked))) {
    const lock = await applaiFetch(fetch, browser, `/api/browser/locks/${applicationId}`)
      .then((asked) => (asked.ok ? asked.json() : null)).catch(() => null);
    if (lock?.status === "lifted") lifted.push(Number(tabId));
    else if (await browser.tabs.get(Number(tabId)).catch(() => null)) locked[tabId] = applicationId;
  }
  if (run < (known.written ?? 0)) return; // a later run listed and wrote the locks
  known.written = run;
  known.tabs = locked; // before any page runs lock.js again: its question is answered locked
  await browser.storage.local.set({ [LOCKS_KEY]: locked }).catch(() => {});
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
  for (const tabId of lifted) {
    await browser.scripting.executeScript({ target: { tabId, allFrames: true }, func: unlockPage })
      .catch(() => {}); // the tab is gone, or shows a page lock.js never ran in
  }
}

// Run in every frame of a tab whose lock final validation lifted: lock.js there lets sends through,
// and drops an answer on its way. Chrome injects this function alone.
export function unlockPage() {
  const lock = globalThis.applaiSendLock;
  if (lock) [lock.asks, lock.state] = [lock.asks + 1, "free"];
}

// lock.js's question: whether the sender's tab is locked; locked when the locks cannot be read.
async function lockAnswer(tabId, browser, known = lastLocks) {
  try {
    return { locked: String(tabId) in (await lockedTabs(browser, known)) };
  } catch {
    return { locked: true };
  }
}

// A locked tab closed: ApplAI records the failure, and the agent's next call stops it.
async function lockLost(tabId, fetch, browser, known = lastLocks) {
  const applicationId = (await lockedTabs(browser, known).catch(() => ({})))[tabId];
  if (applicationId !== undefined) await send(fetch, browser, `/api/browser/locks/${applicationId}/failure`, { tab_id: tabId });
}

// Report locks lost to a Chrome restart before any sync can match a reused tab id; keep unreported ones.
async function flushLostLocks(fetch, browser) {
  const lost = (await browser.storage.local.get(LOST_LOCKS_KEY))[LOST_LOCKS_KEY] ?? {};
  const entries = Object.entries(lost);
  if (!entries.length) return true;
  const left = {};
  for (const [tabId, applicationId] of entries) {
    const res = await send(fetch, browser, `/api/browser/locks/${applicationId}/failure`, { tab_id: Number(tabId) });
    if (!res || res.status >= 500) left[tabId] = applicationId;
  }
  await browser.storage.local.set({ [LOST_LOCKS_KEY]: left }).catch(() => {});
  return Object.keys(left).length === 0;
}

// Chrome restarted: tab ids reset per browser session, so move stored locks to send-locks-lost until reported.
async function clearLocksOnStartup(fetch = globalThis.fetch, browser = globalThis.chrome, known = lastLocks) {
  const work = (async () => {
    try {
      const prev = await lockedTabs(browser, known);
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

const GROUP = { title: "ApplAI", color: "green" };

// Post the URLs of the tabs in the ApplAI tab group, and only those, so ApplAI shows whether a filled
// form's tab is still open. A group list that cannot be read posts nothing: ApplAI then says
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

// The tabs in the ApplAI tab group, and only those. Throws when the groups cannot be listed.
async function groupedTabs(browser) {
  const groups = new Set((await browser.tabGroups.query({ title: GROUP.title })).map((g) => g.id));
  return ((await browser.tabs.query({})) ?? []).filter((t) => t.url && groups.has(t.groupId));
}

// Put a tab the extension uses in its window's ApplAI tab group, made when missing, so the candidate
// sees which tabs it uses. A tab already in the group is left there. Never fatal: a tab that is not
// grouped is still read, filled or submitted.
async function groupTab(tab, browser) {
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
// or failure; a sign-in page then gets its note. A frame that cannot be drawn or removed (a page
// Chrome does not script) is not an error.
async function framed(tab, browser, work) {
  const run = async (func) => {
    try {
      await browser.scripting.executeScript({ target: { tabId: tab.id }, func });
    } catch { /* the page is gone or not scriptable */ }
  };
  await run(showOverlay);
  let signIn = false;
  try {
    return await work();
  } catch (error) {
    signIn = error?.message === "sign_in_needed";
    throw error;
  } finally {
    await run(hideOverlay);
    if (signIn) await run(showSignIn);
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

async function fetchFiles(applicationId, actions, fetch, browser) {
  const slots = [...new Set(actions.filter((a) => a.kind === "attach").map((a) => String(a.value)))];
  const files = {};
  for (const slot of slots) {
    const res = await applaiFetch(fetch, browser, `/api/browser/fills/${applicationId}/files/${slot}`);
    if (!res.ok) throw new Error("not_filled");
    const match = (res.headers?.get("Content-Disposition") ?? "").match(/filename="?([^";]+)"?/i);
    let bin = "";
    for (const byte of new Uint8Array(await res.arrayBuffer())) bin += String.fromCharCode(byte);
    files[slot] = { name: match?.[1] ?? `${slot}.pdf`, type: res.headers?.get("Content-Type") ?? "application/pdf", base64: btoa(bin) };
  }
  return files;
}

// The PNG of the tab shown, when its window shows the first control fillForm filled (scrolled to
// there by fillForm); else null: a picture of the wrong view proves nothing.
async function captureTab(tab, browser) {
  let previous = null;
  try {
    previous = (await browser.tabs.query?.({ active: true, windowId: tab.windowId }))?.[0]?.id ?? null;
    await browser.tabs.update(tab.id, { active: true });
    const [seen] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: filledInView });
    if (!seen?.result) return null;
    const dataUrl = await browser.tabs.captureVisibleTab(tab.windowId, { format: "png" });
    return dataUrl?.replace(/^data:image\/png;base64,/, "") || null;
  } catch { return null; } finally {
    if (previous !== null && previous !== tab.id) await browser.tabs.update(previous, { active: true }).catch(() => {});
  }
}

function applaiFetch(fetch, browser, path, options = {}) {
  const version = browser?.runtime?.getManifest?.()?.version;
  const headers = { ...options.headers, ...(version ? { [VERSION_HEADER]: version } : {}) };
  return fetch(`${APPLAI}${path}`, Object.keys(headers).length ? { ...options, headers } : options);
}

async function send(fetch, browser, path, body) {
  try {
    return await applaiFetch(fetch, browser, path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    return null; // ApplAI stopped meanwhile: it asks for it again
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

const HOSTS = [".jobteaser.com", ".google.com", ".google.fr", ".linkedin.com"]; // LinkedIn: to see if an offer closed
const onGoogle = (url) => onHosts(url, ["https://*.google.com/*", "https://*.google.fr/*"]);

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
  // The locks just before the sends: a tab final validation unlocked can send in the same round.
  const ALL = [readPages, readApplyPages, clickApplyPages, readForms, fillForms, syncLocks, sendForms, reportTabs];
  const FILLS = [readForms, fillForms];
  chrome.alarms.onAlarm.addListener((alarm) => alarm.name === READ && round(ALL));
  // The wake and the reload of ApplAI's page (wake.js): only a message with that type and nothing else,
  // from a page at ApplAI's own origin. The wake starts a round of fills, never a send; the reload
  // reloads the extension from its folder (Relancer, on ApplAI's services), which sends nothing.
  // lock.js's question, from this extension's own content script in a tab, is answered apart.
  chrome.runtime.onMessage.addListener((message, sender, answer) => {
    if (Object.keys(message ?? {}).join() !== "type") return;
    if (message.type === LOCK) {
      if (sender?.id !== chrome.runtime.id || sender.tab?.id === undefined) return;
      lockAnswer(sender.tab.id, chrome).then(answer);
      return true; // answered once the locks are read
    }
    if (![WAKE, RELOAD].includes(message.type)) return;
    if (!sender?.url || new URL(sender.url).origin !== new URL(APPLAI).origin) return;
    if (message.type === RELOAD) chrome.runtime.reload();
    else round(FILLS);
  });
  // Installed, reloaded or updated: ask ApplAI for its pages at once, so ApplAI sees it connected
  // within seconds, not at the next alarm. It reads pages only: it fills and sends nothing.
  chrome.runtime.onInstalled.addListener(() => round([readPages]));
  chrome.runtime.onStartup?.addListener(() => clearLocksOnStartup());
  chrome.tabs.onUpdated.addListener((tabId, info) => resumeOnLoad(tabId, info, chrome, () => round(FILLS)));
  // A tab that loads may be a filling agent's: its lock is set at once, not at the next round.
  chrome.tabs.onUpdated.addListener((tabId, info) => info?.status && syncLocks());
  chrome.tabs.onRemoved.addListener((tabId) => lockLost(tabId, globalThis.fetch, chrome));
}
