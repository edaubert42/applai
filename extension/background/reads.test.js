// readPages and readApplyPages: the offer pages applAI asks for, read with the browser's session, fetched or in
// an inactive tab; run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { readHtml } from "../forms.js";
import { APPLAI } from "./connection.js";
import { ASKED, chromeWith, LINKEDIN, OFFER, plain, SENT } from "./fakes.test.js";
import { readApplyPages, readPages } from "./reads.js";

async function readWith(pages, status = 200) {
  const calls = [];
  await readPages(async (url, options) => {
    calls.push([url, options]);
    if (url === `${APPLAI}/api/browser/pages`) return Response.json(pages);
    return new Response(url.startsWith(APPLAI) ? null : `<html>${url}</html>`, { status });
  });
  return calls.filter(noSession);
}

// What a LinkedIn page says of its session is sessions.test.js's.
const noSession = ([url]) => url !== `${APPLAI}/api/browser/sessions`;

test("it reports a page that fails to applAI, which asks for it again after the next scan", async () => {
  const report = { method: "POST", headers: { "Content-Type": "application/json" } };

  assert.deepEqual(await readWith([{ offer_id: 7, url: OFFER }], 403), [
    [`${APPLAI}/api/browser/pages`, {}],
    [OFFER, { credentials: "include" }],
    [`${APPLAI}/api/browser/pages/7/failure`, { ...report, body: JSON.stringify({ status: 403 }) }],
  ]);
});

test("it fetches a Welcome to the Jungle offer's page with the browser's session, and posts its HTML", async () => {
  const wttj = "https://www.welcometothejungle.com/fr/companies/givre-energie/jobs/data-engineer_paris";
  const calls = await readWith([{ offer_id: 9, url: wttj }]);

  assert.deepEqual(calls.map(([url]) => url), [`${APPLAI}/api/browser/pages`, wttj, `${APPLAI}/api/browser/pages/9`]);
});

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
  "https://www.hellowork.com/fr-fr/emplois/4242.html",
  "https://www.efinancialcareers.fr/emploi-France-Paris-Data_Engineer.id25000001",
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

const COMPANY = "https://carrieres.pivoine.example.org/offres/data-engineer"; // off the fixed hosts

// readPages with these pages listed, in a Chrome whose tabs end at landed (the offer's URL by default).
async function readListed(listed, landed = (url) => url) {
  const calls = [];
  const chrome = chromeWith(calls);
  const get = chrome.tabs.get, opened = new Map();
  chrome.tabs.create = async (options) => calls.push(["open", options]) && opened.set(3, options.url) && { id: 3, windowId: 1, groupId: -1 };
  chrome.tabs.get = async (id) => ({ ...(await get(id)), url: landed(opened.get(id)) });
  chrome.scripting.executeScript = async ({ target, func }) =>
    func === readHtml ? calls.push(["run", target]) && [{ result: DRAWN }] : [];
  await readPages(
    async (url, init) => {
      calls.push([url, init]);
      return url === `${APPLAI}/api/browser/pages` ? Response.json(listed) : new Response(null, { status: 204 });
    },
    chrome,
    async () => {},
  );
  return plain(calls);
}

test("a page applAI flags in_tab is read in an inactive tab whatever its https host, and its HTML posted", async () => {
  assert.deepEqual(await readListed([{ offer_id: 7, url: COMPANY, in_tab: true }]), [
    [`${APPLAI}/api/browser/pages`, ASKED],
    ["open", { url: COMPANY, active: false }],
    ["run", { tabId: 3 }],
    ["close", 3],
    [`${APPLAI}/api/browser/pages/7`, { ...SENT, body: JSON.stringify({ html: DRAWN }) }],
  ]);
});

test("a page off the fixed hosts without the in_tab flag, or not https, is never read", async () => {
  const listed = [
    { offer_id: 7, url: COMPANY },
    { offer_id: 8, url: COMPANY, in_tab: false },
    { offer_id: 9, url: COMPANY.replace("https:", "http:"), in_tab: true },
    { offer_id: 10, url: "file:///etc/passwd", in_tab: true },
    { offer_id: 11, url: "not a url", in_tab: true },
  ];

  assert.deepEqual(await readListed(listed), [[`${APPLAI}/api/browser/pages`, ASKED]]);
});

test("a tab flagged in_tab that ends off the offer is a failure, its HTML never posted", async () => {
  for (const landed of [
    "https://carrieres.pivoine.example.org/connexion", // a sign-in page of the site
    "https://www.example.org/offres/data-engineer", // another host
    undefined, // a URL Chrome does not give
  ]) {
    assert.deepEqual((await readListed([{ offer_id: 7, url: COMPANY, in_tab: true }], () => landed)).slice(-2), [
      ["close", 3],
      [`${APPLAI}/api/browser/pages/7/failure`, { ...SENT, body: JSON.stringify({}) }],
    ]);
  }
});

test("a page answering 200 without a redirect, or redirected within the offer's path, posts its HTML", async () => {
  const html = JSON.stringify({ html: "<html>Connexion</html>" });
  for (const calls of [await readRedirected(OFFER, false), await readRedirected(`${OFFER}/`)]) {
    assert.equal(calls[2][0], `${APPLAI}/api/browser/pages/7`);
    assert.equal(calls[2][1].body, html);
  }
});

// readApplyPages: the LinkedIn, JobTeaser and Welcome to the Jungle offer pages applAI asks for, fetched
// with the browser's session.

// readApplyPages with a LinkedIn page asked for; answer(url) is the page's fetch, or throws.
async function readApplyWith(answer, listed = [{ application_id: 3, url: LINKEDIN }]) {
  const calls = [];
  await readApplyPages(async (url, options) => {
    calls.push([url, options]);
    if (url === `${APPLAI}/api/browser/apply-links`) return Response.json(listed);
    return url.startsWith(APPLAI) ? new Response(null, { status: 204 }) : answer(url);
  });
  return calls.filter(noSession);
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
