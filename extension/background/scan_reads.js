// What applAI asks for during a scan (src/applai/pipeline/scan_reads.py): WTTJ's matches, Glassdoor's ratings
// and logos, the searches on Google (ATS hosts) and eFinancialCareers. Each is read in an inactive tab, with the
// candidate's session.
import { matchesDrawn, readHtml } from "../forms.js";
import { applaiFetch, send } from "./connection.js";
import { htmlOf, inTab, onHosts } from "./reads.js";
import { sleep } from "./tabs.js";

const DRAWN_WITHIN_MS = 15_000; // WTTJ's matches page, then its HTML is read as it is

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

// During a scan, applAI gives the search it wants read: a Google site: one on an ATS (applai.watch.ats_search)
// or an eFinancialCareers one (applai.watch.page.efinancialcareers); its first page is read in an inactive
// tab, with the candidate's session, and its HTML posted (no HTML: the tab did not load). applAI answers the next search, or none: once a page was blocked, or
// enough were read in this scan. 5 to 10 s pass between two searches, 5 s more before one of
// eFinancialCareers (its robots.txt asks for 10); MAX_SEARCHES only bounds this round.
const MAX_SEARCHES = 15;
const EFINANCIALCAREERS = "https://*.efinancialcareers.fr/*"; // as the manifest's host permission
export async function readAtsSearch(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let asked;
  try {
    const answer = await applaiFetch(fetch, browser, "/api/browser/ats-search");
    if (!answer.ok) return;
    asked = await answer.json();
  } catch {
    return; // applAI is not running
  }
  for (let read = 0; read < MAX_SEARCHES && asked?.query && onHosts(asked.url, ["https://*.www.google.com/*", EFINANCIALCAREERS]); read++) {
    if (read) await wait((onHosts(asked.url, [EFINANCIALCAREERS]) ? 10_000 : 5000) + Math.random() * 5000);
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
