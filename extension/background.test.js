// The extension's loop with fetch mocked, run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { APPLAI, clickApplyPages, fillForms, readApplyPages, readForms, readPages, reportTabs, resumeOnLoad, sendForms, syncLocks, unlockPage } from "./background.js";
import { fillForm, filledInView } from "./fill.js";
import { readForm, readHtml, readText } from "./forms.js";
import manifest from "./manifest.json" with { type: "json" };
import { hideOverlay, showOverlay, showSignIn } from "./overlay.js";
import { clickApply, signInShown, turnPage, workdayStep } from "./pages.js";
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

test("it reports a page that fails to ApplAI, which asks for it again after the next scan", async () => {
  const report = { method: "POST", headers: { "Content-Type": "application/json" } };

  assert.deepEqual(await readWith([{ offer_id: 7, url: OFFER }], 403), [
    [`${APPLAI}/api/browser/pages`, {}],
    [OFFER, { credentials: "include" }],
    [`${APPLAI}/api/browser/pages/7/failure`, { ...report, body: JSON.stringify({ status: 403 }) }],
  ]);
});

test("it asks ApplAI, fetches each page with the browser's session, and posts its HTML", async () => {
  const html = JSON.stringify({ html: `<html>${OFFER}</html>` });
  const headers = { "Content-Type": "application/json" };

  assert.deepEqual(await readWith([{ offer_id: 7, url: OFFER }]), [
    [`${APPLAI}/api/browser/pages`, {}],
    [OFFER, { credentials: "include" }],
    [`${APPLAI}/api/browser/pages/7`, { method: "POST", headers, body: html }],
  ]);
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

test("it fetches no page ApplAI lists outside LinkedIn and JobTeaser", async () => {
  const other = [
    { application_id: 3, url: "https://evil.example.org/jobs/1" },
    { application_id: 4, url: "http://www.linkedin.com/jobs/view/1" },
    { application_id: 5, url: "http://ecole-des-tilleuls.jobteaser.com/fr/job-offers/1" },
    { application_id: 6, url: "https://jobteaser.com.evil.example.org/fr/job-offers/1" },
  ];

  assert.deepEqual(await readApplyWith(() => new Response("x"), other), [[`${APPLAI}/api/browser/apply-links`, {}]]);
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
async function readRedirected(finalUrl, redirected = true) {
  const calls = [];
  await readPages(async (url, options) => {
    calls.push([url, options]);
    if (url === `${APPLAI}/api/browser/pages`) return Response.json([{ offer_id: 7, url: OFFER }]);
    if (url !== OFFER) return new Response(null, { status: 204 });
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

const GOOGLE = "https://www.google.fr/search?q=data+engineer&ibp=htl%3Bjobs";
const DRAWN = "<html>Postuler sur Lever</html>"; // the jobs Google's script draws, a fetch never sees

async function readGoogle(options) {
  const calls = [];
  const chrome = chromeWith(calls, options);
  chrome.scripting.executeScript = async ({ target, func }) =>
    func === readHtml ? calls.push(["run", target]) && [{ result: DRAWN }] : [];
  await readPages(
    async (url, init) => {
      calls.push([url, init]);
      return url === `${APPLAI}/api/browser/pages` ? Response.json([{ offer_id: 7, url: GOOGLE }]) : new Response(null, { status: 204 });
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

test("a page answering 200 without a redirect, or redirected within the offer's path, posts its HTML", async () => {
  const html = JSON.stringify({ html: "<html>Connexion</html>" });
  for (const calls of [await readRedirected(OFFER, false), await readRedirected(`${OFFER}/`)]) {
    assert.equal(calls[2][0], `${APPLAI}/api/browser/pages/7`);
    assert.equal(calls[2][1].body, html);
  }
});

test("it fetches no page outside JobTeaser and Google, whatever ApplAI asks", async () => {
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

// Chrome's tabs and scripting, mocked: a tab with this status, a form with these fields and text.
function chromeWith(calls, { status = "complete", fields = FIELDS, text = "", groups = [] } = {}) {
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
        (func === signInShown && [{ result: false }]) || // no sign-in page: not logged
        fake.overlay(target.tabId, func) ||
        (calls.push(["run", target, func, ...(args ? [args] : [])]) && [{ result: func === readText ? text : fields }]),
    },
  };
}

async function readFormsWith(forms, options, answer = 204) {
  const calls = [];
  await readForms(
    async (url, init) => {
      calls.push([url, init]);
      if (url === `${APPLAI}/api/browser/forms`) return Response.json(forms);
      return new Response(null, { status: url.endsWith("/failure") ? 204 : answer });
    },
    chromeWith(calls, options),
    async () => {}, // no real wait
  );
  return plain(calls);
}

test("it opens each form in an inactive tab, reads it there, closes the tab and posts its fields", async () => {
  assert.deepEqual(await readFormsWith([{ application_id: 5, url: LEVER }]), [
    [`${APPLAI}/api/browser/forms`, ASKED],
    ["open", { url: LEVER, active: false }],
    ["run", { tabId: 3 }, readForm],
    ["run", { tabId: 3 }, turnPage, [false]], // whether its page turns: no, it is read at once
    ["close", 3],
    [`${APPLAI}/api/browser/forms/5`, { ...SENT, body: JSON.stringify({ fields: FIELDS }) }],
  ]);
});

test("it reports a failure when ApplAI refuses the fields, so the form is not opened every minute", async () => {
  const calls = await readFormsWith([{ application_id: 5, url: LEVER }], {}, 422);

  assert.deepEqual(calls.slice(-2), [
    [`${APPLAI}/api/browser/forms/5`, { ...SENT, body: JSON.stringify({ fields: FIELDS }) }],
    [`${APPLAI}/api/browser/forms/5/failure`, { ...SENT, body: JSON.stringify({ reason: "not_read" }) }],
  ]);
});

test("a form whose capture never ends is reported not_read after 90 s, once, and the next form is read", async () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const calls = [];
    const chrome = chromeWith(calls);
    const real = chrome.scripting.executeScript;
    chrome.scripting.executeScript = (job) =>
      job.func === readForm && job.target.tabId === 3 ? new Promise(() => {}) : real(job); // the first form's tab
    const forms = [{ application_id: 5, url: LEVER }, { application_id: 6, url: LEVER }];
    const posted = () => calls.filter(([url]) => String(url).includes("/forms/")).map(([url]) => url.replace(APPLAI, ""));
    const settle = () => new Promise((resolve) => setImmediate(resolve));

    const reading = readForms(async (url) => {
      calls.push([url]);
      return url === `${APPLAI}/api/browser/forms` ? Response.json(forms) : new Response(null, { status: 204 });
    }, chrome, async () => {});
    await settle();
    mock.timers.tick(89_999);
    await settle();
    assert.deepEqual(posted(), [], "still reading before 90 s");

    mock.timers.tick(1);
    await reading;
    assert.deepEqual(posted(), ["/api/browser/forms/5/failure", "/api/browser/forms/6"]);
    assert.equal(calls.filter(([url]) => url.includes("/fills")).length, 0, "nothing filled");
  } finally { mock.timers.reset(); }
});

test("it opens no form outside its hosts, and reports a form that does not load", async () => {
  const outside = await readFormsWith([{ application_id: 5, url: "https://jobs.example.org/5" }]);
  const loading = await readFormsWith([{ application_id: 6, url: LEVER }], { status: "loading" });

  assert.deepEqual(outside, [
    [`${APPLAI}/api/browser/forms`, ASKED],
    [`${APPLAI}/api/browser/forms/5/failure`, { ...SENT, body: JSON.stringify({ reason: "not_allowed" }) }],
  ]);
  assert.deepEqual(loading.slice(1), [
    ["open", { url: LEVER, active: false }],
    ["close", 3],
    [`${APPLAI}/api/browser/forms/6/failure`, { ...SENT, body: JSON.stringify({ reason: "not_loaded" }) }],
  ]);
});

test("a form with no control it knows sends the page's text, and only reads in the page", async () => {
  const text = "Pivoine Analytics recrute. Nom complet * CV * Envoyer";
  const calls = await readFormsWith([{ application_id: 5, url: LEVER }], { fields: [], text });

  assert.deepEqual(calls.slice(1), [
    ["open", { url: LEVER, active: false }],
    ["run", { tabId: 3 }, readForm],
    ["run", { tabId: 3 }, readForm],
    ["run", { tabId: 3 }, readForm],
    ["run", { tabId: 3 }, readText],
    ["run", { tabId: 3 }, turnPage, [false]],
    ["close", 3],
    [`${APPLAI}/api/browser/forms/5`, { ...SENT, body: JSON.stringify({ fields: [], text }) }],
  ]);
  // Only the two readers run in the page, and turnPage told not to click; that none dispatches
  // an input, click or submit event is tested on fictional pages by the frontend
  // (frontend/src/extension-forms.test.ts, extension-pages.test.ts).
  const run = new Set(calls.filter(([kind]) => kind === "run").map(([, , func]) => func));
  assert.deepEqual(run, new Set([readForm, readText, turnPage]));
});

const PLAN = [
  { field: 0, label: "Nom complet", kind: "fill", value: "Camille Moreau" },
  { field: 1, label: "CV", kind: "attach", value: "cv" },
];
const FILLED = [{ field: 0, value: "Camille Moreau" }, { field: 1, file: "cv.pdf" }];

// open: the tabs of the ApplAI group, as Chrome lists them; focusError: the tab or the window cannot be shown.
// inView: the first control filled is in the window once the tab is shown (filledInView).
function fillChromeWith(calls, { status = "complete", filled = FILLED, captureError = false, throws = false, groups = [], noGroups = false, open = [], focusError = false, inView = true } = {}) {
  const fake = faked(calls, { groups: open.length ? [{ id: 100, windowId: 1, title: "ApplAI" }, ...groups] : groups });
  let opened = 8;
  return {
    runtime: { getManifest: () => manifest },
    tabGroups: noGroups ? undefined : fake.tabGroups, // as a Chrome without the permission
    storage: { local: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
    tabs: {
      ...fake.tabs,
      create: async (options) => calls.push(["open", options]) && { id: ++opened, windowId: 1, groupId: -1 },
      get: async (id) => ({ id, status, windowId: 1, groupId: fake.groupOf(id) }),
      query: async (where) => (where.active ? [{ id: 1, active: true, windowId: 1 }] : open),
      update: async (id, props) => {
        if (focusError && open.some((t) => t.id === id)) throw new Error("no such tab");
        return calls.push(["update", id, props]) && { id };
      },
      captureVisibleTab: async (windowId, opts) => {
        calls.push(["capture", windowId, opts]);
        if (captureError) throw new Error("minimized");
        return "data:image/png;base64,iVBORw0KGgo=";
      },
      remove: async (id) => calls.push(["close", id]),
    },
    windows: {
      update: async (id, props) => {
        if (focusError) throw new Error("no such window");
        return calls.push(["window", id, props]);
      },
    },
    scripting: {
      executeScript: async ({ target, func, args }) => {
        if (func === signInShown) return [{ result: false }]; // no sign-in page: not logged
        if (func === filledInView) return calls.push(["view", target.tabId]) && [{ result: inView }];
        if (fake.overlay(target.tabId, func)) return [{ result: null }];
        calls.push(["run", target, func, args]);
        if (throws) throw new Error("tab crashed");
        return [{ result: filled }];
      },
    },
  };
}

async function fillFormsWith(fills, options = {}) {
  const calls = [];
  await fillForms(
    async (url, init) => {
      calls.push([url, init]);
      if (url === `${APPLAI}/api/browser/fills`) return Response.json(fills);
      if (url.includes("/files/cv")) {
        return new Response(new Uint8Array([37, 80, 68, 70]), {
          status: 200,
          headers: { "Content-Type": "application/pdf", "Content-Disposition": 'attachment; filename="cv.pdf"' },
        });
      }
      return new Response(null, { status: 204 });
    },
    fillChromeWith(calls, options),
    async () => {},
  );
  return plain(calls);
}

test("fillForms fetches files, fills, captures screenshot, leaves tab open, and posts state", async () => {
  const calls = await fillFormsWith([{ application_id: 12, url: LEVER, actions: PLAN }]);
  assert.equal(calls.some(([kind]) => kind === "close"), false);
  const run = calls.find(([kind]) => kind === "run");
  assert.equal(run[2], fillForm);
  assert.deepEqual(run[3][0], PLAN);
  assert.equal(run[3][1].cv.name, "cv.pdf");
  assert.equal(run[3][1].cv.base64, Buffer.from("%PDF").toString("base64"));
  assert.deepEqual(calls.filter(([k]) => k === "update" || k === "capture"), [
    ["update", 9, { active: true }], ["capture", 1, { format: "png" }], ["update", 1, { active: true }],
  ]);
  assert.deepEqual(calls.at(-1), [
    `${APPLAI}/api/browser/fills/12`, { ...SENT, body: JSON.stringify({ fields: FILLED, screenshot: "iVBORw0KGgo=" }) },
  ]);
});

const OPEN_TAB = { id: 7, windowId: 3, groupId: 100, url: `${LEVER}/` }; // a trailing slash is the same form
const RESUME = [{ application_id: 12, url: LEVER, actions: PLAN, again: true }];

test("resuming a form whose tab is open in the group makes it active and focuses its window, filling nothing", async () => {
  const calls = await fillFormsWith(RESUME, { open: [{ id: 6, windowId: 3, groupId: 100, url: "https://jobs.lever.co/other" }, OPEN_TAB] });

  assert.deepEqual(calls.filter(([k]) => ["open", "close", "run", "capture", "update", "window"].includes(k)), [
    ["update", 7, { active: true }], ["window", 3, { focused: true }],
  ]);
  assert.deepEqual(calls.at(-1), [`${APPLAI}/api/browser/fills/12/brought-forward`, { ...SENT, body: "{}" }]);
});

test("a tab outside the ApplAI group is not the form's tab: resuming fills in a new tab", async () => {
  const calls = await fillFormsWith(RESUME, { open: [{ ...OPEN_TAB, groupId: -1 }, { id: 8, windowId: 3, groupId: 100, url: "https://jobs.lever.co/other" }] });

  assert.equal(calls.filter(([k]) => k === "open").length, 1);
  assert.equal(calls.at(-1)[0], `${APPLAI}/api/browser/fills/12`);
});

test("resuming a form whose tab is closed fills it in a new tab, which is active and focused once filled", async () => {
  const calls = await fillFormsWith(RESUME);

  assert.deepEqual(calls.filter(([k]) => k === "open"), [["open", { url: LEVER, active: false }]]);
  assert.equal(calls.some(([k]) => k === "close"), false);
  assert.deepEqual(calls.filter(([k]) => k === "update" || k === "capture" || k === "window").slice(-3), [
    ["update", 1, { active: true }], ["update", 9, { active: true }], ["window", 1, { focused: true }],
  ]);
  assert.deepEqual(calls.at(-1), [`${APPLAI}/api/browser/fills/12`, { ...SENT, body: JSON.stringify({ fields: FILLED, screenshot: "iVBORw0KGgo=" }) }]);
});

test("a first fill leaves its tab where it is: neither active nor focused", async () => {
  const calls = await fillFormsWith([{ application_id: 12, url: LEVER, actions: PLAN }]);

  assert.deepEqual(calls.filter(([k]) => k === "window"), []);
});

test("a tab that cannot be shown is reported as a failure, and opens no second tab", async () => {
  const calls = await fillFormsWith(RESUME, { open: [OPEN_TAB], focusError: true });

  assert.equal(calls.some(([k]) => k === "open" || k === "run"), false);
  assert.deepEqual(calls.at(-1), [`${APPLAI}/api/browser/fills/12/failure`, { ...SENT, body: JSON.stringify({ reason: "not_filled" }) }]);
});

test("a filled new tab that cannot be shown is still reported as filled, so a retry never opens another", async () => {
  const calls = await fillFormsWith(RESUME, { focusError: true });

  assert.equal(calls.filter(([k]) => k === "open").length, 1);
  assert.equal(calls.at(-1)[0], `${APPLAI}/api/browser/fills/12`);
});

test("a form that does not load when resuming is reported, and its new tab closed", async () => {
  const calls = await fillFormsWith(RESUME, { status: "loading" });

  assert.deepEqual(calls.filter(([k]) => k === "close"), [["close", 9]]);
  assert.deepEqual(calls.at(-1), [`${APPLAI}/api/browser/fills/12/failure`, { ...SENT, body: JSON.stringify({ reason: "not_loaded" }) }]);
});

const NO_SCREENSHOT = { ...SENT, body: JSON.stringify({ reason: "no_screenshot" }) };

test("the screenshot is taken once the first filled control is in view, and of the tab shown", async () => {
  const calls = await fillFormsWith([{ application_id: 12, url: LEVER, actions: PLAN }]);

  assert.deepEqual(calls.filter(([k]) => ["run", "update", "view", "capture"].includes(k)).map(([k, ...rest]) => k === "run" ? "fill" : k), [
    "fill", "update", "view", "capture", "update",
  ]);
  assert.deepEqual(calls.find(([k]) => k === "view"), ["view", 9]);
});

const NOT_FILLED = { ...SENT, body: JSON.stringify({ reason: "not_filled" }) };

test("a fill that enters no field is reported as not_filled, never no_screenshot, and its tab is closed", async () => {
  for (const fills of [[{ application_id: 12, url: LEVER, actions: PLAN }], RESUME]) {
    const calls = await fillFormsWith(fills, { filled: [] });

    assert.deepEqual(calls.at(-1), [`${APPLAI}/api/browser/fills/12/failure`, NOT_FILLED]);
    assert.equal(calls.some(([url]) => url === `${APPLAI}/api/browser/fills/12`), false);
    assert.equal(calls.some(([k]) => k === "capture"), false); // nothing to photograph
    assert.deepEqual(calls.filter(([k]) => k === "close"), [["close", 9]]); // nothing filled: nothing to check
  }
});

test("a fill that entered fields but is not photographed is reported as no_screenshot and posts no form", async () => {
  for (const options of [{ inView: false }, { captureError: true }]) {
    const calls = await fillFormsWith([{ application_id: 12, url: LEVER, actions: PLAN }], options);

    assert.deepEqual(calls.at(-1), [`${APPLAI}/api/browser/fills/12/failure`, NO_SCREENSHOT]);
    assert.equal(calls.some(([url]) => url === `${APPLAI}/api/browser/fills/12`), false);
  }
  const again = await fillFormsWith(RESUME, { inView: false });
  assert.deepEqual(again.at(-1), [`${APPLAI}/api/browser/fills/12/failure`, NO_SCREENSHOT]);
});

test("a form filled but not photographed keeps its tab, in the ApplAI group, for the candidate to check", async () => {
  for (const options of [{ inView: false }, { captureError: true }]) {
    const calls = []; // raw: fillFormsWith drops the group marks
    const fetch = async (url) => (url === `${APPLAI}/api/browser/fills`
      ? Response.json([{ application_id: 12, url: LEVER, actions: PLAN }])
      : new Response(null, { status: 204 }));
    await fillForms(fetch, fillChromeWith(calls, options), async () => {});

    assert.equal(calls.some(([k]) => k === "close"), false);
    assert.deepEqual(calls.filter(([k]) => k === "group").map(([, , tabIds]) => tabIds), [[9]]);
  }
});

test("a retry after a form filled but not photographed fills a new tab, never the same tab twice", async () => {
  const calls = [];
  const stored = new Map(); // what the extension keeps between two asks
  const chrome = fillChromeWith(calls, { captureError: true });
  chrome.storage.local = {
    get: async (key) => (stored.has(key) ? { [key]: stored.get(key) } : {}),
    set: async (items) => Object.entries(items).forEach(([key, value]) => stored.set(key, value)),
    remove: async (key) => stored.delete(key),
  };
  const fetch = async (url) => (url === `${APPLAI}/api/browser/fills`
    ? Response.json([{ application_id: 12, url: LEVER, actions: PLAN }])
    : new Response(null, { status: 204 }));

  await fillForms(fetch, chrome, async () => {});
  await fillForms(fetch, chrome, async () => {});

  assert.deepEqual(calls.filter(([k]) => k === "open").length, 2);
  const filledIn = calls.filter(([k, target, func]) => k === "run" && func === fillForm).map(([, target]) => target.tabId);
  assert.deepEqual(filledIn, [9, 10]);
});

test("a tab kept at a sign-in page, filled but not photographed, is not reused by the retry", async () => {
  const calls = [];
  const stored = new Map([["page-tab:12", { tabId: 7, page: 1 }]]); // the candidate signed in there
  const chrome = fillChromeWith(calls, { captureError: true });
  chrome.storage.local = {
    get: async (key) => (stored.has(key) ? { [key]: stored.get(key) } : {}),
    set: async (items) => Object.entries(items).forEach(([key, value]) => stored.set(key, value)),
    remove: async (key) => stored.delete(key),
  };
  const fetch = async (url) => (url === `${APPLAI}/api/browser/fills`
    ? Response.json([{ application_id: 12, url: LEVER, actions: PLAN }])
    : new Response(null, { status: 204 }));

  await fillForms(fetch, chrome, async () => {});
  await fillForms(fetch, chrome, async () => {});

  const filledIn = calls.filter(([k, , func]) => k === "run" && func === fillForm).map(([, target]) => target.tabId);
  assert.deepEqual(filledIn, [7, 9]);
  assert.equal(calls.some(([k]) => k === "close"), false);
});

test("fillForms reports load or host errors", async () => {
  const outside = await fillFormsWith([{ application_id: 13, url: "https://jobs.example.org/apply", actions: PLAN }]);
  assert.deepEqual(outside, [
    [`${APPLAI}/api/browser/fills`, ASKED],
    [`${APPLAI}/api/browser/fills/13/failure`, { ...SENT, body: JSON.stringify({ reason: "not_allowed" }) }],
  ]);
  const loading = await fillFormsWith([{ application_id: 14, url: LEVER, actions: PLAN }], { status: "loading" });
  assert.deepEqual(loading.at(-1), [`${APPLAI}/api/browser/fills/14/failure`, { ...SENT, body: JSON.stringify({ reason: "not_loaded" }) }]);
});

test("a failed fill closes its tab: a timeout reports not_loaded, a throwing script not_filled", async () => {
  const loading = await fillFormsWith([{ application_id: 14, url: LEVER, actions: PLAN }], { status: "loading" });
  assert.deepEqual(loading.filter(([k]) => k === "close"), [["close", 9]]);
  assert.deepEqual(loading.at(-1), [`${APPLAI}/api/browser/fills/14/failure`, { ...SENT, body: JSON.stringify({ reason: "not_loaded" }) }]);

  const throwing = await fillFormsWith([{ application_id: 15, url: LEVER, actions: PLAN }], { throws: true });
  assert.deepEqual(throwing.filter(([k]) => k === "close"), [["close", 9]]);
  assert.deepEqual(throwing.at(-1), [`${APPLAI}/api/browser/fills/15/failure`, { ...SENT, body: JSON.stringify({ reason: "not_filled" }) }]);
});

// A form at one URL whose pages a tab turns: turns[page] is what turnPage finds there ("next",
// "final" or "none"); a page in stuck does not change when its button is clicked.
// A tab in signIn shows a Workday sign-in page; Workday's progress bar shows the page a tab is at.
function pagedChrome(calls, { turns = { 1: "next", 2: "next", 3: "final" }, stuck = [], open = {}, stored = {}, signIn = [], drawn = [], blind = false } = {}) {
  const at = new Map(Object.entries(open).map(([id, page]) => [Number(id), page])); // tab -> page shown
  let opened = 9;
  const drawing = new Set(); // tabs in drawn: their sign-in form shows once their fields were read
  return {
    runtime: { getManifest: () => manifest },
    tabGroups: undefined, // grouping is tested above
    tabs: {
      create: async (options) => calls.push(["open", options]) && at.set(++opened, 1) && { id: opened, windowId: 1 },
      get: async (id) => { if (!at.has(id)) throw new Error("No tab"); return { id, status: "complete", windowId: 1 }; },
      remove: async (id) => calls.push(["close", id]) && at.delete(id),
      query: async () => [],
      update: async () => ({}),
      captureVisibleTab: async () => "data:image/png;base64,iVBORw0KGgo=",
    },
    storage: { local: {
      get: async (key) => ({ [key]: stored[key] }),
      set: async (items) => Object.assign(stored, items),
      remove: async (key) => delete stored[key],
    } },
    scripting: {
      executeScript: async ({ target: { tabId }, func, args = [] }) => {
        const page = at.get(tabId);
        if (func === readForm && drawn.includes(tabId)) {
          drawing.add(tabId);
          return [{ result: [{ label: "E-mail", type: "email", required: true, options: [] }, { label: "Mot de passe", type: "password", required: true, options: [] }] }];
        }
        if (func === readForm) return [{ result: [{ label: `Page ${page}`, type: "text", required: true, options: [] }] }];
        if (func === fillForm) return calls.push(["fill", tabId, page]) && [{ result: [{ field: 0, value: "Lyon" }] }];
        if (func === signInShown) return [{ result: signIn.includes(tabId) || drawing.has(tabId) }];
        if (func === filledInView) return [{ result: !blind }];
        if (func === workdayStep) return [{ result: page }];
        if (func === showSignIn) return calls.push(["sign in here", tabId]) && [{ result: null }];
        if (func !== turnPage) return [{ result: null }]; // the frame
        const found = turns[page] ?? "none";
        if (found === "next" && args[0] && !stuck.includes(page)) at.set(tabId, page + 1);
        return [{ result: found }];
      },
    },
  };
}

const CITY = [{ field: 0, label: "Ville", kind: "fill", value: "Lyon" }];

async function pagedWith(loop, asked, options, status = 204) {
  const calls = [];
  await loop(async (url, init) => {
    calls.push([url, init]);
    if (url === `${APPLAI}/api/browser/forms` || url === `${APPLAI}/api/browser/fills`) return Response.json(asked);
    if (status === null) throw new Error("ApplAI stopped");
    return new Response(null, { status });
  }, pagedChrome(calls, options), async () => {});
  return calls;
}

test("a form whose first page turns is posted as page 1, and its tab kept for the fill", async () => {
  const stored = {};
  const calls = await pagedWith(readForms, [{ application_id: 4, url: LEVER }], { stored });

  const fields = [{ label: "Page 1", type: "text", required: true, options: [] }];
  assert.deepEqual(calls.slice(1), [
    ["open", { url: LEVER, active: false }],
    [`${APPLAI}/api/browser/forms/4`, { ...SENT, body: JSON.stringify({ fields, page: 1 }) }],
  ]);
  assert.deepEqual(stored, { "page-tab:4": { tabId: 10, page: 1 } });
});

test("a page 1 not accepted by ApplAI closes its tab and keeps nothing, so a retry opens one tab only", async () => {
  for (const status of [null, 503, 422]) {
    const stored = {};
    const calls = await pagedWith(readForms, [{ application_id: 4, url: LEVER }], { stored }, status);

    assert.equal(calls.some(([kind, id]) => kind === "close" && id === 10), true, `closed after ${status}`);
    assert.deepEqual(stored, {});
  }
});

test("a page filled and turned is reported with its number; the final page with its screenshot", async () => {
  const stored = { "page-tab:4": { tabId: 9, page: 1 } };
  const first = await pagedWith(fillForms, [{ application_id: 4, url: LEVER, page: 1, actions: CITY }], { open: { 9: 1 }, stored });
  const turned = structuredClone(stored);
  stored["page-tab:4"].page = 3;
  const final = await pagedWith(fillForms, [{ application_id: 4, url: LEVER, page: 3, actions: CITY }], { open: { 9: 3 }, stored });

  const filled = [{ field: 0, value: "Lyon" }];
  assert.deepEqual(first.slice(1), [
    ["fill", 9, 1],
    [`${APPLAI}/api/browser/fills/4`, { ...SENT, body: JSON.stringify({ fields: filled, page: 1 }) }],
  ]);
  assert.deepEqual(final.at(-1), [`${APPLAI}/api/browser/fills/4`, {
    ...SENT, body: JSON.stringify({ fields: filled, screenshot: "iVBORw0KGgo=", page: 3, final: true }),
  }]);
  assert.deepEqual(turned, { "page-tab:4": { tabId: 9, page: 2 } }); // the tab shows page 2
  assert.equal(final.some(([kind]) => kind === "close"), false); // Send uses it (ADR 0003)
});

test("a final page seen with no filled control is posted without screenshot, and ApplAI's refusal is not overwritten", async () => {
  const stored = { "page-tab:4": { tabId: 9, page: 3 } };
  const asked = [{ application_id: 4, url: LEVER, page: 3, actions: CITY }];
  const calls = await pagedWith(fillForms, asked, { open: { 9: 3 }, stored, blind: true }, 422);

  assert.deepEqual(calls.slice(1).filter(([url]) => url.startsWith(APPLAI)).map(([url, init]) => [url, init.body]), [
    [`${APPLAI}/api/browser/fills/4`, JSON.stringify({ fields: [{ field: 0, value: "Lyon" }], page: 3, final: true })],
  ]); // the server decides: it records no_screenshot itself, and none is asked for a draft
});

test("a page turn that fails is reported as not_turned, and its tab stays open on that page", async () => {
  for (const options of [{ turns: { 1: "none" } }, { stuck: [1] }]) {
    const stored = { "page-tab:4": { tabId: 9, page: 1 } };
    const calls = await pagedWith(fillForms, [{ application_id: 4, url: LEVER, page: 1, actions: CITY }], { ...options, open: { 9: 1 }, stored });

    assert.deepEqual(calls.slice(1), [
      ["fill", 9, 1],
      [`${APPLAI}/api/browser/fills/4/failure`, { ...SENT, body: JSON.stringify({ reason: "not_turned" }) }],
    ]);
    assert.deepEqual(stored, { "page-tab:4": { tabId: 9, page: 1 } });
  }
});

test("a retry fills from the page its tab shows; with the tab closed, from page 1, refilling nothing", async () => {
  const fill = [{ application_id: 4, url: LEVER, page: 2, actions: CITY }];
  const kept = await pagedWith(fillForms, fill, { open: { 9: 2 }, stored: { "page-tab:4": { tabId: 9, page: 2 } } });
  const closed = await pagedWith(fillForms, fill, { stored: { "page-tab:4": { tabId: 9, page: 2 } } });

  assert.deepEqual(kept.filter(([kind]) => ["open", "fill"].includes(kind)), [["fill", 9, 2]]);
  assert.deepEqual(closed.filter(([kind]) => ["open", "fill"].includes(kind)), [
    ["open", { url: LEVER, active: false }],
    ["fill", 10, 2], // page 1 is turned, not filled again
  ]);
  assert.equal(closed.at(-1)[0], `${APPLAI}/api/browser/fills/4`);
});

test("the next page of a form is read in the tab kept for it; a page not reached is reported with its number", async () => {
  const asked = [{ application_id: 4, url: LEVER, page: 2 }];
  const calls = await pagedWith(readForms, asked, { open: { 9: 2 }, stored: { "page-tab:4": { tabId: 9, page: 2 } } });
  const closed = await pagedWith(readForms, asked, { turns: { 1: "none" } }); // the tab was closed

  const fields = [{ label: "Page 2", type: "text", required: true, options: [] }];
  assert.deepEqual(calls.slice(1), [
    [`${APPLAI}/api/browser/forms/4`, { ...SENT, body: JSON.stringify({ fields, page: 2 }) }],
  ]);
  assert.deepEqual(closed.slice(1), [
    ["open", { url: LEVER, active: false }], // left open, as any tab of a form read page by page
    [`${APPLAI}/api/browser/forms/4/failure`, { ...SENT, body: JSON.stringify({ reason: "not_read", page: 2 }) }],
  ]);
});

test("a later page ApplAI refuses is reported as not read, with its number", async () => {
  const calls = [];
  await readForms(async (url, init) => {
    calls.push([url, init]);
    if (url === `${APPLAI}/api/browser/forms`) return Response.json([{ application_id: 4, url: LEVER, page: 2 }]);
    return new Response(null, { status: url.endsWith("/failure") ? 204 : 422 });
  }, pagedChrome(calls, { open: { 9: 2 }, stored: { "page-tab:4": { tabId: 9, page: 2 } } }), async () => {});

  assert.deepEqual(calls.at(-1), [`${APPLAI}/api/browser/forms/4/failure`, { ...SENT, body: JSON.stringify({ reason: "not_read", page: 2 }) }]);
});

const WORKDAY = "https://ormeau.wd3.myworkdayjobs.com/fr-FR/careers/job/Lyon/Data-engineer_R-0042/apply/applyManually";

test("a Workday sign-in page is reported, read nowhere, and its tab kept with a note; the next read is there", async () => {
  const stored = {};
  const asked = [{ application_id: 4, url: WORKDAY }];
  const signIn = await pagedWith(readForms, asked, { stored, signIn: [10] });
  const kept = structuredClone(stored);
  const signedIn = await pagedWith(readForms, asked, { stored, open: { 10: 1 } });

  assert.deepEqual(signIn.slice(1), [
    ["open", { url: WORKDAY, active: false }],
    ["sign in here", 10],
    [`${APPLAI}/api/browser/forms/4/failure`, { ...SENT, body: JSON.stringify({ reason: "sign_in_needed" }) }],
  ]);
  assert.deepEqual(kept, { "page-tab:4": { tabId: 10, page: 1 } });
  const fields = [{ label: "Page 1", type: "text", required: true, options: [] }];
  assert.deepEqual(signedIn.slice(1), [ // no new tab: the one the candidate signed in
    [`${APPLAI}/api/browser/forms/4`, { ...SENT, body: JSON.stringify({ fields, page: 1 }) }],
  ]);
});

test("a sign-in form drawn after the page loaded is reported, never posted as fields, and its tab kept", async () => {
  const stored = {};
  const calls = await pagedWith(readForms, [{ application_id: 4, url: LEVER }], { stored, drawn: [10] });

  assert.deepEqual(calls.slice(1), [
    ["open", { url: LEVER, active: false }],
    ["sign in here", 10],
    [`${APPLAI}/api/browser/forms/4/failure`, { ...SENT, body: JSON.stringify({ reason: "sign_in_needed" }) }],
  ]);
  assert.deepEqual(stored, { "page-tab:4": { tabId: 10, page: 1 } }); // the candidate signs in there
});

test("a Workday sign-in page met by a fill fills nothing and keeps its tab, with a note", async () => {
  const fill = [{ application_id: 4, url: WORKDAY, page: 2, actions: CITY }];
  const stored = { "page-tab:4": { tabId: 9, page: 2 } };
  const calls = await pagedWith(fillForms, fill, { open: { 9: 2 }, stored, signIn: [9] });
  const single = await pagedWith(fillForms, [{ ...fill[0], page: undefined }], { signIn: [10] });

  assert.deepEqual(calls.slice(1), [
    ["sign in here", 9],
    [`${APPLAI}/api/browser/fills/4/failure`, { ...SENT, body: JSON.stringify({ reason: "sign_in_needed" }) }],
  ]);
  assert.deepEqual(single.slice(1), [
    ["open", { url: WORKDAY, active: false }],
    ["sign in here", 10],
    [`${APPLAI}/api/browser/fills/4/failure`, { ...SENT, body: JSON.stringify({ reason: "sign_in_needed" }) }],
  ]);
});

test("a retry on Workday resumes at its progress bar's step: an earlier one turned, a later one not_turned", async () => {
  const fill = (page) => [{ application_id: 4, url: WORKDAY, page, actions: CITY }];
  const stale = () => ({ "page-tab:4": { tabId: 9, page: 1 } }); // before the candidate signed in
  const earlier = await pagedWith(fillForms, fill(3), { open: { 9: 2 }, stored: stale() });
  const later = await pagedWith(fillForms, fill(2), { open: { 9: 3 }, stored: stale(), turns: { 3: "next" } });

  assert.deepEqual(earlier.slice(1, -1), [["fill", 9, 3]]); // step 2 turned once, never filled
  assert.deepEqual(later.slice(1), [
    [`${APPLAI}/api/browser/fills/4/failure`, { ...SENT, body: JSON.stringify({ reason: "not_turned" }) }],
  ]);
});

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
  const read = () => (shown === "hang" ? new Promise(() => {}) : shown instanceof Error ? Promise.reject(shown) : [{ result: shown }]);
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
      executeScript: async ({ target, func }) =>
        (func === signInShown && [{ result: false }]) ||
        fake.overlay(target.tabId, func) ||
        (calls.push(["run", target, func]) && (func === readForm ? read()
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
  const shown = [{ label: "Ville", type: "text", required: true, options: [], section: null, value: "Lyon 3e" },
    { label: "CV", type: "file", required: true, options: [], section: null, file: "CV_Camille_Martin.pdf" }];
  const log = await sendFormsWith([{ application_id: 33, url: LEVER }], { shown });

  const runs = log.filter(([k]) => k === "run").map(([, , fn]) => fn);
  assert.deepEqual(runs, [readForm, submitForm, isConfirmed]);
  assert.deepEqual(log.find(([k, , fn]) => k === "run" && fn === readForm)[1], { tabId: 7 });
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
  const shown = [{ label: "Ville", type: "text", required: true, options: [], section: null, value: "Lyon 3e" }];
  const captcha = await sendFormsWith([{ application_id: 35, url: LEVER }], { shown, submit: { ok: false, reason: "captcha" } });
  assert.deepEqual(captcha.at(-1), [`${APPLAI}/api/browser/sends/35/failure`, { ...SENT, body: JSON.stringify({ reason: "captcha" }) }]);

  const pending = new Map();
  await sendFormsWith([{ application_id: 36, url: LEVER }], { shown, postStatus: null, pending });
  const again = await sendFormsWith([{ application_id: 36, url: LEVER }], { shown, pending });
  assert.equal(again.some(([k]) => k === "run"), false, "neither read nor clicked again");
  const body = JSON.stringify({ fields: [{ label: "Ville", value: "Lyon 3e" }] });
  assert.deepEqual(again.at(-1), [`${APPLAI}/api/browser/sends/36`, { ...SENT, body }]);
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
  assert.equal(Object.keys(stored).length, 1, "kept while ApplAI has not taken it");
});

test("a stored report is removed once ApplAI answers 2xx, 404 or 409", async () => {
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
  assert.equal(Object.keys(stored).length, 1, "kept while ApplAI has not taken it");

  const next = await sendFormsWith([{ application_id: 29, url: LEVER }], { postStatus: 204, pending: new Map(), stored });
  assert.equal(next.some(([k, , fn]) => k === "run" && fn === submitForm), false);
  assert.deepEqual(next.at(-1), failed);
  assert.deepEqual(stored, {});
});

// The ApplAI tab group, and the frame around a tab the extension uses.
const APPLAI_GROUP = { title: "ApplAI", color: "green" };
const grouping = (log) => log.filter(([kind]) => kind === "group" || kind === "group-update");
const firstOf = (log, kind) => log.findIndex(([k]) => k === kind);
const IN_GROUP = [{ id: 100, windowId: 1, title: "ApplAI", color: "green" }];
const TAB = { id: 7, url: LEVER, status: "complete", windowId: 1 };

// The calls of these kinds in order, each as a short label: "overlay show", "run fillForm", "close".
function steps(log, kinds) {
  const label = ([kind, , third]) => (kind === "run" ? `run ${third.name}` : kind === "overlay" ? `overlay ${third}` : kind);
  return log.filter(([kind]) => kinds.includes(kind)).map(label);
}

test("a form read adds its tab to a group titled ApplAI, a second tab in the window joins the same group", async () => {
  const { log } = await readFormsWith([{ application_id: 5, url: LEVER }, { application_id: 6, url: LEVER }]);

  assert.deepEqual(grouping(log), [
    ["group", 100, [3], { windowId: 1 }],
    ["group-update", 100, APPLAI_GROUP],
    ["group", 100, [4], undefined],
  ]);
  assert.ok(firstOf(log, "group") < firstOf(log, "run"), "grouped before it is read");
});

test("a form fill adds its tab to a group titled ApplAI, a second tab in the window joins the same group", async () => {
  const { log } = await fillFormsWith([
    { application_id: 12, url: LEVER, actions: PLAN },
    { application_id: 13, url: LEVER, actions: PLAN },
  ]);

  assert.deepEqual(grouping(log), [
    ["group", 100, [9], { windowId: 1 }],
    ["group-update", 100, APPLAI_GROUP],
    ["group", 100, [10], undefined],
  ]);
  assert.ok(firstOf(log, "group") < firstOf(log, "run"), "grouped before it is filled");
});

test("a tab group that cannot be made never stops a fill", async () => {
  const { log } = await fillFormsWith([{ application_id: 12, url: LEVER, actions: PLAN }], { noGroups: true });

  assert.deepEqual(log.at(-1), [
    `${APPLAI}/api/browser/fills/12`,
    { ...SENT, body: JSON.stringify({ fields: FILLED, screenshot: "iVBORw0KGgo=" }) },
  ]);
});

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

test("a fill shows the frame before fillForm runs and removes it before the screenshot", async () => {
  const { log } = await fillFormsWith([{ application_id: 12, url: LEVER, actions: PLAN }]);

  assert.deepEqual(steps(log, ["overlay", "run", "update", "capture"]), [
    "overlay show", "run fillForm", "overlay hide", "update", "capture", "update",
  ]);
  assert.deepEqual(log.filter(([k]) => k === "overlay").map(([, tabId]) => tabId), [9, 9]);
});

test("a fill that throws removes the frame, then closes the tab", async () => {
  const { log } = await fillFormsWith([{ application_id: 15, url: LEVER, actions: PLAN }], { throws: true });

  assert.deepEqual(steps(log, ["overlay", "run", "close"]), ["overlay show", "run fillForm", "overlay hide", "close"]);
});

test("a form read shows the frame while it reads, and removes it before it closes the tab", async () => {
  const { log } = await readFormsWith([{ application_id: 5, url: LEVER }]);

  assert.deepEqual(steps(log, ["overlay", "run", "close"]), ["overlay show", "run readForm", "run turnPage", "overlay hide", "close"]);
});

test("sendForms shows the frame while it submits, and removes it whether or not the click went through", async () => {
  const ok = await sendFormsWith([{ application_id: 33, url: LEVER }]);
  const refused = await sendFormsWith([{ application_id: 34, url: LEVER }], { submit: { ok: false, reason: "captcha" } });

  assert.deepEqual(steps(ok.log, ["overlay", "run"]), ["overlay show", "run readForm", "run submitForm", "run isConfirmed", "overlay hide"]);
  assert.deepEqual(steps(refused.log, ["overlay", "run"]), ["overlay show", "run readForm", "run submitForm", "overlay hide"]);
});

// The URLs of the tabs of the ApplAI group, posted each minute so ApplAI shows which forms are still open.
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

test("reportTabs posts the URLs of the tabs in the ApplAI group, and never another tab's", async () => {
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

test("a sign-in page on any site, not only Workday, is reported and its tab kept, by a read and by a fill", async () => {
  const read = await pagedWith(readForms, [{ application_id: 4, url: LEVER }], { signIn: [10] });
  const fill = await pagedWith(fillForms, [{ application_id: 5, url: LEVER, actions: CITY }], { signIn: [10] });

  assert.deepEqual(read.slice(1), [
    ["open", { url: LEVER, active: false }],
    ["sign in here", 10],
    [`${APPLAI}/api/browser/forms/4/failure`, { ...SENT, body: JSON.stringify({ reason: "sign_in_needed" }) }],
  ]);
  assert.deepEqual(fill.slice(1), [
    ["open", { url: LEVER, active: false }],
    ["sign in here", 10],
    [`${APPLAI}/api/browser/fills/5/failure`, { ...SENT, body: JSON.stringify({ reason: "sign_in_needed" }) }],
  ]);
});

test("a single-page fill keeps its sign-in tab and the retry reuses it, filling once", async () => {
  const stored = {};
  const asked = [{ application_id: 4, url: LEVER, actions: CITY }];
  const first = await pagedWith(fillForms, asked, { stored, signIn: [10] });
  const kept = structuredClone(stored);
  const retry = await pagedWith(fillForms, asked, { stored, open: { 10: 1 } });

  assert.deepEqual(first.filter(([k]) => k === "close"), []);
  assert.deepEqual(kept, { "page-tab:4": { tabId: 10, page: 1 } });
  assert.deepEqual(retry.filter(([k]) => k === "open" || k === "close"), []); // no new tab
  assert.equal(retry.filter(([k]) => k === "fill").length, 1);
  assert.deepEqual(stored, {}); // the tab is now the filled form
});

test("a kept tab that finishes loading without a sign-in page reports it and resumes; with one, or loading, not", async () => {
  const run = async (info, signIn) => {
    const done = [];
    const browser = {
      storage: { local: { get: async () => ({ "page-tab:4": { tabId: 10, page: 1 }, other: 1 }) } },
      scripting: { executeScript: async () => [{ result: signIn }] },
    };
    const fetch = async (url, options) => done.push([url, options.method]) && new Response(null, { status: 204 });
    await resumeOnLoad(10, info, browser, async () => done.push("resume"), fetch);
    await resumeOnLoad(11, info, browser, async () => done.push("resume"), fetch); // not a kept tab
    return done;
  };

  // ApplAI serves the paused capture or fill again only once told; the round then asks for it.
  assert.deepEqual(await run({ status: "complete" }, false), [[`${APPLAI}/api/browser/signed-in/4`, "POST"], "resume"]);
  assert.deepEqual(await run({ status: "complete" }, true), []);
  assert.deepEqual(await run({ status: "loading" }, false), []);
});

// Offer pages of fictional boards with no form URL; the manifest the extension runs with lists them.
const NORTHFIELD = "https://jobs.northfield.example/offer/7";
const BRIGHTLAKE = "https://careers.brightlake.example/jobs/42";
const BOARDS = ["https://*.northfield.example/*", "https://*.brightlake.example/*"];

// Chrome with the offer's tab (3). After the click: opens, a new tab (4) the page opened at that URL;
// goes, the offer's tab at that URL; signIn, the landing shows a sign-in page.
function clickChrome(calls, { clicked = "clicked", opens = null, goes = null, signIn = false } = {}) {
  const fake = faked(calls);
  const tabs = new Map();
  return {
    runtime: { getManifest: () => ({ ...manifest, host_permissions: [...manifest.host_permissions, ...BOARDS] }) },
    tabs: {
      ...fake.tabs,
      create: async ({ url, active }) => {
        calls.push(["open", { url, active }]);
        tabs.set(3, { id: 3, url, status: "complete", windowId: 1, groupId: -1 });
        return tabs.get(3);
      },
      get: async (id) => ({ ...tabs.get(id), groupId: fake.groupOf(id) }),
      query: async () => [...tabs.values()],
      remove: async (id) => calls.push(["close", id]) && tabs.delete(id),
    },
    tabGroups: fake.tabGroups,
    scripting: {
      executeScript: async ({ target, func }) => {
        if (fake.overlay(target.tabId, func)) return [];
        calls.push(["run", target, func]);
        if (func === clickApply && clicked === "clicked") {
          if (opens) tabs.set(4, { id: 4, url: opens, status: "complete", windowId: 1, openerTabId: 3 });
          if (goes) tabs.set(3, { ...tabs.get(3), url: goes });
        }
        return [{ result: func === clickApply ? clicked : signIn }];
      },
    },
  };
}

async function clickWith(options, listed = [{ application_id: 9, url: NORTHFIELD }], answer = 204) {
  const calls = [];
  await clickApplyPages(async (url, init) => {
    calls.push([url, init]);
    if (url === `${APPLAI}/api/browser/clicks`) return Response.json(listed);
    return new Response(null, { status: url.endsWith("/failure") ? 204 : answer });
  }, clickChrome(calls, options), async () => {});
  return plain(calls);
}

const posted = (path, body) => [`${APPLAI}/api/browser/clicks/9${path}`, { ...SENT, body: JSON.stringify(body) }];

test("a « Postuler » that opens a new tab posts that tab's URL, read for a sign-in page only, and closes both tabs", async () => {
  assert.deepEqual(await clickWith({ opens: BRIGHTLAKE }), [
    [`${APPLAI}/api/browser/clicks`, ASKED],
    ["open", { url: NORTHFIELD, active: false }],
    ["run", { tabId: 3 }, clickApply],
    ["run", { tabId: 4 }, signInShown],
    ["close", 4],
    ["close", 3],
    posted("", { url: BRIGHTLAKE }),
  ]);
});

test("a « Postuler » that takes its own tab to the board's form posts that URL; a #fragment is no landing", async () => {
  const form = "https://jobs.northfield.example/offer/7/apply";

  assert.deepEqual((await clickWith({ goes: form })).slice(-2), [["close", 3], posted("", { url: form })]);
  assert.deepEqual((await clickWith({ goes: `${NORTHFIELD}#postuler` })).slice(-2), [["close", 3], posted("/failure", { reason: "no_form" })]);
});

test("a page with nothing it may click, or where nothing opens within 10 s, is reported as no_form, its tab closed", async () => {
  const none = await clickWith({ clicked: "none" });
  const silent = await clickWith({});

  assert.deepEqual(none.slice(1), [
    ["open", { url: NORTHFIELD, active: false }],
    ["run", { tabId: 3 }, clickApply],
    ["close", 3],
    posted("/failure", { reason: "no_form" }),
  ]);
  assert.deepEqual(silent.slice(1), none.slice(1)); // clicked once, never again while it waits
});

test("a landing on a sign-in page is reported, its URL never posted; one outside the list is posted unread", async () => {
  const outside = "https://careers.saule.example/jobs/9";
  const signIn = await clickWith({ opens: BRIGHTLAKE, signIn: true });
  const unread = await clickWith({ opens: outside, signIn: true });

  assert.deepEqual(signIn.slice(-3), [["close", 4], ["close", 3], posted("/failure", { reason: "sign_in_needed" })]);
  assert.deepEqual(unread.slice(2), [["run", { tabId: 3 }, clickApply], ["close", 4], ["close", 3], posted("", { url: outside })]);
});

test("it opens no offer page outside the manifest's hosts, nor LinkedIn's, and reports a landing ApplAI refuses", async () => {
  const listed = [
    { application_id: 7, url: "https://careers.saule.example/jobs/9" },
    { application_id: 8, url: LINKEDIN },
    { application_id: 9, url: "http://jobs.northfield.example/offer/7" },
  ];
  const refused = await clickWith({ opens: BRIGHTLAKE }, undefined, 422);

  assert.deepEqual(await clickWith({ opens: BRIGHTLAKE }, listed), [[`${APPLAI}/api/browser/clicks`, ASKED]]);
  assert.deepEqual(refused.slice(-2), [posted("", { url: BRIGHTLAKE }), posted("/failure", { reason: "not_read" })]);
});

// The worker as Chrome starts it: chrome and fetch stubbed, background.js imported afresh, so its
// real listeners are registered. asked lists the ApplAI paths the worker fetched; reloads, each
// chrome.runtime.reload() it called.
let started = 0;
async function startWorker(held) {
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
    if (url === `${APPLAI}/api/browser/fills` && held) await held;
    return Response.json([]);
  };
  await import(`./background.js?worker=${started++}`);
  const done = () => { globalThis.chrome = real.chrome; globalThis.fetch = real.fetch; };
  return { listeners, asked, reloads, done, settle: () => new Promise((resolve) => setTimeout(resolve, 20)) };
}

const PAGE = { url: `${APPLAI}/` };
const WAKE = { type: "applai-wake" };
const fillsAsked = (worker) => worker.asked.filter((path) => path === "/api/browser/fills").length;

test("a wake from ApplAI's page runs a round of fills at once: forms read, forms filled, nothing else", async () => {
  const worker = await startWorker();
  try {
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();

    assert.deepEqual(worker.asked, ["/api/browser/forms", "/api/browser/fills"]);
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
    assert.equal(fillsAsked(worker), 1);

    release();
    await worker.settle();
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();
    assert.equal(fillsAsked(worker), 2);
  } finally { worker.done(); }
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
    assert.equal(fillsAsked(worker), 1);

    mock.timers.tick(1);
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();
    assert.equal(fillsAsked(worker), 2);

    release(); // both rounds end: the lock is free once the newer one has ended
    await worker.settle();
    worker.listeners.message(WAKE, PAGE);
    await worker.settle();
    assert.equal(fillsAsked(worker), 3);
  } finally { mock.timers.reset(); worker.done(); }
});

test("the alarm still runs the whole round when no wake ever came", async () => {
  const worker = await startWorker();
  try {
    worker.listeners.alarm({ name: "read-pages" });
    await worker.settle();

    assert.deepEqual(worker.asked, [
      "/api/browser/pages", "/api/browser/apply-links", "/api/browser/clicks", "/api/browser/forms",
      "/api/browser/fills", "/api/browser/locks", "/api/browser/sends", "/api/browser/tabs",
    ]);
  } finally { worker.done(); }
});

test("a wake that does not come from ApplAI's page, or carries anything, starts nothing", async () => {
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

test("a wake while ApplAI is stopped fills nothing, and the next wake runs again", async () => {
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
      "/api/browser/forms", "/api/browser/fills", // refused: ApplAI is stopped
      "/api/browser/forms", "/api/browser/fills", // the next wake runs a whole round again
    ]);
  } finally { worker.done(); }
});

const RELOAD = { type: "applai-reload" };

test("a reload from ApplAI's page reloads the extension, and fetches, fills and sends nothing", async () => {
  const worker = await startWorker();
  try {
    worker.listeners.message(RELOAD, PAGE);
    await worker.settle();

    assert.deepEqual(worker.reloads, ["reload"]);
    assert.deepEqual(worker.asked, []);
  } finally { worker.done(); }
});

test("a reload that does not come from ApplAI's page, or carries anything, reloads nothing", async () => {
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

test("once reloaded, the extension asks ApplAI for its pages at once, so it shows connected, and fills and sends nothing", async () => {
  const worker = await startWorker();
  try {
    worker.listeners.installed({ reason: "update" });
    await worker.settle();

    assert.deepEqual(worker.asked, ["/api/browser/pages"]);
  } finally { worker.done(); }
});

// The content script on ApplAI's page, run as Chrome runs it: a classic script on window.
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

test("the manifest runs the wake relay on ApplAI's page only, and the send lock in every page and frame at once", () => {
  assert.deepEqual(manifest.content_scripts, [
    { matches: ["http://127.0.0.1/*"], js: ["wake.js"] },
    { matches: ["<all_urls>"], js: ["lock.js"], all_frames: true, match_about_blank: true, run_at: "document_start" },
  ]);
});

test("every fetch to ApplAI carries X-ApplAI-Extension with the manifest's version, never external sites", async () => {
  const seen = [];
  const chrome = { runtime: { getManifest: () => manifest } };
  const record = (handler) => async (url, init) => {
    seen.push([url, init?.headers?.["X-ApplAI-Extension"]]);
    return handler(url, init);
  };
  const ok = (body) => new Response(body, { status: body ? 200 : 204 });
  await readPages(record(async (u) => (u.endsWith("/pages") ? Response.json([{ offer_id: 7, url: OFFER }]) : ok(u.startsWith(APPLAI) ? null : "<html>offer</html>"))), chrome, async () => {});
  await readApplyPages(record(async (u) => (u.endsWith("/apply-links") ? Response.json([{ application_id: 3, url: LINKEDIN }]) : ok(u.startsWith(APPLAI) ? null : "<html>li</html>"))), chrome);
  await readForms(record(async (u) => (u.endsWith("/forms") ? Response.json([{ application_id: 5, url: LEVER }]) : ok(null))), chromeWith([], {}), async () => {});
  await fillForms(record(async (u) => (u.endsWith("/fills") ? Response.json([{ application_id: 12, url: LEVER, actions: PLAN }]) : u.includes("/files/cv") ? ok(new Uint8Array([37, 80, 68, 70])) : ok(null))), fillChromeWith([], {}), async () => {});
  const fake = faked([], {});
  await sendForms(record(async (u) => (u.endsWith("/sends") ? Response.json([{ application_id: 22, url: LEVER }]) : ok(null))), {
    ...chrome, ...fake, storage: { local: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
    tabs: { ...fake.tabs, query: async () => [{ id: 7, url: LEVER, status: "complete", windowId: 1, groupId: -1 }], get: async (id) => ({ id, status: "complete", url: LEVER }) },
    scripting: { executeScript: async ({ func }) => [{ result: func === isConfirmed ? true : { ok: true, beforeText: "Form" } }] },
  }, async () => {}, new Map());
  await reportTabs(record(async () => ok(null)), { ...chrome, tabGroups: { query: async () => IN_GROUP }, tabs: { query: async () => [{ id: 1, url: LEVER, groupId: 100 }] } });
  await resumeOnLoad(10, { status: "complete" }, { ...chrome, storage: { local: { get: async () => ({ "page-tab:4": { tabId: 10, page: 1 } }) } }, scripting: { executeScript: async () => [{ result: false }] } }, async () => {}, record(async () => ok(null)));

  const applaiCalls = seen.filter(([u]) => u.startsWith(APPLAI));
  const externalCalls = seen.filter(([u]) => !u.startsWith(APPLAI));
  assert.ok(applaiCalls.some(([u]) => u.includes("/files/cv")) && applaiCalls.some(([u]) => u.includes("/signed-in/")) && externalCalls.length >= 2);
  for (const [url, version] of applaiCalls) assert.equal(version, manifest.version, url);
  for (const [url, version] of externalCalls) assert.equal(version, undefined, url);
});

// The send lock of the filling agents' tabs (ADR 0011): ApplAI lists them, Chrome has these tabs.
function locksWith(listed, tabs, { scriptable = true, known = { tabs: null }, statuses = {} } = {}) {
  const posted = [], ran = [], stored = {};
  const fetch = async (url, options) => {
    if (url === `${APPLAI}/api/browser/locks`) return Response.json(listed);
    const status = url.match(/\/api\/browser\/locks\/(\d+)$/)?.[1];
    if (status) return Response.json({ status: statuses[status], tab_id: null });
    posted.push([url.replace(APPLAI, ""), JSON.parse(options.body)]);
    return new Response(null, { status: 204 });
  };
  const browser = {
    runtime: { getManifest: () => manifest },
    tabs: { get: async (id) => tabs.find((t) => t.id === id) ?? Promise.reject(new Error(`No tab ${id}`)) },
    storage: { local: { get: async (k) => ({ [k]: stored[k] }), set: async (v) => { Object.assign(stored, v); } } },
    scripting: { executeScript: async ({ target, files, func }) => {
      ran.push([target, files?.[0] ?? func.name]);
      if (!scriptable) throw new Error("Cannot access contents of the page.");
      return [{}];
    } },
  };
  return { sync: () => syncLocks(fetch, browser, known), posted, ran, stored, known, browser, fetch };
}

const EVERY_FRAME = (tabId) => ({ tabId, allFrames: true });

test("a filling agent's tab on a web page gets the send lock in every frame, reported set once", async () => {
  const listed = [{ application_id: 3, tab_id: 7, set: false }, { application_id: 4, tab_id: 8, set: true }];
  const locks = locksWith(listed, [{ id: 7, url: LEVER, status: "complete" }, { id: 8, url: LEVER, status: "complete" }]);
  await locks.sync();
  assert.deepEqual([locks.ran, locks.posted, locks.stored["send-locks"]], [
    [[EVERY_FRAME(7), "lock.js"], [EVERY_FRAME(8), "lock.js"]], [["/api/browser/locks/3/set", { tab_id: 7 }]], { 7: 3, 8: 4 },
  ]);
});

test("a sync that hangs never holds back a later one: the later sync locks the agent's tab", async () => {
  const known = { tabs: null };
  const locks = locksWith([{ application_id: 3, tab_id: 7, set: true }], [{ id: 7, url: LEVER, status: "complete" }], { known });
  syncLocks(() => new Promise(() => {}), locks.browser, known);
  await locks.sync();
  assert.deepEqual([known.tabs, locks.ran], [{ 7: 3 }, [[EVERY_FRAME(7), "lock.js"]]]);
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
  assert.deepEqual([known.tabs, locks.stored["send-locks"]], [{ 7: 3 }, { 7: 3 }]);
});

test("a new tab's blank page is locked once it loads a page: nothing runs nor is reported before", async () => {
  const locks = locksWith([{ application_id: 3, tab_id: 7, set: false }], [{ id: 7, url: "chrome://newtab/", status: "complete" }]);
  await locks.sync();
  assert.deepEqual([locks.ran, locks.posted, locks.stored["send-locks"]], [[], [], { 7: 3 }]);
});

test("a locked tab gone, or whose loaded page cannot run the lock, is reported failed; a page still loading waits", async () => {
  const listed = [3, 4, 5].map((id) => ({ application_id: id, tab_id: id + 4, set: true }));
  const locks = locksWith(listed, [{ id: 8, url: LEVER, status: "complete" }, { id: 9, url: LEVER, status: "loading" }], { scriptable: false });
  await locks.sync();
  assert.deepEqual(locks.posted, [["/api/browser/locks/3/failure", { tab_id: 7 }], ["/api/browser/locks/4/failure", { tab_id: 8 }]]);
});

test("final validation lifts the lock: the tab ApplAI no longer lists is unlocked in every frame, and its send clicks", async () => {
  const locks = locksWith([], [{ id: 7, url: LEVER, status: "complete" }], { known: { tabs: { 7: 3 } }, statuses: { 3: "lifted" } });
  await locks.sync();
  assert.deepEqual([locks.ran, locks.stored["send-locks"]], [[[EVERY_FRAME(7), "unlockPage"]], {}]);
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
  assert.deepEqual([locks.ran, locks.stored["send-locks"], locks.posted], [[[EVERY_FRAME(8), "lock.js"]], { 7: 4, 8: 4 }, []]);
});

test("while ApplAI is stopped, or storage cannot be read, locks stay untouched (fail closed)", async () => {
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

test("a Chrome restart reports every stored lock failed before any sync, even if ApplAI was down at startup", async () => {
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
