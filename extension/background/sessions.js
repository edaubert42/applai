// Whether Chrome is signed in to the offer sites applAI names (src/applai/chrome/site_sessions.py): a page that needs
// a session goes to the sign-in page when there is none. It types and clicks nothing there.
import { applaiFetch, send } from "./connection.js";
import { addressOf, inTab, onHosts } from "./reads.js";
import { sleep } from "./tabs.js";

// It serves a fetch and redirects it. The others refuse one, or may redirect by their script: read in an inactive tab.
const FETCHED = ["https://*.jobteaser.com/*"];
const ANSWERED_WITHIN_MS = 30_000;
const SETTLED_WITHIN_MS = 15_000; // a script's redirect, or a challenge Chrome passes

// Check each site applAI lists, and post the address its page ended on, never the page. An address that is neither
// the page asked nor the sign-in page may name the account: it is a failure, as an error or no answer in time is.
export async function checkSessions(fetch = globalThis.fetch, browser = globalThis.chrome, wait = sleep) {
  let sites;
  try {
    const asked = await applaiFetch(fetch, browser, "/api/browser/sessions");
    if (!asked.ok) return;
    sites = await asked.json();
  } catch {
    return; // applAI is not running
  }
  for (const { site, url, sign_in } of sites) {
    const started = Date.now(); // of two checks that overlap, applAI keeps the later one
    let at = null;
    try {
      if (onHosts(url, FETCHED)) {
        const page = await fetch(url, { credentials: "include", signal: AbortSignal.timeout(ANSWERED_WITHIN_MS) });
        if (page.ok) at = addressOf(page.url);
      } else at = await inTab(url, browser, wait, (tab) => settled(tab, sign_in, browser, wait));
    } catch { /* not answered, or not loaded */ }
    await send(fetch, browser, "/api/browser/sessions", { site, started, ...([url, sign_in].includes(at) ? { url: at } : {}) });
  }
}

// The address a tab ends on: its sign-in page as soon as it shows, else the one it shows at the end.
async function settled(tab, signIn, browser, wait) {
  let at = null;
  for (let waited = 0; waited < SETTLED_WITHIN_MS && at !== signIn; waited += 1000) {
    await wait(1000);
    const [read] = await browser.scripting.executeScript({ target: { tabId: tab.id }, func: pageAddress }).catch(() => []); // between two pages
    at = read?.result ?? null;
  }
  return at;
}

// Runs in the page: its address without its query, unless the site answered it with an error or a captcha (HTTP 403,
// 405 or 202, at the address asked).
export function pageAddress(at = location, timings = performance) {
  const answered = timings.getEntriesByType("navigation")[0]?.responseStatus;
  return answered === 200 ? at.origin + at.pathname.replace(/\/$/, "") : null;
}
