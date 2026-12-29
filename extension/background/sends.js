// The sends that pass through the worker: sendForms clicks submit on a form the candidate authorized
// (ADR 0003), copilotSend watches the candidate's own send in a copilot tab (ADR 0014).
import { readForm } from "../forms.js";
import { isConfirmed, submitForm } from "../send.js";
import { applaiFetch, send } from "./connection.js";
import { candidateEntry, lastLocks } from "./send_lock.js";
import { framed, groupTab, sleep } from "./tabs.js";

const CONFIRM_TRIES = 30; // a second apart: the site may still be uploading the CV

// A click's result until applAI has taken it: submit is never clicked twice for one application.
// Kept in chrome.storage.local, as Chrome stops an idle service worker and may itself close; this
// in-memory copy covers a storage write that failed.
const pendingSendReports = new Map();
const sendingRun = { now: false }; // a round may start while an earlier one waits for a confirmation
const sendReportKey = (applicationId) => `send-report:${applicationId}`;

// One run at a time: a second would find the first's sends still authorized.
export async function sendForms(
  fetch = globalThis.fetch,
  browser = globalThis.chrome,
  wait = sleep,
  pending = pendingSendReports,
  sending = sendingRun,
) {
  if (sending.now) return;
  sending.now = true;
  try { await sendAuthorized(fetch, browser, wait, pending); } finally { sending.now = false; }
}

// Submit forms explicitly authorized by the candidate, using only already-open tabs (ADR 0003).
// A stored result is posted again and nothing is clicked; a storage read, or the note of the click
// to come, that fails clicks nothing.
async function sendAuthorized(fetch, browser, wait, pending) {
  let sends;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/sends");
    if (!asked.ok) return;
    sends = await asked.json();
  } catch { return; }
  for (const { application_id, url, tab_id, labels = [] } of sends) {
    const key = sendReportKey(application_id);
    let report = pending.get(application_id) ?? (await browser.storage.local.get(key))[key];
    if (!report) {
      let path = "", body = {};
      try {
        // Another tab may show the same form: an earlier fill's, with answers changed since.
        // The form's last page may have another address on its site: submitForm then checks what it shows.
        const tab = ((await browser.tabs.query({})) ?? []).find((t) => t.id === tab_id && sameSite(t.url, url));
        if (!tab) [path, body] = ["/failure", { reason: "no_tab" }];
        else {
          await groupTab(tab, browser); // the candidate may have moved it out of the group
          [path, body] = await framed(tab, browser, async () => {
            const fields = await shownFields(tab, browser, wait);
            // Noted before the click: Chrome stopping this worker while it waits never leads to a second one.
            await browser.storage.local.set({ [key]: { path: "/failure", body: { reason: "not_confirmed" } } });
            const [ran] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: submitForm, args: [url, labels] });
            const res = ran?.result;
            if (!res?.ok) return ["/failure", { reason: res?.reason ?? "not_sent" }];
            if (!(await confirmedIn(tab.id, res.url ?? url, res.beforeText ?? "", browser, wait, res.shadows))) {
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
export async function shownFields(tab, browser, wait) {
  const read = browser.scripting.executeScript({ target: { tabId: tab.id }, func: readForm, args: [null, false, true] })
    .then(([done]) => (Array.isArray(done?.result) ? done.result.map(({ label, value, file }) => ({ label, value, file })) : null),
      () => null);
  return Promise.race([read, wait(READ_MS).then(() => null)]);
}

// lock.js's message from a copilot tab whose candidate clicked send (send_lock.js locks the tabs, ADR 0011).
export const COPILOT_SEND = "applai-copilot-send";
export const COPILOT_SEND_PREFIX = "copilot-send:";
const pendingCopilotSends = new Map(), watchingCopilotSends = new Set(), latestCopilotSend = new Map();
const copilotSendKey = (id) => `${COPILOT_SEND_PREFIX}${id}`;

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
  const entry = await candidateEntry(tabId, browser, known);
  if (!entry) return;
  const { applicationId } = entry, run = {};
  latestCopilotSend.set(applicationId, run); // a later click supersedes this watch: its fields are fresher
  watching.add(applicationId);
  try {
    const valid = !readError && Array.isArray(fields) ? fields : null;
    if (valid) await send(fetch, browser, `/api/browser/copilot/${applicationId}/fields`, { fields: valid });
    // Before the form is filled, a click may only turn a page or open the form: another address
    // confirms nothing, only the site's words do (ADR 0024).
    const confirmed = await confirmedIn(tabId, entry.reads ? url : "", beforeText, browser, wait);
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

async function confirmedIn(tabId, url, beforeText, browser, wait, shadows = false) {
  for (let tries = 0; tries <= CONFIRM_TRIES; tries++) {
    if (tries) await wait(1000);
    try {
      const tab = await browser.tabs.get(tabId);
      if (url && tab?.url && !sameFormUrl(tab.url, url)) return true;
      if (tab?.status === "complete") {
        const [chk] = await browser.scripting.executeScript({
          target: { tabId }, func: isConfirmed, args: shadows ? [url, beforeText, null, true] : [url, beforeText],
        });
        if (chk?.result) return true;
      }
    } catch { /* tab may be navigating */ }
  }
  return false;
}

function sameSite(a, b) {
  try { return new URL(a).origin === new URL(b).origin; } catch { return false; }
}

function sameFormUrl(a, b) {
  if (!a || !b) return false;
  try {
    const u1 = new URL(a), u2 = new URL(b);
    return u1.origin === u2.origin && u1.pathname.replace(/\/$/, "") === u2.pathname.replace(/\/$/, "") && u1.search === u2.search;
  } catch { return a === b; }
}
