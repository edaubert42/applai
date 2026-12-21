// The offer pages the worker reads with the candidate's session, fetched or in an inactive tab; a host off
// the manifest's, or a page that left the offer, is refused. background.js's scan reads use inTab and onHosts.
import { readHtml } from "../forms.js";
import { applaiFetch, send } from "./connection.js";
import { framed, groupTab, loaded, sleep } from "./tabs.js";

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
export async function inTab(url, browser, wait, work) {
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

// Google's script draws the jobs after the page loads.
export async function htmlOf(tab, browser, wait) {
  await wait(2000);
  const [read] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: readHtml });
  return read?.result ?? "";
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
