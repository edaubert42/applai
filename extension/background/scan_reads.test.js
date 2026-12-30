// readMatches, readGlassdoor and readAtsSearch: what applAI asks for during a scan, read with the browser's session
// in an inactive tab; run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { matchesDrawn, readHtml } from "../forms.js";
import manifest from "../manifest.json" with { type: "json" };
import { APPLAI } from "./connection.js";
import { ASKED, chromeWith, plain, SENT } from "./fakes.test.js";
import { readAtsSearch, readGlassdoor, readMatches } from "./scan_reads.js";

const MATCHES = "https://www.welcometothejungle.com/fr/jobs-matches";
const MATCHES_URL = `${APPLAI}/api/browser/wttj-matches`;

// applAI asks for the matches with url, and answers each page posted with newOffers(page) new offers.
async function readMatchesWith(newOffers, { url = `${MATCHES}?page=1`, status, next = (n) => `${MATCHES}?page=${n + 1}` } = {}) {
  const calls = [];
  const chrome = chromeWith(calls, { status });
  chrome.scripting.executeScript = async ({ target, func }) => {
    if (func === matchesDrawn) return [{ result: true }];
    return func === readHtml ? calls.push(["run", target]) && [{ result: "<html>matches</html>" }] : [];
  };
  const fetch = async (address, init) => {
    calls.push([address, init]);
    if (!init?.method) return Response.json({ url });
    const { page } = JSON.parse(init.body);
    return Response.json({ new_offers: newOffers(page), next_page: next(page) });
  };
  await readMatches(fetch, chrome, async () => {});
  return plain(calls);
}

const opened = (calls) => calls.filter(([kind]) => kind === "open").map(([, { url }]) => url);

test("WTTJ's matches are read page after page in an inactive tab, 20 pages at most", async () => {
  const calls = await readMatchesWith(() => 10, { next: (n) => (n < 30 ? `${MATCHES}?page=${n + 1}` : null) });

  assert.deepEqual(calls.slice(0, 5), [
    [MATCHES_URL, ASKED],
    ["open", { url: `${MATCHES}?page=1`, active: false }],
    ["run", { tabId: 3 }],
    ["close", 3],
    [MATCHES_URL, { ...SENT, body: JSON.stringify({ page: 1, url: `${MATCHES}?page=1`, html: "<html>matches</html>" }) }],
  ]);
  assert.equal(opened(calls).length, 20);
  assert.equal(opened(calls).at(-1), `${MATCHES}?page=20`);
});

test("the matches go on past a page with no new offer, and stop with no next page", async () => {
  const next = (n) => (n < 3 ? `${MATCHES}?page=${n + 1}` : null);
  assert.deepEqual(opened(await readMatchesWith(() => 0, { next })), [1, 2, 3].map((n) => `${MATCHES}?page=${n}`));
  assert.deepEqual(opened(await readMatchesWith(() => 10, { next: () => null })), [`${MATCHES}?page=1`]);
});

test("a matches page that does not load is reported, and none is read after it, nor any off WTTJ", async () => {
  assert.deepEqual((await readMatchesWith(() => 10, { status: "loading" })).slice(-2), [
    ["close", 3],
    [`${MATCHES_URL}/failure`, { ...SENT, body: JSON.stringify({}) }],
  ]);
  assert.deepEqual(await readMatchesWith(() => 10, { url: null }), [[MATCHES_URL, ASKED]]);
  assert.deepEqual(await readMatchesWith(() => 10, { url: "https://www.google.com/search?q=x" }), [[MATCHES_URL, ASKED]]);
});

// The page shows a card, or the signed-out landing, from its drawnAt-th check on (never: null); each wait is kept.
async function readMatchesDrawnAt(drawnAt) {
  const calls = [], waits = [];
  let checks = 0;
  const chrome = chromeWith(calls);
  chrome.scripting.executeScript = async ({ func }) => {
    if (func === matchesDrawn) return [{ result: drawnAt !== null && ++checks >= drawnAt }];
    return func === readHtml ? [{ result: checks >= drawnAt && drawnAt !== null ? "<html>cards</html>" : "<html>blank</html>" }] : [];
  };
  const fetch = async (address, init) => {
    calls.push([address, init]);
    return init?.method ? Response.json({ new_offers: 0, next_page: null }) : Response.json({ url: `${MATCHES}?page=1` });
  };
  await readMatches(fetch, chrome, async (ms) => waits.push(ms));
  const posted = calls.find(([address, init]) => address === MATCHES_URL && init?.method);
  return { body: JSON.parse(posted[1].body), waits };
}

test("a matches page is read once a card is drawn, checking every second", async () => {
  const { body, waits } = await readMatchesDrawnAt(3);
  assert.equal(body.html, "<html>cards</html>");
  assert.equal(waits.filter((ms) => ms === 1000).length, 2);
});

test("a matches page that never shows a card is posted after 15 s of checks, as it is", async () => {
  const { body, waits } = await readMatchesDrawnAt(null);
  assert.equal(body.html, "<html>blank</html>");
  assert.equal(waits.filter((ms) => ms === 1000).length, 15);
});

test("matchesDrawn sees a card or the signed-out landing, nothing else", () => {
  const page = (cards, text) => ({
    querySelector: (selector) => (selector === '[data-testid^="job-card-"]' && cards ? {} : null),
    body: { innerText: text },
  });
  assert.equal(matchesDrawn(page(true, "Vos offres")), true);
  assert.equal(matchesDrawn(page(false, "Parlez-nous de vous")), true);
  assert.equal(matchesDrawn(page(false, "Chargement")), false);
});

const GLASSDOOR = `${APPLAI}/api/browser/glassdoor`;
const SEARCH = "https://www.glassdoor.fr/Search/results.htm?keyword=";

// applAI asks for the companies in order, and answers each page posted with the next one and, when
// logo is given, that logo for the company posted; image answers the logo's fetch.
async function readGlassdoorWith(companies, { status, logo, image } = {}) {
  const calls = [];
  const chrome = chromeWith(calls, { status });
  chrome.scripting.executeScript = async ({ target, func }) =>
    func === readHtml ? calls.push(["run", target]) && [{ result: "<html>results</html>" }] : [];
  const next = (posted) => {
    const company = companies.shift() ?? null;
    const named = posted && logo ? { company: posted.company, url: logo } : null;
    return Response.json({ company, url: company && SEARCH + company, logo: named });
  };
  const fetch = async (address, init) => {
    calls.push([address, init]);
    if (address === `${GLASSDOOR}/logo`) return new Response(null, { status: 204 });
    if (!address.startsWith(APPLAI)) return image();
    return next(init?.body && JSON.parse(init.body));
  };
  await readGlassdoor(fetch, chrome, async () => {});
  return plain(calls);
}

test("each company applAI asks for is read in an inactive tab, and its page is posted", async () => {
  const calls = await readGlassdoorWith(["Acme", "Brume"]);

  assert.deepEqual(calls.slice(0, 5), [
    [GLASSDOOR, ASKED],
    ["open", { url: `${SEARCH}Acme`, active: false }],
    ["run", { tabId: 3 }],
    ["close", 3],
    [GLASSDOOR, { ...SENT, body: JSON.stringify({ company: "Acme", html: "<html>results</html>" }) }],
  ]);
  assert.deepEqual(opened(calls), [`${SEARCH}Acme`, `${SEARCH}Brume`]);
});

test("a Glassdoor tab that does not load is reported, and the page after it is the one applAI gives", async () => {
  const calls = await readGlassdoorWith(["Acme"], { status: "loading" });

  assert.deepEqual(calls.slice(-2), [
    ["close", 3],
    [GLASSDOOR, { ...SENT, body: JSON.stringify({ company: "Acme" }) }],
  ]);
});

test("a search off Glassdoor is never opened, and applAI not running reads nothing", async () => {
  const calls = [];
  const chrome = chromeWith(calls);
  const elsewhere = async () => Response.json({ company: "Acme", url: "https://www.google.com/search?q=Acme" });
  await readGlassdoor(elsewhere, chrome, async () => {});
  await readGlassdoor(async () => { throw new Error("down"); }, chrome, async () => {});

  assert.deepEqual(opened(plain(calls)), []);
});

test("no more than 20 Glassdoor pages are read in a round, whatever applAI answers", async () => {
  const calls = await readGlassdoorWith(Array.from({ length: 30 }, (_, n) => `Société${n}`));

  assert.equal(opened(calls).length, 20);
});

const MEDIA = "https://media.glassdoor.com/sqls/100/acme-squarelogo-1700000000000.png";
const PNG = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);

test("a logo applAI names is fetched with the browser's session, and its bytes are posted", async () => {
  const image = () => new Response(PNG, { headers: { "Content-Type": "image/png; charset=binary" } });
  const calls = await readGlassdoorWith(["Acme", "Brume"], { logo: MEDIA, image });

  const logo = JSON.stringify({ company: "Acme", type: "image/png", data: "iVBORw0KGgo=" });
  assert.deepEqual(calls.slice(4, 7), [
    [GLASSDOOR, { ...SENT, body: JSON.stringify({ company: "Acme", html: "<html>results</html>" }) }],
    [MEDIA, { credentials: "include" }],
    [`${GLASSDOOR}/logo`, { ...SENT, body: logo }],
  ]);
  assert.deepEqual(opened(calls), [`${SEARCH}Acme`, `${SEARCH}Brume`]); // the round goes on
});

test("a logo that fails or is off Glassdoor's media is never posted, and the round goes on", async () => {
  const failing = [ // [logo, its fetch, whether it is fetched]
    [MEDIA, () => new Response("Forbidden", { status: 403 }), true],
    [MEDIA, () => { throw new TypeError("Failed to fetch"); }, true],
    ["https://media.glassdoor.com.example.org/acme.png", () => new Response(PNG), false],
    ["http://media.glassdoor.com/acme.png", () => new Response(PNG), false],
  ];
  for (const [logo, image, fetched] of failing) {
    const calls = await readGlassdoorWith(["Acme", "Brume"], { logo, image });

    assert.equal(calls.some(([url]) => url === logo), fetched, logo);
    assert.ok(!calls.some(([url]) => url === `${GLASSDOOR}/logo`), logo);
    assert.deepEqual(opened(calls), [`${SEARCH}Acme`, `${SEARCH}Brume`]);
  }
});

test("the extension may read Glassdoor and its logos, and nothing else is new in its manifest", () => {
  assert.ok(manifest.host_permissions.includes("https://*.glassdoor.fr/*"));
  assert.ok(manifest.host_permissions.includes("https://media.glassdoor.com/*"));
  assert.deepEqual(manifest.permissions, ["alarms", "contextMenus", "notifications", "scripting", "sidePanel", "storage", "tabGroups"]);
});

const ATS_SEARCH = `${APPLAI}/api/browser/ats-search`;
const GOOGLE_SEARCH = "https://www.google.com/search?hl=fr&q=";

// applAI gives the searches in order, and answers each page posted with the next one; each wait is logged.
async function readAtsSearchWith(queries, { status, url = (query) => GOOGLE_SEARCH + encodeURIComponent(query) } = {}) {
  const calls = [];
  const chrome = chromeWith(calls, { status });
  chrome.scripting.executeScript = async ({ target, func }) =>
    func === readHtml ? calls.push(["run", target]) && [{ result: "<html>results</html>" }] : [];
  const fetch = async (address, init) => {
    calls.push([address, init]);
    const query = queries.shift() ?? null;
    return Response.json({ query, url: query && url(query) });
  };
  await readAtsSearch(fetch, chrome, async (ms) => { calls.push(["wait", ms]); });
  return plain(calls);
}

test("each search applAI gives is read in a tab of its group, posted, 5 s at least before the next, until none", async () => {
  const calls = await readAtsSearchWith(["site:jobs.lever.co (\"Data engineer\") (Lyon)", "site:recruitee.com (\"Data engineer\") (Lyon)"]);
  const first = `${GOOGLE_SEARCH}${encodeURIComponent("site:jobs.lever.co (\"Data engineer\") (Lyon)")}`;

  assert.deepEqual(calls.filter(([kind]) => kind !== "wait").slice(0, 5), [
    [ATS_SEARCH, ASKED],
    ["open", { url: first, active: false }],
    ["run", { tabId: 3 }],
    ["close", 3],
    [ATS_SEARCH, { ...SENT, body: JSON.stringify({ query: "site:jobs.lever.co (\"Data engineer\") (Lyon)", html: "<html>results</html>" }) }],
  ]);
  assert.ok(calls.log.some(([kind, , ids]) => kind === "group" && ids.includes(3)));
  const posted = calls.findIndex(([address, init]) => address === ATS_SEARCH && init.method === "POST");
  const next = calls.findIndex(([kind], at) => kind === "open" && at > posted);
  const waits = calls.slice(posted, next).filter(([kind]) => kind === "wait").map(([, ms]) => ms);
  assert.equal(waits.length, 1);
  assert.ok(waits[0] >= 5000 && waits[0] <= 10_000, `waited ${waits[0]} ms`);
  assert.equal(opened(calls).length, 2); // the answer to the second post gives none
  assert.deepEqual(calls.at(-1)[0], ATS_SEARCH);
});

test("a search tab that does not load is posted with no HTML", async () => {
  const calls = await readAtsSearchWith(["site:taleez.com (\"Data engineer\") (Lyon)"], { status: "loading" });

  assert.deepEqual(calls.at(-1), [ATS_SEARCH, { ...SENT, body: JSON.stringify({ query: "site:taleez.com (\"Data engineer\") (Lyon)" }) }]);
});

test("an eFinancialCareers search is read as a Google one, 10 s at least after the page before, as its robots.txt asks", async () => {
  const [ia, agents] = ["IA", "agents"].map((words) => `https://www.efinancialcareers.fr/jobs/${words}/in-Paris?pageSize=100`);
  const calls = await readAtsSearchWith([ia, agents], { url: (query) => query });

  assert.deepEqual(opened(calls), [ia, agents]);
  assert.deepEqual(calls.at(-1), [ATS_SEARCH, { ...SENT, body: JSON.stringify({ query: agents, html: "<html>results</html>" }) }]);
  const waits = calls.filter(([kind, ms]) => kind === "wait" && ms >= 5000).map(([, ms]) => ms);
  assert.equal(waits.length, 1);
  assert.ok(waits[0] >= 10_000 && waits[0] <= 15_000, `waited ${waits[0]} ms`);
  assert.ok(manifest.host_permissions.includes("https://*.efinancialcareers.fr/*"));
});

test("a search off Google and eFinancialCareers is never opened, and applAI not running reads nothing", async () => {
  const off = await readAtsSearchWith(["x"], { url: () => "https://www.example.org/search?q=x" });
  const calls = [];
  await readAtsSearch(async () => { throw new Error("down"); }, chromeWith(calls), async () => {});

  assert.deepEqual(opened(off), []);
  assert.deepEqual(opened(plain(calls)), []);
});
