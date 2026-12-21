// readApplyPages: the LinkedIn, JobTeaser and Welcome to the Jungle offer pages applAI asks for, fetched
// with the browser's session; run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { readApplyPages } from "./background.js";
import { APPLAI } from "./background/connection.js";

const LINKEDIN = "https://www.linkedin.com/jobs/view/4100000000";
const OFFER = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/4521-data-engineer";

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
