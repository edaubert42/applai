// checkSessions: whether Chrome is signed in to the sites applAI names, and what a LinkedIn page read says of it;
// run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { APPLAI } from "./connection.js";
import { ASKED, chromeWith, LINKEDIN, plain, SENT } from "./fakes.test.js";
import { readApplyPages, readPages } from "./reads.js";
import { checkSessions, pageAddress } from "./sessions.js";

const SESSIONS = `${APPLAI}/api/browser/sessions`;
const JOBTEASER = { site: "alert_jobteaser", url: "https://www.jobteaser.com/fr/dashboard", sign_in: "https://www.jobteaser.com/fr/users/sign_in" };
const HELLOWORK = {
  site: "alert_hellowork",
  url: "https://www.hellowork.com/fr-fr/candidat/mon-profil.html",
  sign_in: "https://www.hellowork.com/fr-fr/candidat/connexion-inscription.html",
};

// applAI names site; the page's fetch answers page(), and its tab shows the addresses of tab, one a second, the last one on.
async function check(site, { page, tab = [], status } = {}) {
  const calls = [];
  const chrome = chromeWith(calls, { status });
  let seconds = 0;
  chrome.scripting.executeScript = async ({ func }) => {
    if (func !== pageAddress) return [];
    const at = tab[Math.min(seconds++, tab.length - 1)];
    if (at === undefined) throw new Error("Frame was removed"); // between two pages
    return [{ result: at }];
  };
  const fetch = async (url, init) => {
    calls.push([url, init]);
    if (url === SESSIONS) return init.method ? new Response(null, { status: 204 }) : Response.json([site]);
    return page();
  };
  const before = Date.now();
  await checkSessions(fetch, chrome, async () => {});
  const posts = calls.filter(([url, init]) => url === SESSIONS && init.method).map(([, init]) => init);
  assert.equal(posts.length, 1);
  assert.deepEqual({ ...posts[0], body: null }, { ...SENT, body: null });
  const { started, ...body } = JSON.parse(posts[0].body);
  assert.ok(started >= before && started <= Date.now());
  return { body, seconds, calls: plain(calls) };
}

const landed = (url, status = 200) => () => ({ ok: status === 200, status, redirected: true, url, text: async () => assert.fail("the page is not read") });

test("a site that serves a fetch is asked once with Chrome's session, and the address it ends on is posted, never the page", async () => {
  for (const end of [JOBTEASER.sign_in, JOBTEASER.url]) {
    const { body, calls } = await check(JOBTEASER, { page: landed(`${end}?next=%2Ffr%2Fdashboard#top`) });

    assert.deepEqual(body, { site: "alert_jobteaser", url: end });
    assert.deepEqual(calls[0], [SESSIONS, ASKED]);
    assert.equal(calls[1][0], JOBTEASER.url);
    assert.equal(calls[1][1].credentials, "include");
    assert.ok(calls[1][1].signal instanceof AbortSignal); // no answer in time
    assert.equal(calls.length, 3); // no tab
  }
});

test("a check that ends anywhere else, on an error or on nothing is a failure, with no address", async () => {
  const ends = [
    landed("https://www.jobteaser.com/fr/profiles/jeanne-dupont"), // it may name the account
    landed(JOBTEASER.sign_in, 403), landed(JOBTEASER.url, 403), landed(""),
    () => { throw new DOMException("timed out", "TimeoutError"); },
  ];
  for (const page of ends) assert.deepEqual((await check(JOBTEASER, { page })).body, { site: "alert_jobteaser" });
});

test("a site that refuses a fetch is read in an inactive tab, closed after, until its script went to the sign-in page", async () => {
  const { body, seconds, calls } = await check(HELLOWORK, { tab: [HELLOWORK.url, undefined, null, HELLOWORK.sign_in] });

  assert.deepEqual(body, { site: "alert_hellowork", url: HELLOWORK.sign_in });
  assert.equal(seconds, 4);
  assert.deepEqual(calls.slice(1, 3), [["open", { url: HELLOWORK.url, active: false }], ["close", 3]]);
  assert.equal(calls.length, 4); // the page is never fetched, and no other script runs in it
});

test("a tab is signed in only when it still shows the page asked after 15 s; a wall, or no load, is a failure", async () => {
  const { body, seconds } = await check(HELLOWORK, { tab: [null, HELLOWORK.url] }); // a challenge passed
  assert.deepEqual([body, seconds], [{ site: "alert_hellowork", url: HELLOWORK.url }, 15]);

  for (const options of [{ tab: [null] }, { tab: [HELLOWORK.url, undefined] }, { status: "loading" }]) {
    assert.deepEqual((await check(HELLOWORK, options)).body, { site: "alert_hellowork" });
  }
});

test("a page's address is read without its query, and only when the site answered 200: a captcha's wall does not", () => {
  const at = (responseStatus) => pageAddress(
    { origin: "https://www.hellowork.com", pathname: "/fr-fr/candidat/mon-profil.html/" },
    { getEntriesByType: (type) => (type === "navigation" ? [{ responseStatus }] : []) },
  );
  assert.equal(at(200), HELLOWORK.url);
  assert.deepEqual([403, 405, 202, 0].map(at), [null, null, null, null]);
});

test("a site applAI names off the manifest's hosts is never opened, and applAI not running checks nothing", async () => {
  const { body, calls } = await check({ site: "alert_wttj", url: "https://www.example.org/", sign_in: "https://www.example.org/login" });
  assert.deepEqual([body, calls.some(([kind]) => kind === "open")], [{ site: "alert_wttj" }, false]);

  const none = [];
  await checkSessions(async (url) => { none.push(url); throw new Error("down"); }, chromeWith([]), async () => {});
  assert.deepEqual(none, [SESSIONS]);
});

// What the LinkedIn page read by each reader, landing on url, tells of the session.
async function told(url, { ok = true, redirected = true } = {}) {
  const posts = [];
  const readers = [[readPages, "pages", "offer_id"], [readApplyPages, "apply-links", "application_id"]];
  for (const [read, route, id] of readers) {
    const asked = [];
    await read(async (address, init) => {
      asked.push(address);
      if (address === `${APPLAI}/api/browser/${route}`) return Response.json([{ [id]: 7, url: LINKEDIN }]);
      if (address === LINKEDIN) return { ok, status: ok ? 200 : 429, redirected, url, text: async () => "<html></html>" };
      if (address === SESSIONS) posts.push(JSON.parse(init.body));
      return new Response(null, { status: 204 });
    });
    assert.equal(asked.filter((address) => address.includes("linkedin.com")).length, 1); // no request of its own
  }
  assert.ok(posts.every(({ started }) => Number.isInteger(started)));
  return posts.map(({ site, url: at }) => [site, at]);
}

test("a LinkedIn page read says Chrome is signed in there, and one that lands on its sign-in page that it is not", async () => {
  assert.deepEqual(await told(LINKEDIN, { redirected: false }), Array(2).fill(["alert_linkedin", LINKEDIN]));
  for (const page of ["login", "uas/login", "authwall"]) {
    const at = `https://www.linkedin.com/${page}`;
    assert.deepEqual(await told(`${at}?session_redirect=%2Fjobs`), Array(2).fill(["alert_linkedin", at]));
  }
});

test("a LinkedIn page that was not read, and is no sign-in page, tells nothing", async () => {
  const others = ["https://fr.linkedin.com/jobs/view/data-engineer-4100000000", "https://www.linkedin.com/checkpoint/challenge",
    "https://www.linkedin.com/login-help", "https://www.linkedin.com.example.org/login"];
  for (const url of others) assert.deepEqual(await told(url), [], url);
  assert.deepEqual(await told(LINKEDIN, { ok: false, redirected: false }), []);
});
