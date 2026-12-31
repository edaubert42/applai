// The offer pages the worker reads with the candidate's session, fetched or in an inactive tab; a host off
// the manifest's (unless applAI flags the page in_tab), or a page that left the offer, is refused.
// background.js's scan reads use inTab and onHosts.
import { readHtml } from "../forms.js";
import { applaiFetch, send } from "./connection.js";
import { framed, groupTab, loaded, sleep } from "./tabs.js";

// Ask applAI for the pages to read, fetch each with the browser's cookies, send back its HTML.
// JobTeaser's, WTTJ's, Google's, Workday's, Workable's, HelloWork's and eFinancialCareers', as the manifest's host permissions, and LinkedIn's offers already read once, which applAI asks for once a day to see if they closed.
// Google, Workday, Workable, HelloWork and eFinancialCareers draw their pages with JavaScript (a challenge for HelloWork's and eFinancialCareers', a refusal for Workday's): read in an inactive tab instead.
// A page applAI flags in_tab, on any https host, answered applAI 403 (a bot filter that serves Chrome, after its
// challenge): read in an inactive tab too, and a failure when the tab ends off the offer (a sign-in, another host).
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
  for (const { offer_id, url, in_tab } of pages) {
    if (!onAllowedHost(url) && !(in_tab === true && onHttps(url))) continue;
    let path = "", body;
    try {
      if (in_tab === true) {
        body = { html: await inTab(url, browser, wait, (tab) => offerHtmlOf(tab, url, browser, wait), onHttps) };
      } else if (drawnByScript(url)) {
        body = { html: await inTab(url, browser, wait, (tab) => htmlOf(tab, browser, wait)) };
      } else {
        const started = Date.now();
        const page = await fetch(url, { credentials: "include" });
        await tellLinkedIn(page, url, started, fetch, browser);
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
        const started = Date.now();
        const page = await fetch(url, { credentials: "include" });
        await tellLinkedIn(page, url, started, fetch, browser);
        if (page.ok && !leftTheOffer(page, url)) body = { html: await page.text() };
        else [path, body] = ["/failure", page.ok ? {} : { status: page.status }];
      }
    } catch {
      [path, body] = ["/failure", {}]; // not fetched
    }
    await send(fetch, browser, `/api/browser/apply-links/${application_id}${path}`, body);
  }
}

// LinkedIn gets no check of its own (sessions.js): a page read there says Chrome is signed in, one that landed on
// its sign-in page that it is not. Any other end, its public site for a visitor included, says nothing.
const LINKEDIN_SIGN_IN = /^https:\/\/www\.linkedin\.com\/(login(\/[a-z]{2})?|uas\/login|authwall)\/?([?#]|$)/;
async function tellLinkedIn(page, url, started, fetch, browser) {
  const left = leftTheOffer(page, url);
  if (!page.ok || !onHosts(url, ["https://*.linkedin.com/*"]) || (left && !LINKEDIN_SIGN_IN.test(page.url))) return;
  await send(fetch, browser, "/api/browser/sessions", { site: "alert_linkedin", started, url: addressOf(left ? page.url : url) });
}

// A page's address without its query.
export function addressOf(url) {
  const { origin, pathname } = new URL(url);
  return origin + pathname.replace(/\/$/, "");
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

// Open url in an inactive applAI tab, run work there once it has loaded, then close the tab. allowed: on the
// manifest's explicit hosts, unless the caller says otherwise.
export async function inTab(url, browser, wait, work, allowed = (u) => onHosts(u, browser.runtime.getManifest().host_permissions)) {
  if (!allowed(url)) throw new Error("not_allowed");
  const tab = await browser.tabs.create({ url, active: false });
  try {
    await groupTab(tab, browser);
    await loaded(tab, browser, wait);
    return await framed(tab, browser, () => work(tab));
  } finally {
    await browser.tabs.remove(tab.id).catch(() => {}); // the candidate closed it already
  }
}

// Google's script draws the jobs after the page loads.
export async function htmlOf(tab, browser, wait) {
  await wait(2000);
  const [read] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: readHtml });
  return read?.result ?? "";
}

// The HTML of an offer's tab, read as htmlOf does, unless the tab ended off the offer (leftTheOffer): then it throws.
async function offerHtmlOf(tab, url, browser, wait) {
  const html = await htmlOf(tab, browser, wait);
  const { url: at } = await browser.tabs.get(tab.id);
  if (leftTheOffer({ redirected: true, url: at }, url)) throw new Error("left_the_offer");
  return html;
}

function onHttps(url) {
  try {
    return new URL(url).protocol === "https:";
  } catch {
    return false; // not a URL
  }
}

// Whether url is https on a host of the manifest's "https://*.host/*" patterns.
export function onHosts(url, patterns) {
  try {
    const { protocol, hostname } = new URL(url);
    const hosts = patterns.map((pattern) => pattern.match(/^https:\/\/\*\.([^/]+)\/\*$/)?.[1]);
    return protocol === "https:" && hosts.some((host) => host && `.${hostname}`.endsWith(`.${host}`));
  } catch {
    return false; // not a URL
  }
}

const HOSTS = [".jobteaser.com", ".welcometothejungle.com", ".google.com", ".google.fr", ".myworkdayjobs.com", ".workable.com", ".hellowork.com", ".efinancialcareers.fr", ".efinancialcareers.com", ".linkedin.com"]; // LinkedIn: to see if an offer closed
const GOOGLE = ["https://*.google.com/*", "https://*.google.fr/*"];
const onGoogle = (url) => onHosts(url, GOOGLE);
const drawnByScript = (url) => onHosts(url, [...GOOGLE, "https://*.myworkdayjobs.com/*", "https://*.workable.com/*", "https://*.hellowork.com/*", "https://*.efinancialcareers.fr/*", "https://*.efinancialcareers.com/*"]);

function onAllowedHost(url) {
  try {
    const { protocol, hostname } = new URL(url);
    return protocol === "https:" && HOSTS.some((host) => `.${hostname}`.endsWith(host));
  } catch {
    return false; // not a URL
  }
}
