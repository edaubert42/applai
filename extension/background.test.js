// The extension's loop with fetch mocked, run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { APPLAI, copilotFields, copilotSaved, copilotSend, flushCopilotSends, readApplyPages, readAtsSearch, readGlassdoor, readMatches, readPages, reportTabs, saveEdits, sendForms, syncLocks, tabLeft, unlockPage } from "./background.js";
import { matchesDrawn, readForm, readHtml } from "./forms.js";
import manifest from "./manifest.json" with { type: "json" };
import { hideOverlay, showOverlay } from "./overlay.js";
import { isConfirmed, submitForm } from "./send.js";

const OFFER = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/4521-data-engineer";

async function readWith(pages, status = 200) {
  const calls = [];
  await readPages(async (url, options) => {
    calls.push([url, options]);
    if (url === `${APPLAI}/api/browser/pages`) return Response.json(pages);
    return new Response(url.startsWith(APPLAI) ? null : `<html>${url}</html>`, { status });
  });
  return calls;
}

test("it reports a page that fails to applAI, which asks for it again after the next scan", async () => {
  const report = { method: "POST", headers: { "Content-Type": "application/json" } };

  assert.deepEqual(await readWith([{ offer_id: 7, url: OFFER }], 403), [
    [`${APPLAI}/api/browser/pages`, {}],
    [OFFER, { credentials: "include" }],
    [`${APPLAI}/api/browser/pages/7/failure`, { ...report, body: JSON.stringify({ status: 403 }) }],
  ]);
});

test("it asks applAI, fetches each page with the browser's session, and posts its HTML", async () => {
  const html = JSON.stringify({ html: `<html>${OFFER}</html>` });
  const headers = { "Content-Type": "application/json" };

  assert.deepEqual(await readWith([{ offer_id: 7, url: OFFER }]), [
    [`${APPLAI}/api/browser/pages`, {}],
    [OFFER, { credentials: "include" }],
    [`${APPLAI}/api/browser/pages/7`, { method: "POST", headers, body: html }],
  ]);
});

test("it fetches a Welcome to the Jungle offer's page with the browser's session, and posts its HTML", async () => {
  const wttj = "https://www.welcometothejungle.com/fr/companies/givre-energie/jobs/data-engineer_paris";
  const calls = await readWith([{ offer_id: 9, url: wttj }]);

  assert.deepEqual(calls.map(([url]) => url), [`${APPLAI}/api/browser/pages`, wttj, `${APPLAI}/api/browser/pages/9`]);
});

const LINKEDIN = "https://www.linkedin.com/jobs/view/4100000000";

test("it reads the waiting offers of LinkedIn as well as JobTeaser's, never another site's", async () => {
  const headers = { "Content-Type": "application/json" };
  const listed = [
    { offer_id: 7, url: OFFER },
    { offer_id: 8, url: LINKEDIN },
    { offer_id: 9, url: "https://linkedin.com.evil.example.org/jobs/view/1" },
    { offer_id: 10, url: "http://www.linkedin.com/jobs/view/1" },
  ];

  assert.deepEqual(await readWith(listed), [
    [`${APPLAI}/api/browser/pages`, {}],
    [OFFER, { credentials: "include" }],
    [`${APPLAI}/api/browser/pages/7`, { method: "POST", headers, body: JSON.stringify({ html: `<html>${OFFER}</html>` }) }],
    [LINKEDIN, { credentials: "include" }],
    [`${APPLAI}/api/browser/pages/8`, { method: "POST", headers, body: JSON.stringify({ html: `<html>${LINKEDIN}</html>` }) }],
  ]);
});

// readApplyPages with a LinkedIn page asked for; answer(url) is the page's fetch, or throws.
async function readApplyWith(answer, listed = [{ application_id: 3, url: LINKEDIN }]) {
  const calls = [];
  await readApplyPages(async (url, options) => {
    calls.push([url, options]);
    if (url === `${APPLAI}/api/browser/apply-links`) return Response.json(listed);
    return url.startsWith(APPLAI) ? new Response(null, { status: 204 }) : answer(url);
  });
  return calls;
}

test("it fetches a LinkedIn job page once with the browser's session and posts its HTML, no click", async () => {
  const headers = { "Content-Type": "application/json" };

  assert.deepEqual(await readApplyWith(() => new Response("<html>offer</html>")), [
    [`${APPLAI}/api/browser/apply-links`, {}],
    [LINKEDIN, { credentials: "include" }],
    [`${APPLAI}/api/browser/apply-links/3`, { method: "POST", headers, body: JSON.stringify({ html: "<html>offer</html>" }) }],
  ]);
});

test("a LinkedIn page that fails, or that sends the session to its sign-in, is reported, never read", async () => {
  const failure = (body) => [`${APPLAI}/api/browser/apply-links/3/failure`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }];
  const signIn = () => ({ ok: true, status: 200, redirected: true, url: "https://www.linkedin.com/login", text: async () => "<html>Connexion</html>" });

  assert.deepEqual((await readApplyWith(() => new Response(null, { status: 429 }))).at(-1), failure({ status: 429 }));
  assert.deepEqual((await readApplyWith(signIn)).at(-1), failure({}));
  assert.deepEqual((await readApplyWith(() => { throw new Error("offline"); })).at(-1), failure({}));
});

test("it fetches no page applAI lists outside LinkedIn, JobTeaser and Welcome to the Jungle", async () => {
  const other = [
    { application_id: 3, url: "https://evil.example.org/jobs/1" },
    { application_id: 4, url: "http://www.linkedin.com/jobs/view/1" },
    { application_id: 5, url: "http://ecole-des-tilleuls.jobteaser.com/fr/job-offers/1" },
    { application_id: 6, url: "https://jobteaser.com.evil.example.org/fr/job-offers/1" },
    { application_id: 7, url: "https://welcometothejungle.com.evil.example.org/fr/companies/a/jobs/b" },
  ];

  assert.deepEqual(await readApplyWith(() => new Response("x"), other), [[`${APPLAI}/api/browser/apply-links`, {}]]);
});

test("it fetches a Welcome to the Jungle job page once with the browser's session", async () => {
  const headers = { "Content-Type": "application/json" };
  const job = "https://www.welcometothejungle.com/fr/companies/acme-robotique/jobs/data-engineer_paris";

  assert.deepEqual(await readApplyWith(() => new Response("<html>offer</html>"), [{ application_id: 3, url: job }]), [
    [`${APPLAI}/api/browser/apply-links`, {}],
    [job, { credentials: "include" }],
    [`${APPLAI}/api/browser/apply-links/3`, { method: "POST", headers, body: JSON.stringify({ html: "<html>offer</html>" }) }],
  ]);
});

test("it fetches a JobTeaser offer page once with the browser's session and reports its failure", async () => {
  const headers = { "Content-Type": "application/json" };
  const listed = [{ application_id: 3, url: OFFER }];

  assert.deepEqual(await readApplyWith(() => new Response("<html>offer</html>"), listed), [
    [`${APPLAI}/api/browser/apply-links`, {}],
    [OFFER, { credentials: "include" }],
    [`${APPLAI}/api/browser/apply-links/3`, { method: "POST", headers, body: JSON.stringify({ html: "<html>offer</html>" }) }],
  ]);
  assert.deepEqual((await readApplyWith(() => new Response(null, { status: 500 }), listed)).at(-1), [
    `${APPLAI}/api/browser/apply-links/3/failure`,
    { method: "POST", headers, body: JSON.stringify({ status: 500 }) },
  ]);
});

const SIGN_IN = "https://www.jobteaser.com/fr/users/sign_in";

// A fetch answering 200 with this final URL: a Response's url and redirected are read-only, so a plain object.
async function readRedirected(finalUrl, redirected = true, offer = OFFER) {
  const calls = [];
  await readPages(async (url, options) => {
    calls.push([url, options]);
    if (url === `${APPLAI}/api/browser/pages`) return Response.json([{ offer_id: 7, url: offer }]);
    if (url !== offer) return new Response(null, { status: 204 });
    return { ok: true, status: 200, redirected, url: finalUrl, text: async () => "<html>Connexion</html>" };
  });
  return calls;
}

test("a page redirected outside the offer's host or path is a failure, never its HTML", async () => {
  const report = { method: "POST", headers: { "Content-Type": "application/json" } };

  assert.deepEqual((await readRedirected(SIGN_IN)).slice(2), [
    [`${APPLAI}/api/browser/pages/7/failure`, { ...report, body: JSON.stringify({ status: 200 }) }],
  ]);
  const elsewhere = await readRedirected("https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/9-other");
  assert.equal(elsewhere[2][0], `${APPLAI}/api/browser/pages/7/failure`);
});

test("a page redirected to its own path with a slug added or cut is the offer's HTML", async () => {
  const slugged = await readRedirected(`${OFFER}-paris-stage`);
  assert.equal(slugged[2][0], `${APPLAI}/api/browser/pages/7`);
  const cut = await readRedirected(OFFER.replace(/-engineer$/, ""));
  assert.equal(cut[2][0], `${APPLAI}/api/browser/pages/7`);
  const home = await readRedirected("https://ecole-des-tilleuls.jobteaser.com/fr/");
  assert.equal(home[2][0], `${APPLAI}/api/browser/pages/7/failure`);
});

test("a redirect to a longer id, or from a root path to another page, is a failure", async () => {
  const shortId = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/45";
  const longer = await readRedirected(`${shortId}21-data-engineer`, true, shortId);
  assert.equal(longer[2][0], `${APPLAI}/api/browser/pages/7/failure`);
  const root = "https://ecole-des-tilleuls.jobteaser.com/";
  const signIn = await readRedirected(SIGN_IN.replace("www.", "ecole-des-tilleuls."), true, root);
  assert.equal(signIn[2][0], `${APPLAI}/api/browser/pages/7/failure`);
});

const GOOGLE = "https://www.google.fr/search?q=data+engineer&ibp=htl%3Bjobs";
const DRAWN = "<html>Postuler sur Lever</html>"; // the jobs Google's script draws, a fetch never sees

async function readGoogle(options, page = GOOGLE) {
  const calls = [];
  const chrome = chromeWith(calls, options);
  chrome.scripting.executeScript = async ({ target, func }) =>
    func === readHtml ? calls.push(["run", target]) && [{ result: DRAWN }] : [];
  await readPages(
    async (url, init) => {
      calls.push([url, init]);
      return url === `${APPLAI}/api/browser/pages` ? Response.json([{ offer_id: 7, url: page }]) : new Response(null, { status: 204 });
    },
    chrome,
    async () => {}, // no real wait
  );
  return plain(calls);
}

test("a Google page is read in an inactive tab, where its jobs are drawn, never fetched", async () => {
  assert.deepEqual(await readGoogle(), [
    [`${APPLAI}/api/browser/pages`, ASKED],
    ["open", { url: GOOGLE, active: false }],
    ["run", { tabId: 3 }],
    ["close", 3],
    [`${APPLAI}/api/browser/pages/7`, { ...SENT, body: JSON.stringify({ html: DRAWN }) }],
  ]);
});

for (const page of [
  "https://givre-energie.wd3.myworkdayjobs.com/fr-FR/Careers/job/Paris/Data-Engineer_JR100",
  "https://apply.workable.com/givre-energie/j/A1B2C3D4E5",
]) {
  test(`an ATS page drawn by script is read in an inactive tab, never fetched: ${new URL(page).host}`, async () => {
    assert.deepEqual(await readGoogle(undefined, page), [
      [`${APPLAI}/api/browser/pages`, ASKED],
      ["open", { url: page, active: false }],
      ["run", { tabId: 3 }],
      ["close", 3],
      [`${APPLAI}/api/browser/pages/7`, { ...SENT, body: JSON.stringify({ html: DRAWN }) }],
    ]);
  });
}

test("an offer's Google Jobs search is read once in an inactive tab, never fetched, and its failure reported", async () => {
  const read = async (options) => {
    const calls = [];
    const chrome = chromeWith(calls, options);
    chrome.scripting.executeScript = async ({ target, func }) =>
      func === readHtml ? calls.push(["run", target]) && [{ result: DRAWN }] : [];
    const listed = [{ application_id: 4, url: GOOGLE }];
    const fetch = async (url, init) => {
      calls.push([url, init]);
      return url === `${APPLAI}/api/browser/apply-links` ? Response.json(listed) : new Response(null, { status: 204 });
    };
    await readApplyPages(fetch, chrome, async () => {});
    return plain(calls);
  };

  assert.deepEqual(await read(), [
    [`${APPLAI}/api/browser/apply-links`, ASKED],
    ["open", { url: GOOGLE, active: false }],
    ["run", { tabId: 3 }],
    ["close", 3],
    [`${APPLAI}/api/browser/apply-links/4`, { ...SENT, body: JSON.stringify({ html: DRAWN }) }],
  ]);
  assert.deepEqual((await read({ status: "loading" })).at(-1), [
    `${APPLAI}/api/browser/apply-links/4/failure`,
    { ...SENT, body: JSON.stringify({}) },
  ]);
});

test("a Google tab that does not load is reported as a page that was not fetched", async () => {
  assert.deepEqual((await readGoogle({ status: "loading" })).slice(-2), [
    ["close", 3],
    [`${APPLAI}/api/browser/pages/7/failure`, { ...SENT, body: JSON.stringify({}) }],
  ]);
});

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

test("a matches page showing the signed-out landing is posted at the first check", async () => {
  const { body, waits } = await readMatchesDrawnAt(1);
  assert.equal(body.html, "<html>cards</html>");
  assert.equal(waits.filter((ms) => ms === 1000).length, 0);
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
  assert.deepEqual(manifest.permissions, ["alarms", "scripting", "storage", "tabGroups"]);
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

test("a search off Google is never opened, and applAI not running reads nothing", async () => {
  const off = await readAtsSearchWith(["x"], { url: () => "https://www.example.org/search?q=x" });
  const calls = [];
  await readAtsSearch(async () => { throw new Error("down"); }, chromeWith(calls), async () => {});

  assert.deepEqual(opened(off), []);
  assert.deepEqual(opened(plain(calls)), []);
});

test("a page answering 200 without a redirect, or redirected within the offer's path, posts its HTML", async () => {
  const html = JSON.stringify({ html: "<html>Connexion</html>" });
  for (const calls of [await readRedirected(OFFER, false), await readRedirected(`${OFFER}/`)]) {
    assert.equal(calls[2][0], `${APPLAI}/api/browser/pages/7`);
    assert.equal(calls[2][1].body, html);
  }
});

test("it fetches no page outside JobTeaser and Google, whatever applAI asks", async () => {
  const calls = await readWith([{ offer_id: 8, url: "https://jobs.example.org/8" }]);

  assert.deepEqual(calls, [[`${APPLAI}/api/browser/pages`, {}]]);
});

const LEVER = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer/apply";
const FIELDS = [{ label: "CV", type: "file", required: true, options: [] }];
const VERSION = { "X-ApplAI-Extension": manifest.version };
const ASKED = { headers: VERSION };
const SENT = { method: "POST", headers: { "Content-Type": "application/json", ...VERSION } };

// Tab groups and the overlay, faked. Every group and overlay call goes to the log in order with the
// other calls; the helpers below return the other calls alone, and the log as `.log`.
const MARKS = ["group", "group-update", "overlay"];

function faked(log, { groups = [], inGroup = new Map() } = {}) {
  let next = 100;
  return {
    tabs: {
      group: async ({ tabIds, groupId, createProperties }) => {
        const id = groupId ?? next++;
        if (groupId === undefined) groups.push({ id, windowId: createProperties?.windowId });
        for (const tabId of tabIds) inGroup.set(tabId, id);
        log.push(["group", id, tabIds, createProperties]);
        return id;
      },
    },
    tabGroups: {
      query: async ({ windowId, title }) =>
        groups.filter((g) => g.title === title && (windowId === undefined || g.windowId === windowId)),
      update: async (id, props) =>
        log.push(["group-update", id, props]) && Object.assign(groups.find((g) => g.id === id), props),
    },
    groupOf: (id) => inGroup.get(id) ?? -1,
    // Whether the script is an overlay's: logged as such, nothing else runs.
    overlay: (tabId, func) => {
      if (func !== showOverlay && func !== hideOverlay) return false;
      log.push(["overlay", tabId, func === showOverlay ? "show" : "hide"]);
      return true;
    },
  };
}

function plain(log) {
  const calls = log.filter(([kind]) => !MARKS.includes(kind));
  return Object.defineProperty(calls, "log", { value: log }); // not enumerable: deepEqual ignores it
}

// Chrome's tabs and scripting, mocked: a tab with this status, a page whose script returns these fields.
function chromeWith(calls, { status = "complete", fields = FIELDS, groups = [] } = {}) {
  const fake = faked(calls, { groups });
  let opened = 2;
  return {
    runtime: { getManifest: () => manifest },
    tabs: {
      ...fake.tabs,
      create: async (options) => calls.push(["open", options]) && { id: ++opened, windowId: 1, groupId: -1 },
      get: async (id) => ({ id, status, windowId: 1, groupId: fake.groupOf(id) }),
      remove: async (id) => calls.push(["close", id]),
    },
    tabGroups: fake.tabGroups,
    storage: { local: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
    scripting: {
      executeScript: async ({ target, func, args }) =>
        fake.overlay(target.tabId, func) ||
        (calls.push(["run", target, func, ...(args ? [args] : [])]) && [{ result: fields }]),
    },
  };
}

function fakeDom({ text = "Formulaire", href = LEVER } = {}) {
  return { defaultView: { location: { href } }, body: { textContent: text } };
}

// submitForm runs in Chromium on fictional pages: tests/test_send.py.
test("isConfirmed ignores pre-existing text, and detects new confirmation text or a new URL", () => {
  const runConfirm = new Function(`return (${isConfirmed.toString()})`)();
  // Pre-existing "Thank you" / "confirmation" on the form never causes a false positive.
  const preText = "Thank you for reading our confirmation policy.";
  assert.equal(runConfirm(`${LEVER}/`, preText, fakeDom({ text: preText })), false);

  // Newly appearing confirmation text or normalized URL change confirms submission.
  assert.equal(runConfirm(LEVER, "Formulaire", fakeDom({ text: "Merci, candidature envoyée !" })), true);
  assert.equal(runConfirm(LEVER, "Formulaire", fakeDom({ href: `${LEVER}/thanks` })), true);
});

async function sendFormsWith(
  sends,
  { tabs = [{ id: 7, url: LEVER, status: "complete", windowId: 1, groupId: -1 }], groups = [], submit = { ok: true, beforeText: "Form" }, tabAfter, confirmedAfter = true, postStatus = 204, pending = new Map(), stored = {}, shown = null } = {},
) {
  // What readForm finds in the tab before the send: its fields, an Error, or "hang" (never answers).
  const read = (args) => calls.push(["read", args]) && (shown === "hang" ? new Promise(() => {}) : shown instanceof Error ? Promise.reject(shown) : [{ result: shown }]);
  const calls = [];
  const fake = faked(calls, { groups });
  const chrome = {
    runtime: { getManifest: () => manifest },
    tabGroups: fake.tabGroups,
    storage: {
      // chrome.storage.local: what it holds (`stored`) survives a service-worker restart
      local: {
        get: async (key) => (key in stored ? { [key]: structuredClone(stored[key]) } : {}),
        set: async (items) => calls.push(["store", Object.keys(items)]) && Object.assign(stored, structuredClone(items)),
        remove: async (key) => { delete stored[key]; },
      },
    },
    tabs: {
      ...fake.tabs,
      create: async () => { throw new Error("must never open a tab"); },
      query: async (q) => calls.push(["query", q]) && tabs,
      get: async (id) => ({ id, status: "complete", url: tabAfter ?? LEVER }),
    },
    scripting: {
      executeScript: async ({ target, func, args }) =>
        fake.overlay(target.tabId, func) ||
        (calls.push(["run", target, func]) && (func === readForm ? read(args)
          : submit instanceof Error && func === submitForm ? Promise.reject(submit)
          : [{ result: func === isConfirmed ? confirmedAfter : submit }])),
    },
  };
  await sendForms(
    async (url, init) => {
      calls.push([url, init]);
      if (url === `${APPLAI}/api/browser/sends`) return Response.json(sends);
      if (postStatus === null) throw new Error("down");
      return new Response(null, { status: postStatus });
    },
    chrome,
    async (ms) => { calls.push(["wait", ms]); await new Promise((done) => setImmediate(done)); }, // after any read
    pending,
  );
  return plain(calls);
}

test("sendForms uses open tabs only, reports failures, and retries reporting without double-submitting", async () => {
  const noTab = await sendFormsWith([{ application_id: 21, url: LEVER }], { tabs: [{ id: 2, url: OFFER }] });
  assert.deepEqual(noTab.at(-1), [`${APPLAI}/api/browser/sends/21/failure`, { ...SENT, body: JSON.stringify({ reason: "no_tab" }) }]);

  const ok = await sendFormsWith([{ application_id: 22, url: LEVER }]);
  assert.deepEqual(ok.at(-1), [`${APPLAI}/api/browser/sends/22`, { ...SENT, body: "{}" }]);

  const captcha = await sendFormsWith([{ application_id: 24, url: LEVER }], { submit: { ok: false, reason: "captcha" } });
  assert.deepEqual(captcha.at(-1), [`${APPLAI}/api/browser/sends/24/failure`, { ...SENT, body: JSON.stringify({ reason: "captcha" }) }]);

  const unconfirmed = await sendFormsWith([{ application_id: 25, url: LEVER }], { confirmedAfter: false });
  assert.deepEqual(unconfirmed.at(-1), [`${APPLAI}/api/browser/sends/25/failure`, { ...SENT, body: JSON.stringify({ reason: "not_confirmed" }) }]);

  // If the report POST fails, the next poll retries the report and NEVER calls submitForm again.
  const pending = new Map();
  await sendFormsWith([{ application_id: 26, url: LEVER }], { postStatus: null, pending });
  const retry = await sendFormsWith([{ application_id: 26, url: LEVER }], { postStatus: 204, pending });
  assert.equal(retry.some(([k, , fn]) => k === "run" && fn === submitForm), false);
  assert.deepEqual(retry.at(-1), [`${APPLAI}/api/browser/sends/26`, { ...SENT, body: "{}" }]);
});

test("sendForms reads the tab's fields before it submits, clicks nothing to read, and posts them with the send", async () => {
  const field = { type: "text", required: true, options: [], section: null };
  const shown = [{ ...field, label: "Ville", value: "Lyon 3e" }, { ...field, label: "CV", file: "CV_Camille_Martin.pdf" }];
  const log = await sendFormsWith([{ application_id: 33, url: LEVER }], { shown });

  assert.deepEqual(log.filter(([k]) => k === "run").map(([, , fn]) => fn), [readForm, submitForm, isConfirmed]);
  assert.deepEqual(log.find(([k]) => k === "read")[1], [null, false, true]); // no list opened: no click
  const body = { fields: [{ label: "Ville", value: "Lyon 3e" }, { label: "CV", file: "CV_Camille_Martin.pdf" }] };
  assert.deepEqual(log.at(-1), [`${APPLAI}/api/browser/sends/33`, { ...SENT, body: JSON.stringify(body) }]);
});

test("a read that fails, or takes more than 2 s, never stops the send: the form is sent and posted without fields", async () => {
  for (const shown of [new Error("frame gone"), "hang"]) {
    const log = await sendFormsWith([{ application_id: 34, url: LEVER }], { shown });

    assert.ok(log.some(([k, , fn]) => k === "run" && fn === submitForm), "submitted all the same");
    if (shown === "hang") assert.ok(log.findIndex(([k, ms]) => k === "wait" && ms === 2000) !== -1);
    assert.deepEqual(log.at(-1), [`${APPLAI}/api/browser/sends/34`, { ...SENT, body: "{}" }]);
  }
});

test("a failed send posts no field read, and a report posted again reads nothing again", async () => {
  const shown = [{ label: "Ville", value: "Lyon 3e" }], pending = new Map();
  const captcha = await sendFormsWith([{ application_id: 35, url: LEVER }], { shown, submit: { ok: false, reason: "captcha" } });
  assert.deepEqual(captcha.at(-1)[1].body, JSON.stringify({ reason: "captcha" }));
  await sendFormsWith([{ application_id: 36, url: LEVER }], { shown, postStatus: null, pending });
  const again = await sendFormsWith([{ application_id: 36, url: LEVER }], { shown, pending });
  assert.equal(again.some(([k]) => k === "run"), false, "neither read nor clicked again");
  assert.deepEqual(again.at(-1), [`${APPLAI}/api/browser/sends/36`, { ...SENT, body: JSON.stringify({ fields: shown }) }]);
});

test("a click's unreported result is stored before it is posted and survives a service-worker restart", async () => {
  const stored = {};
  const first = await sendFormsWith([{ application_id: 27, url: LEVER }], { postStatus: null, stored });
  const post = first.findIndex(([url]) => url === `${APPLAI}/api/browser/sends/27`);
  const store = first.findIndex(([k]) => k === "store");
  assert.ok(store !== -1 && store < post, "stored before it is posted");

  // The worker restarted: nothing in memory, only what chrome.storage kept.
  const restarted = await sendFormsWith([{ application_id: 27, url: LEVER }], { postStatus: 503, pending: new Map(), stored });
  assert.equal(restarted.some(([k, , fn]) => k === "run" && fn === submitForm), false);
  assert.deepEqual(restarted.at(-1), [`${APPLAI}/api/browser/sends/27`, { ...SENT, body: "{}" }]);
  assert.equal(Object.keys(stored).length, 1, "kept while applAI has not taken it");
});

test("a stored report is removed once applAI answers 2xx, 404 or 409", async () => {
  for (const status of [204, 404, 409]) {
    const stored = {};
    await sendFormsWith([{ application_id: 28, url: LEVER }], { postStatus: null, stored });
    assert.equal(Object.keys(stored).length, 1);
    await sendFormsWith([{ application_id: 28, url: LEVER }], { postStatus: status, pending: new Map(), stored });
    assert.deepEqual(stored, {}, `removed after ${status}`);
  }
});

test("a click that throws is reported as not_sent, kept when the post fails, and never clicked again", async () => {
  const stored = {}, failed = [`${APPLAI}/api/browser/sends/29/failure`, { ...SENT, body: JSON.stringify({ reason: "not_sent" }) }];
  const first = await sendFormsWith([{ application_id: 29, url: LEVER }], { submit: new Error("click"), postStatus: null, stored });
  assert.deepEqual(first.at(-1), failed);
  assert.equal(Object.keys(stored).length, 1, "kept while applAI has not taken it");

  const next = await sendFormsWith([{ application_id: 29, url: LEVER }], { postStatus: 204, pending: new Map(), stored });
  assert.equal(next.some(([k, , fn]) => k === "run" && fn === submitForm), false);
  assert.deepEqual(next.at(-1), failed);
  assert.deepEqual(stored, {});
});

// The applAI tab group, and the frame around a tab the extension uses.
const APPLAI_GROUP = { title: "ApplAI", color: "green" };
const grouping = (log) => log.filter(([kind]) => kind === "group" || kind === "group-update");
const firstOf = (log, kind) => log.findIndex(([k]) => k === kind);
const IN_GROUP = [{ id: 100, windowId: 1, title: "ApplAI", color: "green" }];
const TAB = { id: 7, url: LEVER, status: "complete", windowId: 1 };

// The calls of these kinds in order, each as a short label: "overlay show", "run readForm", "close".
function steps(log, kinds) {
  const label = ([kind, , third]) => (kind === "run" ? `run ${third.name}` : kind === "overlay" ? `overlay ${third}` : kind);
  return log.filter(([kind]) => kinds.includes(kind)).map(label);
}

test("sendForms puts back into the group a tab that is not in it, before it submits", async () => {
  const { log } = await sendFormsWith([{ application_id: 30, url: LEVER }], { tabs: [{ ...TAB, groupId: -1 }], groups: IN_GROUP });

  assert.deepEqual(grouping(log), [["group", 100, [7], undefined]]);
  assert.ok(firstOf(log, "group") < log.findIndex(([k, , fn]) => k === "run" && fn === submitForm));
  assert.deepEqual(log.at(-1), [`${APPLAI}/api/browser/sends/30`, { ...SENT, body: "{}" }]);
});

test("sendForms leaves a tab already in the group alone, and makes the group when none is there", async () => {
  const inside = await sendFormsWith([{ application_id: 31, url: LEVER }], { tabs: [{ ...TAB, groupId: 100 }], groups: IN_GROUP });
  const none = await sendFormsWith([{ application_id: 32, url: LEVER }], { tabs: [{ ...TAB, groupId: -1 }] });

  assert.deepEqual(grouping(inside.log), []);
  assert.deepEqual(grouping(none.log), [["group", 100, [7], { windowId: 1 }], ["group-update", 100, APPLAI_GROUP]]);
});

test("sendForms shows the frame while it submits, and removes it whether or not the click went through", async () => {
  const ok = await sendFormsWith([{ application_id: 33, url: LEVER }]);
  const refused = await sendFormsWith([{ application_id: 34, url: LEVER }], { submit: { ok: false, reason: "captcha" } });

  assert.deepEqual(steps(ok.log, ["overlay", "run"]), ["overlay show", "run readForm", "run submitForm", "run isConfirmed", "overlay hide"]);
  assert.deepEqual(steps(refused.log, ["overlay", "run"]), ["overlay show", "run readForm", "run submitForm", "overlay hide"]);
});

// The URLs of the tabs of the applAI group, posted each minute so applAI shows which forms are still open.
async function reportTabsWith(tabs, { groups = IN_GROUP, queryGroups, postStatus = 204 } = {}) {
  const calls = [];
  const chrome = {
    runtime: { getManifest: () => manifest },
    tabGroups: { query: queryGroups ?? (async ({ title }) => groups.filter((g) => g.title === title)) },
    tabs: { query: async () => tabs },
  };
  await reportTabs(async (url, init) => {
    calls.push([url, init]);
    if (postStatus === null) throw new Error("down");
    return new Response(null, { status: postStatus });
  }, chrome);
  return calls;
}

test("reportTabs posts the URLs of the tabs in the applAI group, and never another tab's", async () => {
  const calls = await reportTabsWith([
    { id: 1, url: LEVER, groupId: 100 },
    { id: 2, url: "https://mail.example.org/inbox", groupId: -1 },
    { id: 3, url: OFFER, groupId: 200 }, // another group
    { id: 4, url: `${LEVER}?b`, groupId: 100 },
  ]);

  assert.deepEqual(calls, [[`${APPLAI}/api/browser/tabs`, { ...SENT, body: JSON.stringify({ urls: [LEVER, `${LEVER}?b`] }) }]]);
});

test("reportTabs posts an empty list when the group has no tab, and nothing when it cannot tell", async () => {
  const empty = await reportTabsWith([{ id: 2, url: OFFER, groupId: -1 }], { groups: [] });
  const throws = await reportTabsWith([{ id: 1, url: LEVER, groupId: 100 }], {
    queryGroups: async () => { throw new Error("no groups"); },
  });

  assert.deepEqual(empty, [[`${APPLAI}/api/browser/tabs`, { ...SENT, body: JSON.stringify({ urls: [] }) }]]);
  assert.deepEqual(throws, []); // unknown is not "closed"
});

test("reportTabs survives a post that fails or is refused", async () => {
  await reportTabsWith([{ id: 1, url: LEVER, groupId: 100 }], { postStatus: null });
  await reportTabsWith([{ id: 1, url: LEVER, groupId: 100 }], { postStatus: 422 });
});
// The worker as Chrome starts it: chrome and fetch stubbed, background.js imported afresh, so its
// real listeners are registered. asked lists the applAI paths the worker fetched; reloads, each
// chrome.runtime.reload() it called.
let started = 0;
async function startWorker(held, heldSearch) {
  const listeners = {};
  const asked = [];
  const reloads = [];
  const real = { chrome: globalThis.chrome, fetch: globalThis.fetch };
  globalThis.chrome = {
    alarms: { get: async () => ({}), create() {}, onAlarm: { addListener: (f) => { listeners.alarm = f; } } },
    tabs: {
      onUpdated: { addListener: (f) => { listeners.updated = f; } },
      onRemoved: { addListener: (f) => { listeners.removed = f; } },
      query: async () => [],
      get: async (id) => { throw new Error(`No tab with id: ${id}.`); },
    },
    tabGroups: { query: async () => [] },
    storage: { local: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
    scripting: { executeScript: async () => [] },
    runtime: {
      id: "applai-extension",
      onMessage: { addListener: (f) => { listeners.message = f; } },
      onInstalled: { addListener: (f) => { listeners.installed = f; } },
      onStartup: { addListener: (f) => { listeners.startup = f; } },
      reload: () => { reloads.push("reload"); },
    },
  };
  globalThis.fetch = async (url) => {
    asked.push(url.replace(APPLAI, ""));
    if (url === `${APPLAI}/api/browser/locks` && held) await held;
    if (url === `${APPLAI}/api/browser/ats-search` && heldSearch) await heldSearch;
    return Response.json([]);
  };
  await import(`./background.js?worker=${started++}`);
  const done = () => { globalThis.chrome = real.chrome; globalThis.fetch = real.fetch; };
  return { listeners, asked, reloads, done, settle: () => new Promise((resolve) => setTimeout(resolve, 20)) };
}

const PAGE = { url: `${APPLAI}/` };
const WAKE = { type: "applai-wake" };
const locksAsked = (worker) => worker.asked.filter((path) => path === "/api/browser/locks").length;

test("a wake from applAI's page runs syncLocks at once, never a send", async () => {
  const worker = await startWorker();
  try {
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();

    assert.deepEqual(worker.asked, ["/api/browser/locks"]);
  } finally { worker.done(); }
});

test("a wake while a round runs starts nothing twice, and the next one runs once the round ended", async () => {
  let release;
  const worker = await startWorker(new Promise((resolve) => { release = resolve; }));
  try {
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();
    worker.listeners.message(WAKE, PAGE);
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();
    assert.equal(locksAsked(worker), 1);

    release();
    await worker.settle();
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();
    assert.equal(locksAsked(worker), 2);
  } finally { worker.done(); }
});

test("a search that pauses for minutes holds neither the round nor the wake's syncLocks, and never runs twice", async () => {
  let release;
  const worker = await startWorker(undefined, new Promise((resolve) => { release = resolve; }));
  try {
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();

    assert.equal(locksAsked(worker), 3); // the first round, the wake, the second round
    assert.equal(worker.asked.filter((url) => url === "/api/browser/ats-search").length, 1);
  } finally { release(); worker.done(); }
});

test("a round still running after 5 min no longer blocks the next one", async () => {
  let release;
  const worker = await startWorker(new Promise((resolve) => { release = resolve; }));
  mock.timers.enable({ apis: ["Date"] });
  try {
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();
    mock.timers.tick(5 * 60_000 - 1);
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();
    assert.equal(locksAsked(worker), 1);

    mock.timers.tick(1);
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();
    assert.equal(locksAsked(worker), 2);

    release(); // both rounds end: the lock is free once the newer one has ended
    await worker.settle();
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();
    assert.equal(locksAsked(worker), 3);
  } finally { mock.timers.reset(); worker.done(); }
});

test("the alarm still runs the whole round when no wake ever came", async () => {
  const worker = await startWorker();
  try {
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();

    // The ATS searches run beside the round, on their own guard: the round's order is unchanged.
    assert.deepEqual(worker.asked.filter((url) => url !== "/api/browser/ats-search"), [
      "/api/browser/pages", "/api/browser/wttj-matches", "/api/browser/glassdoor", "/api/browser/apply-links",
      "/api/browser/locks", "/api/browser/sends", "/api/browser/tabs",
    ]);
    assert.equal(worker.asked.filter((url) => url === "/api/browser/ats-search").length, 1);
  } finally { worker.done(); }
});

test("a wake that does not come from applAI's page, or carries anything, starts nothing", async () => {
  const worker = await startWorker();
  try {
    const refused = [
      [WAKE, { url: "https://www.example.org/" }],
      [WAKE, { url: "http://127.0.0.1:9999/" }],
      [WAKE, {}],
      [{ ...WAKE, application_id: 3 }, PAGE],
      [{ type: "send" }, PAGE],
      [undefined, PAGE],
    ];
    for (const [message, sender] of refused) worker.listeners.message(message, sender);
    await worker.settle();

    assert.deepEqual(worker.asked, []);
  } finally { worker.done(); }
});

test("a wake while applAI is stopped locks nothing, and the next wake runs again", async () => {
  const worker = await startWorker();
  const fetch = globalThis.fetch;
  try {
    globalThis.fetch = async (url) => { worker.asked.push(url.replace(APPLAI, "")); throw new TypeError("fetch failed"); };
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();
    globalThis.fetch = fetch;
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();

    assert.deepEqual(worker.asked, [
      "/api/browser/locks", // refused: applAI is stopped
      "/api/browser/locks", // the next wake runs again
    ]);
  } finally { worker.done(); }
});

const RELOAD = { type: "applai-reload" };

test("a reload from applAI's page reloads the extension, and fetches, fills and sends nothing", async () => {
  const worker = await startWorker();
  try {
    worker.listeners.message(RELOAD, PAGE);
    await worker.settle();

    assert.deepEqual(worker.reloads, ["reload"]);
    assert.deepEqual(worker.asked, []);
  } finally { worker.done(); }
});

test("a reload that does not come from applAI's page, or carries anything, reloads nothing", async () => {
  const worker = await startWorker();
  try {
    const refused = [
      [RELOAD, { url: "https://www.example.org/" }],
      [RELOAD, { url: "http://127.0.0.1:9999/" }],
      [RELOAD, {}],
      [{ ...RELOAD, application_id: 3 }, PAGE],
      [{ type: "reload" }, PAGE],
    ];
    for (const [message, sender] of refused) worker.listeners.message(message, sender);
    await worker.settle();

    assert.deepEqual(worker.reloads, []);
    assert.deepEqual(worker.asked, []);
  } finally { worker.done(); }
});

test("once reloaded, the extension asks applAI for its pages at once, so it shows connected, and fills and sends nothing", async () => {
  const worker = await startWorker();
  try {
    worker.listeners.installed({ reason: "update" });
    await worker.settle();

    assert.deepEqual(worker.asked, ["/api/browser/pages"]);
  } finally { worker.done(); }
});

// The extension at the manifest's version, asking applAI for its pages; applAI answers with this
// shipped version. reloads counts chrome.runtime.reload(); stored is chrome.storage.local.
function shippedBy(shipped, { stored = {}, readable = true } = {}) {
  const reloads = [];
  const browser = {
    runtime: { getManifest: () => manifest, reload: () => reloads.push("reload") },
    storage: {
      local: {
        get: async (key) => { if (!readable) throw new Error("storage unavailable"); return key in stored ? { [key]: stored[key] } : {}; },
        set: async (items) => { if (!readable) throw new Error("storage unavailable"); Object.assign(stored, items); },
      },
    },
  };
  const fetch = async () => Response.json([], { headers: { "X-ApplAI-Shipped-Extension": shipped } });
  return { reloads, stored, ask: () => readPages(fetch, browser) };
}

const bump = (version) => version.split(".").map((part, i, parts) => (i === parts.length - 1 ? Number(part) + 1 : part)).join(".");

test("an answer with a shipped version newer than the manifest's reloads the extension once, and later answers for it do not", async () => {
  const newer = shippedBy(bump(manifest.version));

  await newer.ask();
  await newer.ask();
  await newer.ask();

  assert.deepEqual(newer.reloads, ["reload"]);
  assert.equal(newer.stored["reloaded-for"], bump(manifest.version)); // the copy failed: no loop
});

test("calls answered together reload the extension once", async () => {
  const newer = shippedBy(bump(manifest.version));

  await Promise.all([newer.ask(), newer.ask(), newer.ask()]);

  assert.deepEqual(newer.reloads, ["reload"]);
});

test("a version shipped after the one it reloaded for reloads it again", async () => {
  const newer = shippedBy(bump(bump(manifest.version)), { stored: { "reloaded-for": bump(manifest.version) } });

  await newer.ask();

  assert.deepEqual(newer.reloads, ["reload"]);
  assert.equal(newer.stored["reloaded-for"], bump(bump(manifest.version)));
});

test("the same or an older shipped version, or none valid, reloads nothing", async () => {
  for (const shipped of [manifest.version, "0.0.1", `${manifest.version}.0`, "", "newer", "9.0.0-beta"]) {
    const answered = shippedBy(shipped);
    await answered.ask();
    assert.deepEqual([answered.reloads, answered.stored], [[], {}], shipped);
  }
});

test("versions are compared as numbers, not as text", async () => {
  const answered = shippedBy("0.10.0");
  const old = { ...manifest, version: "0.9.0" };
  const browser = { runtime: { getManifest: () => old, reload: () => answered.reloads.push("reload") }, storage: { local: { get: async () => ({}), set: async () => {} } } };

  await readPages(async () => Response.json([], { headers: { "X-ApplAI-Shipped-Extension": "0.10.0" } }), browser);

  assert.deepEqual(answered.reloads, ["reload"]);
});

test("when it cannot keep the version it reloaded for, it does not reload: no loop", async () => {
  const answered = shippedBy(bump(manifest.version), { readable: false });

  await answered.ask();

  assert.deepEqual(answered.reloads, []);
});

// The content script on applAI's page, run as Chrome runs it: a classic script on window.
async function pageWith() {
  const page = new EventTarget();
  const relayed = [];
  page.location = new URL(APPLAI);
  const real = { window: globalThis.window, chrome: globalThis.chrome };
  globalThis.window = page;
  globalThis.chrome = { runtime: { sendMessage: async (message) => { relayed.push(message); } } };
  await import(`./wake.js?page=${started++}`);
  const post = (data, { from = page, origin = page.location.origin } = {}) =>
    page.dispatchEvent(Object.assign(new Event("message"), { data, source: from, origin }));
  return { post, relayed, location: page.location, done: () => { globalThis.window = real.window; globalThis.chrome = real.chrome; } };
}

test("the page's wake is relayed to the background, as it is and nothing more", async () => {
  const page = await pageWith();
  try {
    page.post({ type: "applai-wake" });

    assert.deepEqual(page.relayed, [WAKE]);
  } finally { page.done(); }
});

test("the page relays only its own window's, own origin's wake, with no data", async () => {
  const page = await pageWith();
  try {
    page.post({ type: "applai-wake" }, { origin: "https://www.example.org" });
    page.post({ type: "applai-wake" }, { from: {} }); // another window or frame
    page.post({ type: "applai-wake", application_id: 3 }); // a wake carries nothing
    page.post({ type: "send" });
    page.post("applai-wake");

    assert.deepEqual(page.relayed, []);
  } finally { page.done(); }
});

test("the page's reload is relayed to the background, as it is and nothing more", async () => {
  const page = await pageWith();
  try {
    page.post({ type: "applai-reload" });

    assert.deepEqual(page.relayed, [RELOAD]);
  } finally { page.done(); }
});

test("the page relays only its own window's, own origin's reload, with no data", async () => {
  const page = await pageWith();
  try {
    page.post({ type: "applai-reload" }, { origin: "https://www.example.org" });
    page.post({ type: "applai-reload" }, { from: {} }); // another window or frame
    page.post({ type: "applai-reload", application_id: 3 });
    page.post("applai-reload");

    assert.deepEqual(page.relayed, []);
  } finally { page.done(); }
});

test("a page whose background does not answer relays without an error", async () => {
  const page = await pageWith();
  try {
    globalThis.chrome.runtime.sendMessage = async () => { throw new Error("Could not establish connection"); };
    page.post({ type: "applai-wake" });
    await new Promise((resolve) => setTimeout(resolve, 5)); // an unhandled rejection would fail the run
  } finally { page.done(); }
});

test("an orphaned page script after a reload throws nothing: a reload reloads the page, a wake is dropped", async () => {
  const page = await pageWith();
  try {
    let reloads = 0;
    page.location.reload = () => { reloads++; };
    globalThis.chrome.runtime.sendMessage = () => { throw new Error("Extension context invalidated."); };
    page.post({ type: "applai-wake" });
    assert.equal(reloads, 0);
    page.post({ type: "applai-reload" });
    assert.equal(reloads, 1);
  } finally { page.done(); }
});

test("the manifest runs the wake relay on applAI's page only, the send lock in every frame, and exposes forms.js dynamically", () => {
  assert.deepEqual(manifest.content_scripts, [
    { matches: ["http://127.0.0.1/*"], js: ["wake.js"] },
    { matches: ["<all_urls>"], js: ["lock.js"], all_frames: true, match_about_blank: true, run_at: "document_start" },
  ]);
  assert.deepEqual(manifest.web_accessible_resources, [
    { resources: ["forms.js"], matches: ["<all_urls>"], use_dynamic_url: true },
  ]);
});

test("every fetch to applAI carries X-ApplAI-Extension with the manifest's version, never external sites", async () => {
  const seen = [];
  const chrome = { runtime: { getManifest: () => manifest } };
  const record = (handler) => async (url, init) => {
    seen.push([url, init?.headers?.["X-ApplAI-Extension"]]);
    return handler(url, init);
  };
  const ok = (body) => new Response(body, { status: body ? 200 : 204 });
  await readPages(record(async (u) => (u.endsWith("/pages") ? Response.json([{ offer_id: 7, url: OFFER }]) : ok(u.startsWith(APPLAI) ? null : "<html>offer</html>"))), chrome, async () => {});
  await readApplyPages(record(async (u) => (u.endsWith("/apply-links") ? Response.json([{ application_id: 3, url: LINKEDIN }]) : ok(u.startsWith(APPLAI) ? null : "<html>li</html>"))), chrome);
  const fake = faked([], {});
  await sendForms(record(async (u) => (u.endsWith("/sends") ? Response.json([{ application_id: 22, url: LEVER }]) : ok(null))), {
    ...chrome, ...fake, storage: { local: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
    tabs: { ...fake.tabs, query: async () => [{ id: 7, url: LEVER, status: "complete", windowId: 1, groupId: -1 }], get: async (id) => ({ id, status: "complete", url: LEVER }) },
    scripting: { executeScript: async ({ func }) => [{ result: func === isConfirmed ? true : { ok: true, beforeText: "Form" } }] },
  }, async () => {}, new Map());
  await reportTabs(record(async () => ok(null)), { ...chrome, tabGroups: { query: async () => IN_GROUP }, tabs: { query: async () => [{ id: 1, url: LEVER, groupId: 100 }] } });

  const applaiCalls = seen.filter(([u]) => u.startsWith(APPLAI));
  const externalCalls = seen.filter(([u]) => !u.startsWith(APPLAI));
  assert.ok(applaiCalls.some(([u]) => u.includes("/sends")) && externalCalls.length >= 2);
  for (const [url, version] of applaiCalls) assert.equal(version, manifest.version, url);
  for (const [url, version] of externalCalls) assert.equal(version, undefined, url);
});

// The send lock of the filling agents' tabs (ADR 0011): applAI lists them, Chrome has these tabs.
function locksWith(listed, tabs, { scriptable = true, known = { tabs: null }, statuses = {} } = {}) {
  const posted = [], ran = [], stored = {};
  const fetch = async (url, options) => {
    if (url === `${APPLAI}/api/browser/locks`) return Response.json(listed);
    const status = url.match(/\/api\/browser\/locks\/(\d+)$/)?.[1];
    if (status) {
      const answer = statuses[status];
      return typeof answer === "number" ? new Response(null, { status: answer })
        : Response.json(typeof answer === "object" ? answer : { status: answer, tab_id: null });
    }
    posted.push([url.replace(APPLAI, ""), JSON.parse(options.body)]);
    return new Response(null, { status: 204 });
  };
  const moved = [], closed = [], tab = (id) => tabs.find((t) => t.id === id);
  const browser = {
    runtime: { getManifest: () => manifest },
    tabs: {
      get: async (id) => tab(id) ?? Promise.reject(new Error(`No tab ${id}`)),
      query: async ({ groupId }) => tabs.filter((t) => t.groupId === groupId),
      remove: async (id) => { closed.push(id); }, // the tab stays listed: a second close would show
      group: async ({ groupId, tabIds }) => {
        moved.push(["group", groupId, tabIds]);
        for (const id of tabIds) tab(id).groupId = groupId;
        return groupId;
      },
      ungroup: async (id) => { moved.push(["ungroup", id]); tab(id).groupId = -1; },
    },
    storage: { local: { get: async (k) => ({ [k]: stored[k] }), set: async (v) => { Object.assign(stored, v); } } },
    scripting: { executeScript: async ({ target, files, func, args }) => {
      ran.push([target, files?.[0] ?? func.name, ...(args ? [args] : [])]);
      if (!scriptable) throw new Error("Cannot access contents of the page.");
      return [{}];
    } },
  };
  return { sync: () => syncLocks(fetch, browser, known), posted, ran, moved, closed, stored, known, browser, fetch };
}

const EVERY_FRAME = (tabId) => ({ tabId, allFrames: true });

const LOCKED = (applicationId, reads = false) => ({ applicationId, reads });

test("a filling agent's tab on a web page gets the send lock in every frame, reported set once", async () => {
  const listed = [{ application_id: 3, tab_id: 7, set: false }, { application_id: 4, tab_id: 8, set: true }];
  const locks = locksWith(listed, [{ id: 7, url: LEVER, status: "complete" }, { id: 8, url: LEVER, status: "complete" }]);
  await locks.sync();
  assert.deepEqual([locks.ran, locks.posted, locks.stored["send-locks"]], [
    [[EVERY_FRAME(7), "lock.js"], [EVERY_FRAME(8), "lock.js"]], [["/api/browser/locks/3/set", { tab_id: 7 }]], { 7: LOCKED(3), 8: LOCKED(4) },
  ]);
});

test("a sync that hangs never holds back a later one: the later sync locks the agent's tab", async () => {
  const known = { tabs: null };
  const locks = locksWith([{ application_id: 3, tab_id: 7, set: true }], [{ id: 7, url: LEVER, status: "complete" }], { known });
  syncLocks(() => new Promise(() => {}), locks.browser, known);
  await locks.sync();
  assert.deepEqual([known.tabs, locks.ran], [{ 7: LOCKED(3) }, [[EVERY_FRAME(7), "lock.js"]]]);
});

test("two overlapping syncs: a stale run that ends last never drops the tab the later one locked", async () => {
  const known = { tabs: null };
  const locks = locksWith([], [{ id: 7, url: LEVER, status: "complete" }], { known });
  let lists = 0, reads = 0;
  const fetch = async (url) => (url === `${APPLAI}/api/browser/locks`
    ? Response.json(lists++ === 0 ? [] : [{ application_id: 3, tab_id: 7, set: true }])
    : new Response(null, { status: 204 }));
  const origGet = locks.browser.storage.local.get;
  locks.browser.storage.local.get = async (k) => (k === "send-locks" && reads++ === 0 ? new Promise((d) => setTimeout(() => d({}), 20)) : origGet(k));
  await Promise.all([syncLocks(fetch, locks.browser, known), syncLocks(fetch, locks.browser, known)]);
  assert.deepEqual([known.tabs, locks.stored["send-locks"]], [{ 7: LOCKED(3) }, { 7: LOCKED(3) }]);
});

test("two overlapping syncs: the frame an earlier run showed is hidden by the later run that ends working", async () => {
  const known = { tabs: null };
  const locks = locksWith([], [{ id: 7, url: LEVER, status: "complete" }], { known });
  let lists = 0, reads = 0;
  const fetch = async (url) => (url === `${APPLAI}/api/browser/locks`
    ? Response.json([{ application_id: 3, tab_id: 7, set: true, ...(lists++ === 0 ? { working: true } : {}) }])
    : new Response(null, { status: 204 }));
  const origGet = locks.browser.storage.local.get;
  locks.browser.storage.local.get = async (k) => (k === "send-locks" && reads++ === 1 ? new Promise((d) => setTimeout(() => d({}), 20)) : origGet(k));
  await Promise.all([syncLocks(fetch, locks.browser, known), syncLocks(fetch, locks.browser, known)]);
  const frames = locks.ran.filter(([, script]) => script.endsWith("Overlay")).map(([, script]) => script);
  assert.deepEqual([known.tabs, frames], [{ 7: LOCKED(3) }, ["showOverlay", "hideOverlay"]]);
});

test("two overlapping syncs: the frame an earlier run showed is hidden by the later run that no longer lists the tab", async () => {
  const known = { tabs: null };
  const locks = locksWith([], [{ id: 7, url: LEVER, status: "complete" }], { known });
  let lists = 0, reads = 0;
  const fetch = async (url) => (url === `${APPLAI}/api/browser/locks`
    ? Response.json(lists++ === 0 ? [{ application_id: 3, tab_id: 7, set: true, working: true }] : [])
    : new Response(null, { status: 204 }));
  const origGet = locks.browser.storage.local.get;
  locks.browser.storage.local.get = async (k) => (k === "send-locks" && reads++ === 1 ? new Promise((d) => setTimeout(() => d({}), 20)) : origGet(k));
  await Promise.all([syncLocks(fetch, locks.browser, known), syncLocks(fetch, locks.browser, known)]);
  const frames = locks.ran.filter(([, script]) => script.endsWith("Overlay")).map(([target, script]) => [target, script]);
  assert.deepEqual(frames, [[{ tabId: 7 }, "showOverlay"], [{ tabId: 7 }, "hideOverlay"]]);
});

test("a new tab's blank page is locked once it loads a page: nothing runs nor is reported before", async () => {
  const locks = locksWith([{ application_id: 3, tab_id: 7, set: false }], [{ id: 7, url: "chrome://newtab/", status: "complete" }]);
  await locks.sync();
  assert.deepEqual([locks.ran, locks.posted, locks.stored["send-locks"]], [[], [], { 7: LOCKED(3) }]);
});

test("a locked tab gone, or whose loaded page cannot run the lock, is reported failed; a page still loading waits", async () => {
  const listed = [3, 4, 5].map((id) => ({ application_id: id, tab_id: id + 4, set: true }));
  const locks = locksWith(listed, [{ id: 8, url: LEVER, status: "complete" }, { id: 9, url: LEVER, status: "loading" }], { scriptable: false });
  await locks.sync();
  assert.deepEqual(locks.posted, [["/api/browser/locks/3/failure", { tab_id: 7 }], ["/api/browser/locks/4/failure", { tab_id: 8 }]]);
});

test("final validation lifts the lock: the tab applAI no longer lists is unlocked in every frame, kept lifted, and its send clicks", async () => {
  const locks = locksWith([], [{ id: 7, url: LEVER, status: "complete" }], { known: { tabs: { 7: 3 } }, statuses: { 3: "lifted" } });
  await locks.sync();
  assert.deepEqual([locks.ran, locks.stored["send-locks"]], [[[EVERY_FRAME(7), "unlockPage"]], { 7: { ...LOCKED(3), lifted: true } }]);
  const real = globalThis.applaiSendLock;
  try {
    globalThis.applaiSendLock = { state: "locked", asks: 2, installed: true };
    unlockPage();
    assert.deepEqual(globalThis.applaiSendLock, { state: "free", asks: 3, installed: true });
  } finally { globalThis.applaiSendLock = real; }
});

test("a tab whose lock failed, or was replaced by a later agent's, stays locked until it closes: only final validation unlocks", async () => {
  const tabs = [{ id: 7, url: LEVER, status: "complete" }, { id: 8, url: LEVER, status: "complete" }];
  const locks = locksWith([{ application_id: 4, tab_id: 8, set: true }], tabs, { known: { tabs: { 6: 2, 7: 4 } }, statuses: { 2: "failed", 4: "set" } });
  await locks.sync();
  assert.deepEqual([locks.ran, locks.stored["send-locks"], locks.posted], [[[EVERY_FRAME(8), "lock.js"]], { 7: LOCKED(4), 8: LOCKED(4) }, []]);
});

test("while applAI is stopped, or storage cannot be read, locks stay untouched (fail closed)", async () => {
  const known = { tabs: { 7: 3 } }, stopped = locksWith([], [{ id: 7, url: LEVER, status: "complete" }], { known });
  await syncLocks(async () => { throw new TypeError("Failed to fetch"); }, stopped.browser, known);
  assert.deepEqual([stopped.ran, known.tabs], [[], { 7: 3 }]);
  const fresh = { tabs: null }, broken = locksWith([], [{ id: 7, url: LEVER, status: "complete" }], { known: fresh });
  broken.browser.storage.local.get = async () => { throw new Error("storage unavailable"); };
  await broken.sync();
  assert.deepEqual([fresh.tabs, broken.stored, broken.ran], [null, {}, []]);
});

test("lock.js is answered from the locks: a locked tab's page stays locked, another's goes free, another sender gets nothing", async () => {
  const worker = await startWorker();
  try {
    globalThis.chrome.storage.local.get = async () => ({ "send-locks": { 7: 3 } });
    const answers = [];
    const ask = (sender) =>
      worker.listeners.message({ type: "applai-lock" }, sender, (answer) => answers.push([sender.tab?.id, answer]));
    assert.equal(ask({ id: "applai-extension", tab: { id: 7 } }), true);
    ask({ id: "applai-extension", tab: { id: 8 } });
    assert.equal(ask({ id: "another-extension", tab: { id: 7 } }), undefined);
    await worker.settle();
    globalThis.chrome.storage.local.get = async () => { throw new Error("storage unavailable"); };
    ask({ id: "applai-extension", tab: { id: 8 } });
    await worker.settle();
    assert.deepEqual(answers, [[7, { locked: true }], [8, { locked: false }], [8, { locked: true }]]);
  } finally { worker.done(); }
});

test("a locked tab closed is reported failed, and a tab that starts loading has the locks asked for at once", async () => {
  const worker = await startWorker();
  try {
    globalThis.chrome.storage.local.get = async () => ({ "send-locks": { 7: 3 } });
    worker.listeners.removed(7);
    worker.listeners.removed(8);
    await worker.settle();
    assert.deepEqual(worker.asked, ["/api/browser/locks/3/failure"]);
    worker.listeners.updated(9, { status: "loading" });
    await worker.settle();
    assert.deepEqual(worker.asked, ["/api/browser/locks/3/failure", "/api/browser/locks", "/api/browser/locks/3"]);
  } finally { worker.done(); }
});

test("a Chrome restart reports every stored lock failed before any sync, even if applAI was down at startup", async () => {
  const worker = await startWorker();
  try {
    let stored = { "send-locks": { 7: 3, 9: 4 } }, down = true;
    globalThis.chrome.storage.local.get = async (k) => ({ [k]: stored[k] });
    globalThis.chrome.storage.local.set = async (v) => { stored = { ...stored, ...v }; };
    globalThis.fetch = async (url) => {
      if (down) throw new TypeError("Failed to fetch");
      worker.asked.push(url.replace(APPLAI, ""));
      return Response.json([]);
    };
    worker.listeners.startup();
    worker.listeners.updated(7, { status: "loading" });
    await worker.settle();
    assert.deepEqual([stored["send-locks"], stored["send-locks-lost"], worker.asked], [{}, { 7: 3, 9: 4 }, []]);

    down = false;
    worker.listeners.updated(7, { status: "complete" });
    await worker.settle();
    assert.deepEqual(stored["send-locks-lost"], {});
    assert.deepEqual(worker.asked, ["/api/browser/locks/3/failure", "/api/browser/locks/4/failure", "/api/browser/locks"]);
  } finally { worker.done(); }
});

test("syncLocks propagates send: candidate as reads mode and re-runs lock.js on mode transitions", async () => {
  const known = { tabs: null }, tabs = [{ id: 7, url: LEVER, status: "complete" }, { id: 8, url: LEVER, status: "complete" }];
  const filled = locksWith([{ application_id: 3, tab_id: 7, set: true, send: "candidate" }, { application_id: 4, tab_id: 8, set: true }], tabs, { known });
  await filled.sync();
  assert.deepEqual([filled.stored["send-locks"], filled.ran], [
    { 7: LOCKED(3, true), 8: LOCKED(4, false) }, [[EVERY_FRAME(7), "lock.js"], [EVERY_FRAME(8), "lock.js"]],
  ]);
  const retry = locksWith([{ application_id: 3, tab_id: 7, set: true }], tabs, { known, statuses: { 4: "lifted" } });
  await retry.sync();
  assert.deepEqual([retry.stored["send-locks"], retry.ran], [
    { 7: LOCKED(3, false), 8: { ...LOCKED(4), lifted: true } }, [[EVERY_FRAME(7), "lock.js"], [EVERY_FRAME(8), "unlockPage"]],
  ]);
});

test("a copilot tab an agent works in keeps its hosts, and leaving them is reported once per change, never within them", async () => {
  const hosts = ["jobs.lever.co"], tabs = [{ id: 7, url: LEVER, status: "complete" }, { id: 8, url: LEVER, status: "complete" }];
  const locks = locksWith([{ application_id: 3, tab_id: 7, set: true, hosts }, { application_id: 4, tab_id: 8, set: true }], tabs);
  await locks.sync();
  assert.deepEqual(locks.stored["send-locks"], { 7: { ...LOCKED(3), hosts }, 8: LOCKED(4) });
  for (const [tabId, url] of [[7, `${LEVER}?page=2`], [8, "https://other.example.org/"], [9, "https://other.example.org/"],
    [7, "https://other.example.org/jobs"], [7, "chrome://newtab/"]]) {
    await tabLeft(tabId, url, locks.fetch, locks.browser, locks.known);
  }
  const left = ["/api/browser/locks/3/failure", { tab_id: 7, reason: "left_site" }];
  assert.deepEqual(locks.posted, [left, left]);
});

test("a locked tab's answer gives lock.js its application's allowed hosts, which no move off them reports", async () => {
  const allowed = ["carrieres.example.org"], away = "https://other.example.org/";
  const locks = locksWith([{ application_id: 3, tab_id: 7, set: true, allowed_hosts: allowed }], [{ id: 7, url: away, status: "complete" }]);
  await locks.sync();
  await tabLeft(7, away, locks.fetch, locks.browser, locks.known);
  assert.deepEqual([locks.stored["send-locks"], locks.posted], [{ 7: { ...LOCKED(3), allowedHosts: allowed } }, []]);
  const worker = await startWorker();
  try {
    globalThis.chrome.storage.local.get = async () => ({ "send-locks": { 7: { ...LOCKED(3), allowedHosts: allowed }, 8: LOCKED(4) } });
    const answers = [];
    for (const id of [7, 8]) {
      worker.listeners.message({ type: "applai-lock" }, { id: "applai-extension", tab: { id } }, (a) => answers.push(a));
    }
    await worker.settle();
    assert.deepEqual(answers, [{ locked: true, hosts: allowed }, { locked: true }]);
  } finally { worker.done(); }
});

test("a tab already off its hosts when they arrive is reported, and again at the next sync when the report failed", async () => {
  const hosts = ["jobs.lever.co"], known = { tabs: null };
  const tabs = [{ id: 7, url: "https://other.example.org/", status: "complete" }, { id: 8, url: LEVER, status: "complete" }];
  const locks = locksWith([{ application_id: 3, tab_id: 7, set: true, hosts }, { application_id: 4, tab_id: 8, set: true, hosts }], tabs, { known });
  let down = true;
  const fetch = async (url, options) => {
    if (down && url.endsWith("/failure")) { locks.posted.push([url.replace(APPLAI, ""), JSON.parse(options.body)]); throw new Error("down"); }
    return locks.fetch(url, options);
  };
  await syncLocks(fetch, locks.browser, known);
  down = false;
  await syncLocks(fetch, locks.browser, known);
  const left = ["/api/browser/locks/3/failure", { tab_id: 7, reason: "left_site" }];
  assert.deepEqual(locks.posted, [left, left]);
});

test("a tab whose URL changes is checked against its lock's hosts; its loading still asks for the locks", async () => {
  const worker = await startWorker();
  try {
    globalThis.chrome.storage.local.get = async () => ({ "send-locks": { 7: { ...LOCKED(3), hosts: ["jobs.lever.co"] } } });
    worker.listeners.updated(7, { url: LEVER });
    worker.listeners.updated(7, { url: "https://other.example.org/" });
    await worker.settle();
    assert.deepEqual(worker.asked, ["/api/browser/locks/3/failure"]);
  } finally { worker.done(); }
});

// Copilot (#628): the agent's tab group has a blank tab, which the hook reports to applAI.
const BLANK = { id: 50, url: "about:blank", status: "complete", groupId: 300 };
const COPILOT_FRAME = "applAI remplit cet onglet · Attends la fin pour modifier";

test("a copilot lock's group blank tab: the candidate's tab moves into its group, once; without one, nothing moves", async () => {
  const known = { tabs: null };
  const tabs = [{ id: 7, url: LEVER, status: "complete", groupId: -1 }, { id: 8, url: LEVER, status: "complete", groupId: -1 },
    { id: 9, url: LEVER, status: "complete", groupId: -1 }, BLANK, { id: 51, url: "about:blank", status: "complete", groupId: -1 }];
  const listed = [{ application_id: 3, tab_id: 7, set: true, group_tab_id: 50 }, { application_id: 4, tab_id: 8, set: true },
    { application_id: 5, tab_id: 9, set: true, group_tab_id: 51 }, { application_id: 6, tab_id: 10, set: true, group_tab_id: 52 }];
  const first = locksWith(listed, tabs, { known });
  await first.sync();
  const again = locksWith(listed, tabs, { known });
  await again.sync();
  assert.deepEqual([first.moved, again.moved], [[["group", 300, [7]]], []]);
  assert.deepEqual(again.stored["send-locks"][7], { ...LOCKED(3), group: 300, blanks: [50] });
});

test("once filled (send: candidate), the candidate's tab leaves the agent's group with tabs.ungroup, and keeps its lock", async () => {
  const known = { tabs: null };
  const tabs = [{ id: 7, url: LEVER, status: "complete", groupId: -1 }, { id: 8, url: LEVER, status: "complete", groupId: 400 }, BLANK];
  const filling = locksWith([{ application_id: 3, tab_id: 7, set: true, group_tab_id: 50, working: true, copilot: true }], tabs, { known });
  await filling.sync();
  tabs.splice(tabs.indexOf(BLANK), 1); // the agent closed the blank tab: the group stays, with the candidate's tab
  const filled = [{ application_id: 3, tab_id: 7, set: true, send: "candidate", group_tab_id: 50, copilot: true },
    { application_id: 4, tab_id: 8, set: true, send: "candidate", copilot: true }]; // a group of the candidate's own
  const done = locksWith(filled, tabs, { known });
  await done.sync();
  const later = locksWith(filled, tabs, { known });
  await later.sync();
  assert.deepEqual([filling.moved, done.moved, later.moved], [[["group", 300, [7]]], [["ungroup", 7]], []]);
  assert.deepEqual(later.stored["send-locks"], { 7: { ...LOCKED(3, true), group: 300, blanks: [50], copilot: true }, 8: { ...LOCKED(4, true), copilot: true } });
  assert.deepEqual(done.ran.filter(([, script]) => script !== "hideOverlay"), [[EVERY_FRAME(7), "lock.js"], [EVERY_FRAME(8), "lock.js"]]);
  assert.equal(tabs[1].groupId, 400);
});

test("while an agent works in a copilot tab, the tab shows the frame; it is removed once working turns false or the lock is gone", async () => {
  const known = { tabs: null };
  const tabs = [{ id: 7, url: LEVER, status: "complete" }, { id: 8, url: LEVER, status: "complete" }, { id: 9, url: LEVER, status: "complete" }];
  const frames = (locks) => locks.ran.filter(([, script]) => script.endsWith("Overlay"));
  const working = locksWith([{ application_id: 3, tab_id: 7, set: true, working: true }, { application_id: 4, tab_id: 8, set: true },
    { application_id: 5, tab_id: 9, set: true, working: true }], tabs, { known });
  await working.sync();
  const show = (tabId) => [{ tabId }, "showOverlay", [COPILOT_FRAME]];
  assert.deepEqual(frames(working), [show(7), show(9)]);
  assert.deepEqual(working.stored["send-locks"], { 7: { ...LOCKED(3), working: true }, 8: LOCKED(4), 9: { ...LOCKED(5), working: true } });
  const ended = locksWith([{ application_id: 3, tab_id: 7, set: true }, { application_id: 4, tab_id: 8, set: true }], tabs,
    { known, statuses: { 5: "failed" } });
  await ended.sync();
  assert.deepEqual(frames(ended), [[{ tabId: 7 }, "hideOverlay"], [{ tabId: 9 }, "hideOverlay"]]);
  assert.deepEqual(ended.stored["send-locks"], { 7: LOCKED(3), 8: LOCKED(4), 9: LOCKED(5) });
  const quiet = locksWith([{ application_id: 3, tab_id: 7, set: true }, { application_id: 4, tab_id: 8, set: true }], tabs,
    { known, statuses: { 5: "failed" } });
  await quiet.sync();
  assert.deepEqual(frames(quiet), []);
});

// Once its application is sent or dropped (#762), an agent's tab closes, with its group's blank tab.
const ENDED = { status: "lifted", tab_id: null, ended: true, hosts: ["jobs.lever.co"] };
const LIFTED = (applicationId, group) => ({ ...LOCKED(applicationId), lifted: true, ...(group === undefined ? {} : { group }) });
const AGENT_TAB = () => ({ id: 7, url: LEVER, status: "complete", groupId: 300 }); // in its agent's group

// Application 3's agent locks tab 7; final validation lifts it (two syncs); then applAI answers end.
async function validatedThen(end, tabs, meanwhile = () => {}) {
  const known = { tabs: null };
  await locksWith([{ application_id: 3, tab_id: 7, set: true }], tabs, { known }).sync();
  const validated = locksWith([], tabs, { known, statuses: { 3: "lifted" } });
  await validated.sync();
  await validated.sync();
  meanwhile();
  const ended = locksWith([], tabs, { known, statuses: { 3: end } });
  await ended.sync();
  return { validated, ended, known };
}

test("an agent's tab stays open and unlocked from final validation to the send, then the next sync closes it", async () => {
  const { validated, ended } = await validatedThen(ENDED, [AGENT_TAB()]);
  assert.deepEqual([validated.stored["send-locks"], validated.ran, validated.closed],
    [{ 7: LIFTED(3, 300) }, [[EVERY_FRAME(7), "unlockPage"]], []]);
  assert.deepEqual([ended.closed, ended.stored["send-locks"], ended.posted, ended.ran], [[7], {}, [], []]);
  const worker = await startWorker();
  try { // a page the tab loads before the send is not locked again
    globalThis.chrome.storage.local.get = async () => ({ "send-locks": validated.stored["send-locks"] });
    const answers = [];
    worker.listeners.message({ type: "applai-lock" }, { id: "applai-extension", tab: { id: 7 } }, (a) => answers.push(a));
    await worker.settle();
    assert.deepEqual(answers, [{ locked: false }]);
  } finally { worker.done(); }
});

test("an agent's tab dropped after final validation closes the same; one dropped while locked closes, never unlocked", async () => {
  const { ended } = await validatedThen(ENDED, [AGENT_TAB()]); // applAI answers dropped as sent
  assert.deepEqual([ended.closed, ended.stored["send-locks"]], [[7], {}]);
  const known = { tabs: null }, tabs = [{ id: 8, url: LEVER, status: "complete", groupId: 301 }];
  await locksWith([{ application_id: 4, tab_id: 8, set: true }], tabs, { known }).sync();
  const dropped = locksWith([], tabs, { known, statuses: { 4: ENDED } });
  await dropped.sync();
  assert.deepEqual([dropped.closed, dropped.ran, dropped.stored["send-locks"]], [[8], [], {}]);
});

test("the blank tab of the agent's group closes with it, even when Chrome hides its URL; no other tab does", async () => {
  // Chrome hides the URL of a blank tab, and of a chrome:// one, without the tabs permission.
  const tabs = [AGENT_TAB(), { id: 50, url: "about:blank", status: "complete", groupId: 300 },
    { id: 51, status: "complete", groupId: 300 }, // blank as the lock starts: no URL shown
    { id: 57, status: "complete", groupId: 300 }, // blank as the lock starts, then the candidate opens a web page in it
    { id: 58, status: "complete", groupId: 300 }, // blank as the lock starts, then dragged out of the group
    { id: 52, url: "https://www.example.org/", status: "complete", groupId: 300 },
    { id: 53, status: "loading", pendingUrl: "https://www.example.org/", groupId: 300 },
    { id: 54, url: "about:blank", status: "complete", groupId: 400 }, { id: 55, url: "about:blank", status: "complete", groupId: -1 }];
  const { validated, ended } = await validatedThen(ENDED, tabs, () => {
    tabs.push({ id: 56, status: "complete", groupId: 300 }); // a chrome:// page opened in the group once locked
    tabs.find((t) => t.id === 57).url = "https://www.example.org/";
    tabs.find((t) => t.id === 58).groupId = -1;
  });
  assert.deepEqual([validated.closed, ended.closed], [[], [7, 50, 51]]);
});

test("a tab the candidate took off the lock's hosts is never closed and no longer tracked; one still locked is unlocked", async () => {
  const tabs = [AGENT_TAB(), BLANK];
  const { ended, known } = await validatedThen(ENDED, tabs, () => { tabs[0].url = "https://www.example.org/actualites"; });
  assert.deepEqual([ended.closed, ended.ran, known.tabs], [[], [], {}]);
  const copilot = { tabs: null }, mine = [{ id: 8, url: LEVER, status: "complete", groupId: -1 }];
  await locksWith([{ application_id: 4, tab_id: 8, set: true, send: "candidate", copilot: true }], mine, { known: copilot }).sync();
  mine[0].url = "https://www.example.org/merci";
  const sent = locksWith([], mine, { known: copilot, statuses: { 4: ENDED } });
  await sent.sync();
  assert.deepEqual([sent.closed, sent.ran, copilot.tabs], [[], [[EVERY_FRAME(8), "unlockPage"]], {}]);
});

test("a copilot tab closes once sent, with its agent's blank tab; the candidate's own tabs never do", async () => {
  const known = { tabs: null };
  const tabs = [{ id: 7, url: LEVER, status: "complete", groupId: 400 }, // the candidate's, in a group of their own
    { id: 9, url: "about:blank", status: "complete", groupId: 400 }, { id: 10, status: "complete", groupId: 400 },
    { id: 8, url: LEVER, status: "complete", groupId: -1 }, BLANK];
  const listed = [{ application_id: 3, tab_id: 7, set: true, copilot: true, working: true }, // its group never reported
    { application_id: 4, tab_id: 8, set: true, copilot: true, working: true, group_tab_id: 50 }];
  await locksWith(listed, tabs, { known }).sync();
  await locksWith(listed.map(({ working, ...lock }) => ({ ...lock, send: "candidate" })), tabs, { known }).sync();
  const sent = locksWith([], tabs, { known, statuses: { 3: ENDED, 4: ENDED } });
  await sent.sync();
  assert.deepEqual([sent.closed, known.tabs], [[7, 8, 50], {}]);
});

test("a tab the candidate closed already: nothing fails, no lock failure is reported, its entry is dropped", async () => {
  const known = { tabs: { 7: LIFTED(3, 300), 8: LIFTED(4) } };
  const locks = locksWith([], [], { known, statuses: { 3: "lifted", 4: ENDED } });
  await locks.sync();
  assert.deepEqual([locks.posted, locks.closed, known.tabs], [[], [], {}]);
  const worker = await startWorker();
  try {
    globalThis.chrome.storage.local.get = async () => ({ "send-locks": { 7: LIFTED(3, 300) } });
    worker.listeners.removed(7);
    await worker.settle();
    assert.deepEqual(worker.asked, []);
  } finally { worker.done(); }
});

test("applAI stopped or answering an error: nothing is closed, and the entry is kept for the next sync", async () => {
  const entry = { 7: LIFTED(3, 300) }, known = { tabs: { ...entry } }, tabs = [AGENT_TAB()];
  const locks = locksWith([], tabs, { known, statuses: { 3: ENDED } });
  await syncLocks(async () => { throw new TypeError("Failed to fetch"); }, locks.browser, known);
  await syncLocks(async () => new Response(null, { status: 500 }), locks.browser, known);
  const failing = locksWith([], tabs, { known, statuses: { 3: 500 } });
  await failing.sync();
  assert.deepEqual([locks.closed, failing.closed, known.tabs], [[], [], entry]);
  await locks.sync();
  assert.deepEqual([locks.closed, known.tabs], [[7], {}]);
});

test("two overlapping syncs close an ended tab once, and neither drops the tab the other locked", async () => {
  const known = { tabs: null }, tabs = [AGENT_TAB(), { id: 9, url: LEVER, status: "complete" }];
  const locks = locksWith([], tabs, { known, statuses: { 3: ENDED } });
  locks.stored["send-locks"] = { 7: LIFTED(3, 300) };
  let lists = 0, reads = 0;
  const fetch = async (url, options) => (url === `${APPLAI}/api/browser/locks`
    ? Response.json(lists++ === 0 ? [] : [{ application_id: 5, tab_id: 9, set: true }])
    : locks.fetch(url, options));
  const origGet = locks.browser.storage.local.get;
  locks.browser.storage.local.get = async (k) => {
    const read = await origGet(k); // the later run reads the locks before the earlier one writes them
    return k === "send-locks" && reads++ === 1 ? new Promise((d) => setTimeout(() => d(read), 20)) : read;
  };
  await Promise.all([syncLocks(fetch, locks.browser, known), syncLocks(fetch, locks.browser, known)]);
  assert.deepEqual([locks.closed, known.tabs], [[7], { 9: LOCKED(5) }]);
});

test("after a Chrome restart, no tab is closed from an entry of the previous session, nor its lock reported failed", async () => {
  const worker = await startWorker();
  try {
    let stored = { "send-locks": { 7: LIFTED(3, 300), 9: LOCKED(4) } };
    const closed = [];
    globalThis.chrome.storage.local.get = async (k) => ({ [k]: stored[k] });
    globalThis.chrome.storage.local.set = async (v) => { stored = { ...stored, ...v }; };
    globalThis.chrome.tabs.get = async (id) => ({ id, url: LEVER, status: "complete", groupId: 300 }); // ids reused
    globalThis.chrome.tabs.remove = async (id) => { closed.push(id); };
    globalThis.fetch = async (url) => {
      worker.asked.push(url.replace(APPLAI, ""));
      return url.endsWith("/failure") ? new Response(null, { status: 204 }) : Response.json(url.endsWith("/locks/3") ? ENDED : []);
    };
    worker.listeners.startup();
    await worker.settle();
    worker.listeners.updated(7, { status: "complete" });
    await worker.settle();
    assert.deepEqual([closed, stored["send-locks"], worker.asked], [[], {}, ["/api/browser/locks/4/failure", "/api/browser/locks"]]);
  } finally { worker.done(); }
});

test("lockAnswer returns reads: true only for copilot candidate-send tabs and handles legacy numeric entries", async () => {
  const worker = await startWorker();
  try {
    globalThis.chrome.storage.local.get = async () => ({ "send-locks": { 7: LOCKED(3, true), 8: LOCKED(4, false), 9: 5 } });
    const answers = [];
    for (const id of [7, 8, 9, 10]) {
      worker.listeners.message({ type: "applai-lock" }, { id: "applai-extension", tab: { id } }, (a) => answers.push([id, a]));
    }
    await worker.settle();
    assert.deepEqual(answers, [[7, { locked: true, reads: true }], [8, { locked: true }], [9, { locked: true }], [10, { locked: false }]]);
  } finally { worker.done(); }
});

const COPILOT_PAGE = [{ label: "Ville", value: "Lyon 3e" }, { label: "CV", file: "CV_Jeanne_Dupont.pdf" }];

function copilotEnv({ locks = { 7: LOCKED(42, true) }, confirmedAfter = true, postStatus = 204, stored = {}, pending = new Map(), watching = new Set(), waitImpl, read = null, hang = false } = {}) {
  const calls = [];
  const chrome = {
    runtime: { getManifest: () => manifest },
    tabs: { get: async (id) => ({ id, status: "complete", url: LEVER }) },
    storage: { local: {
      get: async (k) => (k === null ? structuredClone(stored) : k in stored ? { [k]: structuredClone(stored[k]) } : {}),
      set: async (v) => calls.push(["store", Object.keys(v)]) && Object.assign(stored, structuredClone(v)),
      remove: async (k) => { delete stored[k]; },
    } },
    scripting: { executeScript: async ({ target, func }) => {
      calls.push(["run", target, func.name]);
      if (hang && func === readForm) return new Promise(() => {});
      return [{ result: func === isConfirmed ? confirmedAfter : func === readForm ? read : null }];
    } },
  };
  const fetch = async (url, init) => {
    calls.push([url, init]);
    if (postStatus === null) throw new TypeError("fetch failed");
    return new Response(null, { status: postStatus });
  };
  const wait = waitImpl ?? (async (ms) => { calls.push(["wait", ms]); });
  const known = { tabs: locks };
  const posts = () => calls.filter(([k]) => typeof k === "string" && k.startsWith(APPLAI));
  const runSend = (msg) => copilotSend(7, { url: LEVER, beforeText: "Form", ...msg }, fetch, chrome, wait, known, pending, watching);
  const save = () => saveEdits(fetch, chrome, wait, known, pending);
  return { calls, posts, runSend, save, chrome, fetch, known, stored, pending, watching };
}

test("copilotFields posts page fields for a reads tab and ignores non-reads tabs or offline applAI", async () => {
  const ok = copilotEnv();
  await copilotFields(7, COPILOT_PAGE, ok.fetch, ok.chrome, ok.known);
  assert.deepEqual(ok.posts(), [[`${APPLAI}/api/browser/copilot/42/fields`, { ...SENT, body: JSON.stringify({ fields: COPILOT_PAGE }) }]]);
  const locked = copilotEnv({ locks: { 7: LOCKED(42, false) } });
  await copilotFields(7, COPILOT_PAGE, locked.fetch, locked.chrome, locked.known);
  assert.deepEqual(locked.calls, []);
  const down = copilotEnv({ postStatus: null });
  await copilotFields(7, COPILOT_PAGE, down.fetch, down.chrome, down.known);
});

test("copilotSend posts fields then /sent on confirmation, read_error on read failure, and /unconfirmed otherwise", async () => {
  const ok = copilotEnv({ confirmedAfter: true });
  await ok.runSend({ fields: COPILOT_PAGE, readError: false });
  assert.deepEqual(ok.posts(), [
    [`${APPLAI}/api/browser/copilot/42/fields`, { ...SENT, body: JSON.stringify({ fields: COPILOT_PAGE }) }],
    [`${APPLAI}/api/browser/copilot/42/sent`, { ...SENT, body: JSON.stringify({ fields: COPILOT_PAGE }) }],
  ]);
  assert.deepEqual(ok.stored, {});
  const err = copilotEnv({ confirmedAfter: true });
  await err.runSend({ fields: null, readError: true });
  assert.deepEqual(err.posts(), [[`${APPLAI}/api/browser/copilot/42/sent`, { ...SENT, body: JSON.stringify({ read_error: true }) }]]);
  const unconf = copilotEnv({ confirmedAfter: false });
  await unconf.runSend({ fields: COPILOT_PAGE, readError: false });
  assert.deepEqual(unconf.posts(), [
    [`${APPLAI}/api/browser/copilot/42/fields`, { ...SENT, body: JSON.stringify({ fields: COPILOT_PAGE }) }],
    [`${APPLAI}/api/browser/copilot/42/unconfirmed`, { ...SENT, body: JSON.stringify({ fields: COPILOT_PAGE }) }],
  ]);
  const unconfErr = copilotEnv({ confirmedAfter: false });
  await unconfErr.runSend({ fields: null, readError: true });
  assert.deepEqual(unconfErr.posts(), [[`${APPLAI}/api/browser/copilot/42/unconfirmed`, { ...SENT, body: JSON.stringify({ read_error: true }) }]]);
});

test("copilotSend: a second click during the watch supersedes the first, which posts nothing stale", async () => {
  const stale = [{ label: "Ville", value: "Lyon" }];
  let release;
  const paused = new Promise((r) => { release = r; });
  const env = copilotEnv({ confirmedAfter: true, waitImpl: () => paused, locks: { 7: LOCKED(42, true) } });
  const first = env.runSend({ fields: stale });
  const second = env.runSend({ fields: COPILOT_PAGE });
  release();
  await Promise.all([first, second]);
  const sent = env.posts().filter(([u]) => u.endsWith("/sent"));
  assert.deepEqual(sent, [[`${APPLAI}/api/browser/copilot/42/sent`, { ...SENT, body: JSON.stringify({ fields: COPILOT_PAGE }) }]]);
  assert.equal(env.watching.size, 0);
});

test("copilotSend persists pending reports across restarts, flushes on retry, clears on 204/404/409, and deduplicates", async () => {
  for (const status of [204, 404, 409]) {
    const stored = {}, down = copilotEnv({ postStatus: null, stored });
    await down.runSend({ fields: COPILOT_PAGE, readError: false });
    assert.deepEqual(stored["copilot-send:42"], { path: "/sent", body: { fields: COPILOT_PAGE } });
    const up = copilotEnv({ postStatus: status, stored, pending: new Map() });
    await flushCopilotSends(up.fetch, up.chrome, up.pending, up.watching);
    assert.deepEqual(up.posts(), [[`${APPLAI}/api/browser/copilot/42/sent`, { ...SENT, body: JSON.stringify({ fields: COPILOT_PAGE }) }]]);
    assert.deepEqual(stored, {}, `cleared after ${status}`);
  }
  let release;
  const paused = new Promise((r) => { release = r; }), dup = copilotEnv({ confirmedAfter: false, waitImpl: () => paused });
  const runs = [dup.runSend({ fields: COPILOT_PAGE }), dup.runSend({ fields: COPILOT_PAGE })];
  release();
  await Promise.all(runs);
  assert.equal(dup.posts().filter(([u]) => u.endsWith("/unconfirmed")).length, 1);
});

test("worker rejects copilot messages from foreign senders or non-reads tabs and flushes pending reports on alarm", async () => {
  const worker = await startWorker();
  try {
    const stored = { "send-locks": { 7: LOCKED(42, true), 8: LOCKED(43, false) }, "copilot-send:99": { path: "/sent", body: { fields: COPILOT_PAGE } } };
    globalThis.chrome.storage.local.get = async (k) => (k === null ? structuredClone(stored) : { [k]: structuredClone(stored[k]) });
    globalThis.chrome.storage.local.remove = async (k) => { delete stored[k]; };
    const fieldsMsg = { type: "applai-copilot-fields", fields: COPILOT_PAGE };
    const sendMsg = { type: "applai-copilot-send", fields: COPILOT_PAGE, readError: false, url: LEVER, beforeText: "Form" };
    for (const sender of [{ id: "another-extension", tab: { id: 7 } }, { id: "applai-extension" }, { id: "applai-extension", tab: { id: 8 } }, { id: "applai-extension", tab: { id: 99 } }]) {
      worker.listeners.message(fieldsMsg, sender);
      worker.listeners.message(sendMsg, sender);
    }
    await worker.settle();
    assert.deepEqual(worker.asked, []);
    worker.listeners.message(fieldsMsg, { id: "applai-extension", tab: { id: 7 } });
    await worker.settle();
    assert.deepEqual(worker.asked, ["/api/browser/copilot/42/fields"]);
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();
    assert.ok(worker.asked.includes("/api/browser/copilot/99/sent"));
    assert.equal("copilot-send:99" in stored, false);
  } finally { worker.done(); }
});

const SAVE = (fields) => [`${APPLAI}/api/browser/copilot/42/saved`, { ...SENT, body: JSON.stringify({ fields }) }];

test("each minute it saves the fields of a copilot tab ready for the candidate, and of no other tab", async () => {
  const env = copilotEnv({ locks: { 7: LOCKED(42, true), 8: LOCKED(43, false) }, read: COPILOT_PAGE });
  await env.save();
  assert.deepEqual(env.posts(), [SAVE(COPILOT_PAGE)]);
  assert.deepEqual(env.calls.filter(([k]) => k === "run").map(([, target]) => target.tabId), [7]); // 8 is not read
});

test("a page that is left saves its fields before it goes, from a tab ready for the candidate only", async () => {
  const ok = copilotEnv();
  await copilotSaved(7, COPILOT_PAGE, ok.fetch, ok.chrome, ok.known, ok.pending);
  assert.deepEqual(ok.posts(), [SAVE(COPILOT_PAGE)]);
  const locked = copilotEnv({ locks: { 7: LOCKED(42, false) } });
  await copilotSaved(7, COPILOT_PAGE, locked.fetch, locked.chrome, locked.known, locked.pending);
  await copilotSaved(7, [], ok.fetch, ok.chrome, ok.known, ok.pending); // nothing to save
  assert.deepEqual([locked.calls, ok.posts().length], [[], 1]);
});

test("a save applAI does not take is kept and posted again the next minute, whoever the page is", async () => {
  const stored = {}, pending = new Map();
  const down = copilotEnv({ postStatus: null, stored, pending });
  await copilotSaved(7, COPILOT_PAGE, down.fetch, down.chrome, down.known, down.pending); // never throws
  assert.deepEqual(stored["copilot-saved:42"], [COPILOT_PAGE]);
  const later = [{ label: "Ville", value: "Lyon 2e" }];
  const stillDown = copilotEnv({ postStatus: 503, stored, pending, read: later });
  await stillDown.save();
  assert.deepEqual(stored["copilot-saved:42"], [COPILOT_PAGE, [{ ...later[0], file: undefined }]], "the earlier page is kept beside the newer one");

  const up = copilotEnv({ stored, pending: new Map(), read: null, locks: {} }); // a restart: the page is gone
  await up.save();
  assert.deepEqual(up.posts(), [SAVE(COPILOT_PAGE), SAVE(later)], "both pages, oldest first");
  assert.deepEqual(stored, {}, "cleared once applAI took them");
});

test("a save applAI refuses is not posted again; one it cannot read in 2 s saves nothing and blocks nothing", async () => {
  for (const status of [404, 409, 422]) {
    const stored = { "copilot-saved:42": COPILOT_PAGE }, env = copilotEnv({ postStatus: status, stored, locks: {} });
    await env.save();
    assert.deepEqual([env.posts().length, stored], [1, {}], `${status}`);
  }
  const slow = copilotEnv({ hang: true, waitImpl: async () => {} });
  await slow.save(); // resolves: the read never ends, the 2 s wait does
  assert.deepEqual(slow.posts(), []);
});

test("worker saves a copilot tab's fields only from its own content script", async () => {
  const worker = await startWorker();
  try {
    globalThis.chrome.storage.local.get = async (k) => (k === null ? {} : { "send-locks": { 7: LOCKED(42, true), 8: LOCKED(43, false) } });
    const message = { type: "applai-copilot-saved", fields: COPILOT_PAGE };
    for (const sender of [{ id: "another-extension", tab: { id: 7 } }, { id: "applai-extension" }, { id: "applai-extension", tab: { id: 8 } }]) {
      worker.listeners.message(message, sender);
    }
    await worker.settle();
    assert.deepEqual(worker.asked, []);
    worker.listeners.message(message, { id: "applai-extension", tab: { id: 7 } });
    await worker.settle();
    assert.deepEqual(worker.asked, ["/api/browser/copilot/42/saved"]);
  } finally { worker.done(); }
});

test("the minute's round saves the candidate's edits", async () => {
  const worker = await startWorker();
  try {
    globalThis.chrome.storage.local.get = async (k) => (k === null ? {} : { "send-locks": { 7: LOCKED(42, true) } });
    globalThis.chrome.tabs.get = async (id) => ({ id, status: "complete", url: LEVER });
    globalThis.chrome.scripting.executeScript = async ({ func }) => [{ result: func === readForm ? COPILOT_PAGE : null }];
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();
    assert.ok(worker.asked.includes("/api/browser/copilot/42/saved"));
  } finally { worker.done(); }
});
