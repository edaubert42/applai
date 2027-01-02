// The code fill of a copilot tab (ADR 0019), run by the service worker (worker.js). Its loop reads
// the page (readForm, its options opened), with whether it shows a send control, and posts the read
// to applAI, which answers what code does next. fill: it fetches each file an attach names, carries
// out the actions in the tab (fillFields, which reads each value back), posts what each gave to
// /filled, and reads again. wait: it reads again 2 s later. follow: it moves the tab to the form's URL
// step (the read's apply_href, applyHref, or the form's URL), clicking nothing, and reads again 2 s
// later. google: it clicks the page's Google
// sign-in control, once (ADR 0020). turn, on Workday: it clicks the next control (turnPage), never
// one labelled as a send, and reads the next page 2 s later, up to 4 more times while it is the same;
// with none, or after two clicks the same page is still read, each field of the page goes to /filled
// as not_held (the form_filler takes over) and it stops. agent, done, sign_in or any error: it stops,
// and what it did not post is read again by its next start; Google's own pages are never read. After
// its first post it asks for the locks (syncLocks), so lock.js guards the tab, and it types only in a tab whose lock cancels every send:
// copilot's, of its application, below the candidate's turn, no agent in it, on its allowed hosts.
// A tab closed is reported as a lock failure; one gone off them, still open, waits for its way back. One loop per tab: it starts at the
// click on « Remplir avec applAI » (popup.js), again for each copilot lock when its tab finishes
// loading and at the minute's alarm: a worker Chrome stopped loses nothing. It never sends (ADR 0003).
// The side panel's « Joindre ici » (attachFile) attaches one file to the page's slot picked, apart from the loop.
// It also starts on the tab it opens for an application that asks for one (openAskedTabs), at the
// minute's alarm and at once on a wake of applAI's page (« Intéressé », « Reprendre », as final validation's ask).
import { APPLAI, applaiFetch, send } from "./background/connection.js";
import { READ, WAKE } from "./background.js";
import { frontOf, frontsAsked, inTurn, itsTab, offerTab, opened, openIn, showFronts, showTab } from "./background/fronts.js";
import { groupTab, loaded, sleep } from "./background/tabs.js";
import { lastLocks, lockedTabs, lockEntry, onLockHosts, syncLocks } from "./background/send_lock.js";
import { fillFields } from "./fill.js";
import { asksFile, readForm } from "./forms.js";

const WAIT_MS = 2000; // while applAI drafts or plans
const LOADING = 4; // reads of the same page after a click before Workday is said to refuse it
const START = "applai-code-fill"; // the type of popup.js's message after the click
const ATTACH = "applai-attach"; // the type of panel.js's message for « Joindre ici »
const running = new Map(); // tabId: its loop

// Run in the page, alone: whether a control's own label holds one of lock.js's send words.
export function showsSend(root) {
  root ??= document;
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/;
  const CONTROL = 'button, input[type="submit"], input[type="button"], input[type="image"], a, [role="button"]';
  const fold = (text) => (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  return [...root.querySelectorAll(CONTROL)].some((el) =>
    [el.tagName === "INPUT" ? el.value : el.textContent, el.getAttribute("aria-label"), el.getAttribute("title")]
      .some((label) => SEND.test(fold(label))));
}

// Run in the page, alone: click Workday's next control, unless its own label holds one of lock.js's
// send words. Neither id was checked on a real site. Gives "clicked", "send" or "missing".
export function turnPage(root) {
  root ??= document;
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/;
  const fold = (text) => (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const next = root.querySelector('[data-automation-id="pageFooterNextButton"]') ??
    root.querySelector('[data-automation-id="bottom-navigation-next-button"]');
  if (!next) return "missing";
  const labels = [next.tagName === "INPUT" ? next.value : next.textContent, next.getAttribute("aria-label"), next.getAttribute("title")];
  if (labels.some((label) => SEND.test(fold(label)))) return "send";
  next.click();
  return "clicked";
}

// Run in the page, alone: whether it shows a Google sign-in control (Workday's, else a button or link
// labelled to sign in or continue with Google), clicked once when click is true (ADR 0020).
export function googleSignIn(root, click) {
  root ??= document;
  const GOOGLE = /^(sign in|continue|se connecter|continuer) (with|avec) google$/;
  const fold = (text) => (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const control = root.querySelector('button[data-automation-id="GoogleSignInButton"]')
    ?? [...root.querySelectorAll('button, a, [role="button"]')].find((el) =>
      [el.textContent, el.getAttribute("aria-label")].some((label) => GOOGLE.test(fold(label))));
  if (control && click) control.click();
  return Boolean(control);
}

// Run in the page, alone: its first web link outside any form labelled to apply (capture.py's _APPLY),
// saying « intéressé(e) », or labelled only « I'm interested », which applAI may follow; else null.
export function applyHref(root) {
  root ??= document;
  const APPLY = /\b(postuler|candidater|apply)\b|\binteressee?s?\b|^i (m|am) interested$/;
  const fold = (text) => (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const textOf = (node) => { // the label as shown, as send.js's; an SVG's title is a tooltip
    if (node.nodeType === 3) return node.data;
    if (["style", "script", "title"].includes(node.localName)) return "";
    const slotted = node.tagName === "SLOT" ? node.assignedNodes() : [];
    return [...(slotted.length ? slotted : (node.shadowRoot ?? node).childNodes)].map(textOf).join("");
  };
  const link = [...root.querySelectorAll("a[href]")].find((a) => !a.closest("form") && /^https?:/.test(a.href) &&
    [textOf(a), a.getAttribute("aria-label")].some((label) => APPLY.test(fold(label))));
  return link && link.href.length <= 2000 ? link.href : null;
}

const fillable = (entry) => Boolean(entry?.copilot && !entry.reads && !entry.lifted && !entry.working);

// The tab's lock, when code may type under it: else lock.js lets a send through, or an agent works there.
async function lockOf(applicationId, tabId, browser, known) {
  const entry = lockEntry((await lockedTabs(browser, known).catch(() => ({})))[String(tabId)]);
  return entry?.applicationId === applicationId && fillable(entry) ? entry : null;
}

// The tab, open and, once locked, on its lock's hosts; else null (a closed tab's lock failure reported).
async function tabOf(applicationId, tabId, fetch, browser, known) {
  const tab = await browser.tabs.get(tabId).catch(() => null);
  if (/^https:\/\/accounts\.google\.com\//.test(tab?.url ?? "")) return null; // Google's screens are the candidate's
  const hosts = (await lockOf(applicationId, tabId, browser, known))?.allowedHosts;
  if (tab && (!hosts || onLockHosts(tab.url, hosts))) return tab;
  if (tab) return null; // off its hosts, still open: nothing typed, the next start reads again
  await send(fetch, browser, `/api/browser/locks/${applicationId}/failure`, { tab_id: tabId });
  return null;
}

// The files the attach actions name, by the path applAI serves each at (applai.apply.code_fill), as
// fillFields takes them; throws when one is not served.
async function filesOf(actions, fetch, browser) {
  const files = {};
  for (const path of new Set(actions.filter((a) => a.kind === "attach").map((a) => String(a.value)))) {
    const answer = await applaiFetch(fetch, browser, path);
    if (!answer.ok) throw new Error("file_not_served");
    const bytes = new Uint8Array(await answer.arrayBuffer());
    let binary = "";
    for (let at = 0; at < bytes.length; at += 0x8000) binary += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
    const disposition = answer.headers.get("Content-Disposition") ?? "";
    const encoded = disposition.match(/filename\*=utf-8''([^;]+)/i)?.[1];
    const name = encoded ? decodeURIComponent(encoded) : disposition.match(/filename="([^"]+)"/)?.[1] ?? `${path.split("/").pop()}.pdf`;
    files[path] = { name, type: (answer.headers.get("Content-Type") ?? "").split(";")[0].trim(), base64: btoa(binary) };
  }
  return files;
}

// The page's fields go to the form_filler: a field with no action of the plan is refused (422), one by one.
async function handOver(applicationId, tabId, count, fetch, browser) {
  for (let field = 0; field < count; field++) {
    await send(fetch, browser, `/api/browser/code-fills/${applicationId}/filled`, { tab_id: tabId, actions: [{ field, outcome: "not_held" }] });
  }
}

export async function codeFill(
  applicationId, tabId, fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep, known = lastLocks,
) {
  // The read of the page the last click turned, how often Workday kept it since, the reads waiting for the next page.
  let turned = null, refused = 0, waiting = 0;
  for (let asked = false; ; asked = true) {
    try {
      const tab = await tabOf(applicationId, tabId, fetch, browser, known);
      if (!tab) return;
      const [read] = await browser.scripting.executeScript({ target: { tabId }, func: readForm, args: [null, true, false] });
      const [sends] = await browser.scripting.executeScript({ target: { tabId }, func: showsSend });
      const google = () => browser.scripting.executeScript({ target: { tabId }, func: googleSignIn, args: [null, false] });
      const [signIn] = await google();
      const [href] = await browser.scripting.executeScript({ target: { tabId }, func: applyHref });
      const [file] = await browser.scripting.executeScript({ target: { tabId }, func: asksFile });
      if (!Array.isArray(read?.result)) return;
      const fields = read.result.map((field) => ({ ...field, unnamed: undefined })); // JSON drops it
      const seen = JSON.stringify(fields); // a page is its fields, as applAI stores it
      if (turned !== null) {
        if (seen === turned && waiting < LOADING) { // the next page may still load: not yet refused
          waiting++;
          await wait(WAIT_MS);
          continue;
        }
        [refused, turned, waiting] = [seen === turned ? refused + 1 : 0, null, 0];
      }
      if (refused === 2) { // the same page a third time: Workday refuses to turn it, the form_filler takes over
        await handOver(applicationId, tabId, read.result.length, fetch, browser);
        return;
      }
      const page = { tab_id: tabId, url: tab.url, fields, send: Boolean(sends?.result), google_sign_in: Boolean(signIn?.result) };
      if (read.result.some((field) => field.unnamed)) page.unnamed = true; // applAI waits for the labels
      if (typeof href?.result === "string") page.apply_href = href.result;
      if (file?.result === true) page.file_beside_sign_in = true; // an application form, not a sign-in page (ADR 0020)
      const posted = await send(fetch, browser, `/api/browser/code-fills/${applicationId}`, page);
      if (!posted?.ok) return; // unreachable or refused
      const { answer, actions = [], url } = await posted.json();
      // lock.js guards the tab before anything is typed; applAI locks it when it answers follow, or in a wait
      if (!asked || answer === "follow" || !(await lockOf(applicationId, tabId, browser, known))) await syncLocks(fetch, browser, known);
      // google, in a tab locked and on its hosts: applAI keeps the click, then it is made, once, and the
      // tab's next load reads again; the control gone before it, the next read decides. sign_in stops.
      if (answer === "google") {
        if (!(await lockOf(applicationId, tabId, browser, known)) || !(await tabOf(applicationId, tabId, fetch, browser, known))) return;
        const [shown] = await google();
        if (shown?.result === true) {
          const kept = await send(fetch, browser, `/api/browser/code-fills/${applicationId}/google`, { tab_id: tabId });
          if (kept?.ok) await browser.scripting.executeScript({ target: { tabId }, func: googleSignIn, args: [null, true] });
          return;
        }
      }
      if (answer === "wait" || answer === "google") {
        await wait(WAIT_MS);
        continue;
      }
      const hosts = ["fill", "turn", "follow"].includes(answer) && (await lockOf(applicationId, tabId, browser, known))?.allowedHosts;
      if (!hosts || !(await tabOf(applicationId, tabId, fetch, browser, known))) return;
      if (answer === "follow") { // the form's URL step, once: the tab goes there, nothing is clicked (ADR 0019)
        if (!onLockHosts(url, hosts)) return;
        await browser.tabs.update(tabId, { url });
        await wait(WAIT_MS); // a hash step fires no load: read again, once the page loaded
        await loaded({ id: tabId }, browser, wait);
        continue;
      }
      if (answer === "turn") {
        const [turn] = await browser.scripting.executeScript({ target: { tabId }, func: turnPage });
        if (turn?.result !== "clicked") { // no next control, or a send one: the page never saved, the form_filler takes over
          if (turn?.result) await handOver(applicationId, tabId, read.result.length, fetch, browser);
          return;
        }
        turned = seen;
        await wait(WAIT_MS); // the next page loads
        continue;
      }
      const files = await filesOf(actions, fetch, browser);
      const [filled] = await browser.scripting.executeScript({ target: { tabId }, func: fillFields, args: [null, actions, files] });
      if (!Array.isArray(filled?.result)) return;
      // with each action's label: one answered before the plan added blocks, posted after it, applAI drops
      const report = { tab_id: tabId, actions: filled.result.map(({ field, result }, i) => ({ field, label: actions[i].label, outcome: result })) };
      if (!(await send(fetch, browser, `/api/browser/code-fills/${applicationId}/filled`, report))?.ok) return;
    } catch {
      return; // a page Chrome does not script, a file not served: the next start reads again
    }
  }
}

// The side panel's « Joindre ici » (panel.js): the file of slot, under its name, in the page's file
// field at index (its label as the panel read it), with nothing posted and nothing clicked. Only in
// this application's copilot tab, on its hosts, no agent working in it, no loop typing in it, not lifted;
// reads mode does not refuse it, the candidate's turn being when it is wanted. Gives "attached",
// "refused", "file_not_served" or "not_held" (the page no longer has that field there, or not the file).
export async function attachFile(applicationId, tabId, slot, index, label, fetch = globalThis.fetch, browser = globalThis.chrome, known = lastLocks) {
  const allowed = async () => {
    const entry = lockEntry((await lockedTabs(browser, known).catch(() => ({})))[String(tabId)]);
    const tab = await browser.tabs.get(tabId).catch(() => null);
    return entry?.copilot && entry.applicationId === applicationId && !entry.working && !entry.lifted && !running.has(tabId) &&
      tab && onLockHosts(tab.url, entry.allowedHosts);
  };
  if (!(await allowed())) return "refused";
  const action = { field: index, label, kind: "attach", value: `/api/applications/${applicationId}/files/${encodeURIComponent(slot)}` };
  let files;
  try {
    files = await filesOf([action], fetch, browser);
  } catch {
    return "file_not_served";
  }
  if (!(await allowed())) return "refused"; // a loop or an agent started during the fetch
  const [filled] = await browser.scripting.executeScript({ target: { tabId }, func: fillFields, args: [null, [action], files] }).catch(() => []);
  return filled?.result?.[0]?.result === "held" ? "attached" : "not_held";
}

// One loop per tab: a start while one runs is that loop.
export function startCodeFill(applicationId, tabId, ...env) {
  if (!running.has(tabId)) running.set(tabId, codeFill(applicationId, tabId, ...env).finally(() => running.delete(tabId)));
  return running.get(tabId);
}

// The loops of the copilot locks code may fill: the tab's (only) when it loads, else all of them.
export async function resumeCodeFills(only, fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep, known = lastLocks) {
  const tabs = await lockedTabs(browser, known).catch(() => ({}));
  return Promise.all(Object.entries(tabs).map(([id, raw]) => [Number(id), lockEntry(raw)])
    .filter(([tabId, entry]) => (only === null || tabId === only) && fillable(entry))
    .map(([tabId, entry]) => startCodeFill(entry.applicationId, tabId, fetch, browser, wait, known)));
}

// A web page's URL, the only kind a tab opens on.
function onWeb(url) {
  try {
    return ["http:", "https:"].includes(new URL(url).protocol);
  } catch {
    return false; // not a URL
  }
}

// Each tab applAI asks for (« Intéressé », #1045) opens in the background, in the « ApplAI » group;
// once loaded, it is posted as its application's copilot tab and its loop starts. A tab not loaded,
// or applAI refused or did not take, is closed: applAI lists its application again. Those asked for in
// front (fronts.js; or resumed in applAI, which lists them so) go first, and come to the front once posted: in
// their own tab when it is open, which stays on its page, else in the one that still shows their offer's page,
// else in a new one of their window. closed: those resumed whose new tab the candidate closed in this round.
// Gives the ids listed, each with whether it is in front, or null when applAI did not say.
async function openTabs(closed, fetch, browser, wait, known) {
  let asked;
  try {
    const answer = await applaiFetch(fetch, browser, "/api/browser/code-fills");
    asked = answer.ok ? await answer.json() : null;
  } catch {
    return null; // applAI unreachable: no tab opens
  }
  if (!Array.isArray(asked)) return null;
  const fronts = await frontsAsked(browser), first = (one) => one.front === true || fronts.has(one.application_id);
  asked.sort((a, b) => first(b) - first(a));
  for (const one of asked) {
    const id = one.application_id;
    if (Number.isInteger(id) && !closed.has(id)) await inTurn(id, () => openTab(one, closed, fetch, browser, wait, known));
  }
  return new Map(asked.map((one) => [one.application_id, one.front === true]));
}

// The offer's tab is posted once its form loaded, where the form's draw wait starts; not posted, it goes
// back to the offer for the next round. The application's own tab is posted as it is, and stays if refused;
// its loop starts once its lock is listed again, where code may fill: a filled form is left alone.
async function openTab({ application_id: applicationId, url, front: inFront, tab_id: tabId }, closed, fetch, browser, wait, known) {
  const resumed = inFront === true;
  let tab = null, offer = null;
  try {
    const front = await frontOf(applicationId, resumed, browser); // read now: « Postuler » may come during the round
    const own = resumed ? await itsTab(applicationId, tabId, browser, known) : null;
    if (own) {
      if (!(await send(fetch, browser, `/api/browser/code-fills/${applicationId}/tab`, { tab_id: tabId }))?.ok) return;
      opened.set(applicationId, tabId);
      await showTab(applicationId, browser, known, tabId);
      syncLocks(fetch, browser, known).then(() => resumeCodeFills(tabId, fetch, browser, wait, known)).catch(() => {});
      return;
    }
    if (!onWeb(url)) return;
    tab = offer = await offerTab(applicationId, fetch, browser);
    tab ??= await openIn(front?.windowId, { url, active: Boolean(front?.first) }, browser, Boolean(front));
    await groupTab(tab, browser);
    if (offer) await toForm(offer, url, browser);
    await loaded(tab, browser, wait); // a read of a page still loading would find no form
    if (offer && !(await showsForm(applicationId, offer, url, fetch, browser))) throw new Error("left");
    const posted = await send(fetch, browser, `/api/browser/code-fills/${applicationId}/tab`, { tab_id: tab.id });
    if (posted?.ok) {
      opened.set(applicationId, tab.id);
      startCodeFill(applicationId, tab.id, fetch, browser, wait, known);
      if (front) await showTab(applicationId, browser, known, resumed ? tab.id : undefined);
      return;
    }
  } catch { /* not opened, closed or left meanwhile, or not loaded */ }
  if (resumed && tab && !(await browser.tabs.get(tab.id).catch(() => null))) closed.add(applicationId);
  if (offer) await backToOffer(applicationId, offer, url, fetch, browser).catch(() => {});
  else if (tab) await browser.tabs.remove(tab.id).catch(() => {}); // the candidate closed it already
}

const shows = (tab) => tab.pendingUrl || tab.url;

// Its offer is kept for the panel and the extension's window, as at that window's click (popup.js).
async function toForm({ id, page, title, company }, url, browser) {
  await browser.storage.session.set({ [`copilot-tab:${id}`]: { url: page, card: { title, company }, title, company } }).catch(() => {});
  if (shows(await browser.tabs.get(id)) !== page) throw new Error("left"); // while applAI answered
  await browser.tabs.update(id, { url });
}

// Whether a page of the form's site is the form (its path, maybe under a locale, on its host, « www. » or not,
// or Greenhouse's new one) or a sign-in that comes back to it (/login?redirect=…). Two hosts of one ATS are two companies', and a link back to the
// form on any other page, another offer's say, does not count.
const SIGN_IN = /(^|[./])(log[-_]?in|sign[-_]?in|o?auth2?|authorize|sso|connexion|accounts?)(?=[./]|$)/i;
function namesForm(shown, url) {
  try {
    const at = new URL(shown), form = new URL(url), path = bare(form.pathname);
    if (!/^https?:$/.test(at.protocol) || siteOf(at.hostname) !== siteOf(form.hostname) || path === "/") return false;
    const pages = SIGN_IN.test(at.hostname + at.pathname) ? [...at.searchParams.values()].map((back) => new URL(back, at)) : [at];
    return pages.some(({ hostname, pathname, searchParams }) =>
      (hostname.replace(/^www\./, "") === form.hostname.replace(/^www\./, "") || [hostname, form.hostname].every((host) => siteOf(host) === "greenhouse.io")) &&
      bare(pathname).startsWith(path) && [...form.searchParams].every(([key, value]) => searchParams.get(key) === value));
  } catch {
    return false; // not a URL
  }
}

// A path without the locale a site may add first (/en-US/Careers/…, /fr/o/…), ended by one slash.
const bare = (path) => `${path.replace(/^\/[a-z]{2}(-[A-Z]{2})?(?=\/)/, "").replace(/\/$/, "")}/`;
const siteOf = (host) => host.split(".").slice(-2).join(".");

// Whether the tab shows the form it was taken to: its URL, or a redirect's, that names it or is on its host.
// With the form on the offer's own site (Easy Apply), applAI says whether another URL is still the offer's.
// Any other page may be one the candidate opened: not the form.
async function showsForm(applicationId, { id, page }, url, fetch, browser) {
  const now = async () => shows(await browser.tabs.get(id)), shown = await now();
  const { hostname } = new URL(url);
  if (shown === url || namesForm(shown, url)) return true;
  if (siteOf(hostname) !== siteOf(new URL(page).hostname)) return onLockHosts(shown, [hostname]);
  const still = await offerTab(applicationId, fetch, browser);
  return still !== null && still.page === await now(); // left while applAI answered
}

// Only while it still shows the form it was taken to: a page the candidate opened stays.
async function backToOffer(applicationId, offer, url, fetch, browser) {
  await browser.storage.session.remove(`copilot-tab:${offer.id}`);
  if (await showsForm(applicationId, offer, url, fetch, browser)) await browser.tabs.update(offer.id, { url: offer.page });
}

// One round of openings at a time: an alarm and a wake together open one tab per application, and
// a call while a round runs runs one more once it ends, so an application listed meanwhile opens.
let opening = null, again = false;
export function openAskedTabs(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep, known = lastLocks) {
  if (opening) {
    again = true;
    return opening;
  }
  opening = (async () => {
    const closed = new Set();
    do {
      again = false;
      const listed = await openTabs(closed, fetch, browser, wait, known);
      await showFronts(listed, fetch, browser, known).catch(() => {}); // Chrome's storage: the next round tries again
    } while (again);
  })().finally(() => { opening = null; });
  return opening;
}

if (globalThis.chrome?.alarms) {
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name !== READ) return;
    resumeCodeFills(null);
    openAskedTabs();
  });
  chrome.tabs.onUpdated.addListener((tabId, info) => { if (info?.status === "complete") resumeCodeFills(tabId); });
  // popup.js's message after the click, or panel.js's after a rewrite: from this extension's window
  // or side panel, never from a tab's script.
  // The wake of applAI's page (wake.js), a message with that type and nothing else, from its origin.
  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (message?.type === WAKE && Object.keys(message).join() === "type" && sender?.url) {
      if (new URL(sender.url).origin === new URL(APPLAI).origin) openAskedTabs();
      return;
    }
    if (![START, ATTACH].includes(message?.type) || sender?.id !== chrome.runtime.id || sender.tab) return;
    if (!["popup.html", "panel.html"].some((page) => sender.url === chrome.runtime.getURL(page))) return;
    const { applicationId, tabId } = message;
    if (message.type === ATTACH) { // panel.js's « Joindre ici »: answered once the page has the file, or why not
      if (sender.url !== chrome.runtime.getURL("panel.html") || ![applicationId, tabId, message.index].every(Number.isInteger)) return;
      attachFile(applicationId, tabId, String(message.slot), message.index, String(message.label)).then(sendResponse, () => sendResponse("not_held"));
      return true;
    }
    if (Number.isInteger(applicationId) && Number.isInteger(tabId)) startCodeFill(applicationId, tabId);
  });
}
