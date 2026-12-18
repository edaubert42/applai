// The code fill's loop (code_fill.js) with applAI's answers, Chrome's tabs and the timers faked, as
// background.test.js does; run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { APPLAI, lockAnswer, READ } from "./background.js";
import { codeFill, googleSignIn, openAskedTabs, resumeCodeFills, showsSend, startCodeFill } from "./code_fill.js";
import { fillFields } from "./fill.js";
import { readForm } from "./forms.js";
import manifest from "./manifest.json" with { type: "json" };

const FORM = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer/apply";
const HOSTS = ["jobs.lever.co"];
const FIELDS = [
  { label: "Prénom", type: "text", required: true, options: [] },
  { label: "E-mail", type: "email", required: true, options: [] },
  { label: "CV", type: "file", required: true, options: [] },
];
const FIRST = { field: 0, label: "Prénom", kind: "fill", value: "Camille" };
const EMAIL = { field: 1, label: "E-mail", kind: "fill", value: "camille.martin@example.org" };
const CV = { field: 2, label: "CV", kind: "attach", value: "cv" };
const FILL = (...actions) => ({ answer: "fill", actions });
const [WAIT, DONE, AGENT] = ["wait", "done", "agent"].map((answer) => ({ answer, actions: [] }));
const LOCK = { application_id: 42, tab_id: 7, set: true, allowed_hosts: HOSTS, copilot: true };
const ENTRY = { applicationId: 42, reads: false, allowedHosts: HOSTS, copilot: true }; // LOCK, as the worker keeps it
const PDF = new Uint8Array([37, 80, 68, 70]); // "%PDF"

// A page as googleSignIn reads it: Workday's « Sign in with Google » (its clicks counted) and
// « Sign in with email », or only its controls labelled; gone: the Google control is no more.
const control = (text, attributes = {}) =>
  ({ tagName: "BUTTON", textContent: text, clicks: 0, getAttribute: (name) => attributes[name] ?? null, click() { this.clicks += 1; } });
function signInPage(google = control("Sign in with Google"), workday = true) {
  const page = { google, gone: false, querySelectorAll: () => [control("Sign in with email"), ...(page.gone ? [] : [google])] };
  page.querySelector = (selector) =>
    (workday && !page.gone && selector === 'button[data-automation-id="GoogleSignInButton"]' ? google : null);
  return page;
}
const NO_SIGN_IN = { querySelector: () => null, querySelectorAll: () => [] };
const GOOGLE = { answer: "google", actions: [] }, SIGN_IN = { answer: "sign_in", actions: [] };

// applAI answers each read in turn (a Promise: once it settles) and is unreachable while down;
// Chrome has tab 7 on the form, whose fields show values; fillFields types only what differs.
// applAI lists the applications in asked until their tab is posted (#1045), answered state.tabStatus
// (0: unreachable); Chrome opens tabs 100, 101... and has the « ApplAI » group.
function env({ answers, locks = [LOCK], outcomes = {}, known = { tabs: null }, asked = [], page = NO_SIGN_IN } = {}) {
  const calls = [], typed = [], values = {}, tab = { id: 7, url: FORM, status: "complete", open: true };
  const state = { down: false, google: 204, onWait: () => {}, onFill: () => {}, onLock: () => {}, tabStatus: 202 };
  const opened = new Map(), groups = [{ id: 5, title: "ApplAI" }];
  const fetch = async (url, options = {}) => {
    if (state.down) throw new TypeError("Failed to fetch");
    const path = url.replace(APPLAI, "");
    calls.push(options.body ? [path, JSON.parse(options.body)] : [path]);
    if (path === "/api/browser/locks") return Response.json(locks);
    if (path === "/api/browser/code-fills/42/google") return new Response(null, { status: state.google });
    if (path === "/api/browser/code-fills") return Response.json(asked);
    const tabOf = Number(path.match(/^\/api\/browser\/code-fills\/(\d+)\/tab$/)?.[1]);
    if (!state.tabStatus && tabOf) throw new TypeError("Failed to fetch"); // applAI stopped once it listed
    if (state.tabStatus === 202 && tabOf) asked = asked.filter(({ application_id }) => application_id !== tabOf);
    if (tabOf) return Response.json({}, { status: state.tabStatus });
    if (/^\/api\/browser\/code-fills\/\d+$/.test(path)) return Response.json(await answers.shift());
    if (path === "/api/applications/42/files/cv") {
      return new Response(PDF, { headers: { "Content-Type": "application/pdf", "Content-Disposition": 'inline; filename="Camille_Martin_CV.pdf"' } });
    }
    return new Response(null, { status: 204 });
  };
  const stored = {};
  const chrome = {
    runtime: { getManifest: () => manifest },
    tabs: {
      get: async (id) => {
        const found = id === tab.id ? tab : opened.get(id);
        return found?.open ? { ...found } : Promise.reject(new Error(`No tab with id: ${id}.`));
      },
      create: async ({ url, active }) => {
        const made = { id: 100 + opened.size, url, active, status: "complete", groupId: -1, open: true };
        return (opened.set(made.id, made), { ...made });
      },
      remove: async (id) => { calls.push(["remove", id]); opened.get(id).open = false; },
      group: async ({ groupId, tabIds }) => { for (const id of tabIds) opened.get(id).groupId = groupId; return groupId; },
    },
    tabGroups: { query: async ({ title }) => groups.filter((g) => g.title === title), update: async () => {} },
    storage: { local: { get: async (key) => (key in stored ? { [key]: stored[key] } : {}), set: async (items) => { Object.assign(stored, items); }, remove: async () => {} } },
    scripting: {
      executeScript: async ({ target, func, files, args }) => {
        if (files) return (calls.push([files[0], target]), state.onLock(), [{}]);
        if (func === readForm) return calls.push(["read", args]) && [{ result: FIELDS }];
        if (func === showsSend) return [{ result: true }];
        if (func === googleSignIn) return calls.push(["google", args[1]]) && [{ result: googleSignIn(page, args[1]) }];
        if (func !== fillFields) return [{}];
        const [, actions, given] = args;
        calls.push(["fill", actions.map(({ field }) => field), given, await lockAnswer(target.tabId, chrome, known)]);
        state.onFill();
        return [{ result: actions.map(({ field, value }) => {
          if (values[field] !== value) [values[field]] = [value, typed.push(field)];
          return { field, result: outcomes[field] ?? "held" };
        }) }];
      },
    },
  };
  const wait = async (ms) => { calls.push(["wait", ms]); state.onWait(); };
  const of = (kind) => calls.filter(([k]) => k === kind);
  return {
    calls, typed, tab, state, known, fetch, chrome, wait, of, answers, page, opened,
    run: () => codeFill(42, 7, fetch, chrome, wait, known),
    filled: () => of("/api/browser/code-fills/42/filled").map(([, body]) => body),
    open: () => openAskedTabs(fetch, chrome, wait, known),
    // [path, tab_id] of each tab posted, then of each read a loop posted
    tabsPosted: () => calls.filter(([path]) => /\/code-fills\/\d+\/tab$/.test(path)).map(([path, { tab_id }]) => [path, tab_id]),
    readsPosted: () => calls.filter(([path]) => /\/code-fills\/\d+$/.test(path)).map(([path, { tab_id }]) => [path, tab_id]).sort(),
  };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 50));
const ASKED = [{ application_id: 42, url: FORM }, { application_id: 43, url: "https://jobs.lever.co/northwind/51-analyst/apply" }];

test("fill, wait, fill, done: two fills run in the tab, each reported to /filled with what it read back", async () => {
  const fake = env({ answers: [FILL(FIRST, EMAIL), WAIT, FILL(CV), DONE], outcomes: { 1: "not_held" } });
  await fake.run();

  assert.deepEqual(fake.of("/api/browser/code-fills/42")[0][1], { tab_id: 7, url: FORM, fields: FIELDS, send: true, google_sign_in: false });
  assert.deepEqual(fake.of("read"), Array(4).fill(["read", [null, true, false]])); // its options opened
  assert.deepEqual(fake.of("fill").map(([, fields, files]) => [fields, files]), [
    [[0, 1], {}],
    [[2], { cv: { name: "Camille_Martin_CV.pdf", type: "application/pdf", base64: "JVBERg==" } }],
  ]);
  assert.deepEqual(fake.filled(), [
    { tab_id: 7, actions: [{ field: 0, outcome: "held" }, { field: 1, outcome: "not_held" }] },
    { tab_id: 7, actions: [{ field: 2, outcome: "held" }] },
  ]);
  assert.deepEqual(fake.of("wait"), [["wait", 2000]]);
});

test("agent stops the loop: nothing is typed, nothing is posted as filled", async () => {
  const fake = env({ answers: [AGENT, FILL(FIRST)] });
  await fake.run();

  assert.equal(fake.of("read").length, 1);
  assert.deepEqual([fake.of("fill"), fake.typed, fake.filled()], [[], [], []]);
});

test("two starts on one tab, the click then the tab's load: one loop runs", async () => {
  let answered;
  const known = { tabs: { 7: ENTRY } }; // the tab is locked: its load starts the loop
  const fake = env({ answers: [new Promise((resolve) => { answered = resolve; }), DONE], known });
  const click = startCodeFill(42, 7, fake.fetch, fake.chrome, fake.wait, known);
  await new Promise((resolve) => setTimeout(resolve, 10)); // the click's loop posted its read
  const load = resumeCodeFills(7, fake.fetch, fake.chrome, fake.wait, known);
  answered(WAIT);
  await Promise.all([click, load]);

  assert.equal(fake.of("read").length, 2); // the click's loop, read again after the wait
  assert.equal(fake.of("/api/browser/code-fills/42").length, 2);
});

test("applAI unreachable mid-loop: it stops, posts nothing as filled; the next alarm resumes it and types nothing twice", async () => {
  const fake = env({ answers: [FILL(FIRST, EMAIL)] });
  fake.state.onFill = () => { fake.state.down = true; }; // applAI stops while the tab fills
  await fake.run();
  assert.deepEqual([fake.filled(), fake.typed], [[], [0, 1]]);

  fake.state.down = false;
  fake.state.onFill = () => {};
  fake.answers.push(FILL(FIRST, EMAIL), DONE);
  await resumeCodeFills(null, fake.fetch, fake.chrome, fake.wait, fake.known); // the minute's alarm
  assert.deepEqual(fake.of("fill").map(([, fields]) => fields), [[0, 1], [0, 1]]);
  assert.deepEqual(fake.typed, [0, 1]); // the fields already held their values
  assert.deepEqual(fake.filled(), [{ tab_id: 7, actions: [{ field: 0, outcome: "held" }, { field: 1, outcome: "held" }] }]);
});

test("a tab closed mid-loop is reported as a lock failure, one gone off the hosts, still open, is not; nothing is posted as filled", async () => {
  const failure = ["/api/browser/locks/42/failure", { tab_id: 7 }];
  const cases = [[(tab) => { tab.open = false; }, [failure]], [(tab) => { tab.url = "https://www.example.org/actualites"; }, []]];
  for (const [leave, reported] of cases) {
    const waiting = env({ answers: [WAIT, FILL(FIRST)] });
    waiting.state.onWait = () => leave(waiting.tab);
    await waiting.run();
    assert.deepEqual([waiting.of(failure[0]), waiting.of("read").length], [reported, 1]);

    const filling = env({ answers: [FILL(FIRST)] });
    filling.state.onLock = () => leave(filling.tab); // once applAI answered fill, as the lock is set
    await filling.run();
    assert.deepEqual([filling.of(failure[0]), filling.of("fill"), filling.filled()], [reported, [], []]);
  }
});

test("the lock cancels every send in a tab the loop fills, set before anything is typed; unlocked, nothing is typed", async () => {
  const fake = env({ answers: [FILL(FIRST), DONE] });
  await fake.run();
  const order = fake.calls.map(([kind]) => kind);
  assert.ok(order.indexOf("lock.js") < order.indexOf("fill"));
  assert.deepEqual(fake.of("lock.js"), [["lock.js", { tabId: 7, allFrames: true }]]);
  assert.deepEqual(fake.of("fill")[0][3], { locked: true, hosts: HOSTS, copilot: true }); // lock.js's answer while it fills
  // An agent's tab, or one an agent works in: no sign-in form submits there.
  for (const entry of [{ ...ENTRY, copilot: undefined }, { ...ENTRY, working: true }]) {
    assert.deepEqual(await lockAnswer(7, fake.chrome, { tabs: { 7: entry } }), { locked: true, hosts: HOSTS });
  }

  const ready = { ...LOCK, send: "candidate" }; // the candidate's to send: lock.js lets sends through
  for (const locks of [[ready], [], [{ ...LOCK, copilot: undefined }], [{ ...LOCK, working: true }]]) {
    const unlocked = env({ answers: [FILL(FIRST), DONE], locks });
    await unlocked.run();
    assert.deepEqual([unlocked.of("fill"), unlocked.typed, unlocked.filled()], [[], [], []]);
  }
});

test("the worker starts a loop on its window's message after the click, never on a tab's or another extension's", async () => {
  const fake = env({ answers: [DONE] }), listeners = {}, real = { chrome: globalThis.chrome, fetch: globalThis.fetch };
  const on = (name) => ({ addListener: (listener) => { listeners[name] = listener; } });
  const runtime = { ...fake.chrome.runtime, id: "applai", getURL: (path) => `chrome-extension://applai/${path}`, onMessage: on("message") };
  [globalThis.chrome, globalThis.fetch] = [{ ...fake.chrome, runtime, alarms: { onAlarm: on("alarm") }, tabs: { ...fake.chrome.tabs, onUpdated: on("updated") } }, fake.fetch];
  const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
  try {
    await import("./code_fill.js?worker");
    const start = { type: "applai-code-fill", applicationId: 42, tabId: 7 }, popup = { id: "applai", url: runtime.getURL("popup.html") };
    for (const sender of [{ ...popup, tab: { id: 7 } }, { ...popup, url: runtime.getURL("other.html") }, { ...popup, id: "other" }]) {
      listeners.message(start, sender);
    }
    await settle();
    assert.equal(fake.of("read").length, 0);
    listeners.message(start, popup);
    await settle();
    assert.deepEqual(fake.of("/api/browser/code-fills/42").map(([, { tab_id }]) => tab_id), [7]);
  } finally { [globalThis.chrome, globalThis.fetch] = [real.chrome, real.fetch]; }
});

test("the side panel wakes the loop after a rewrite, as the window does after the click", async () => {
  const fake = env({ answers: [DONE] }), listeners = {}, real = { chrome: globalThis.chrome, fetch: globalThis.fetch };
  const on = (name) => ({ addListener: (listener) => { listeners[name] = listener; } });
  const runtime = { ...fake.chrome.runtime, id: "applai", getURL: (path) => `chrome-extension://applai/${path}`, onMessage: on("message") };
  [globalThis.chrome, globalThis.fetch] = [{ ...fake.chrome, runtime, alarms: { onAlarm: on("alarm") }, tabs: { ...fake.chrome.tabs, onUpdated: on("updated") } }, fake.fetch];
  try {
    await import("./code_fill.js?panel");
    listeners.message({ type: "applai-code-fill", applicationId: 42, tabId: 7 }, { id: "applai", url: runtime.getURL("panel.html") });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.deepEqual(fake.of("/api/browser/code-fills/42").map(([, { tab_id }]) => tab_id), [7]);
  } finally { [globalThis.chrome, globalThis.fetch] = [real.chrome, real.fetch]; }
});

test("a page shows a send control when a control's own label holds one of lock.js's send words", () => {
  const control = (text, attributes = {}) => ({ tagName: "BUTTON", textContent: text, getAttribute: (name) => attributes[name] ?? null });
  const page = (...controls) => ({ querySelectorAll: () => controls });

  assert.equal(showsSend(page(control("Suivant"), control("", { "aria-label": "Soumettre ma candidature" }))), true);
  assert.equal(showsSend(page(control("Suivant"), control("Enregistrer"))), false);
});

test("a Workday-like sign-in page: google clicks its control once, sign_in clicks nothing, and the tab's next load fills the form", async () => {
  const known = { tabs: null };
  const fake = env({ answers: [GOOGLE, SIGN_IN, FILL(FIRST), DONE], page: signInPage(), known });
  await fake.run();
  assert.equal(fake.of("/api/browser/code-fills/42")[0][1].google_sign_in, true);
  assert.deepEqual([fake.page.google.clicks, fake.of("/api/browser/code-fills/42/google")], [1, [["/api/browser/code-fills/42/google", { tab_id: 7 }]]]);

  await resumeCodeFills(7, fake.fetch, fake.chrome, fake.wait, known); // back from Google, still on the sign-in page
  assert.deepEqual([fake.page.google.clicks, fake.of("fill")], [1, []]);

  fake.page.gone = true; // signed in: the form shows
  await resumeCodeFills(7, fake.fetch, fake.chrome, fake.wait, known);
  assert.equal(fake.of("/api/browser/code-fills/42").at(-2)[1].google_sign_in, false);
  assert.deepEqual([fake.page.google.clicks, fake.filled()], [1, [{ tab_id: 7, actions: [{ field: 0, outcome: "held" }] }]]);
});

test("a tab on accounts.google.com: the loop runs no script in it", async () => {
  const known = { tabs: { 7: { ...ENTRY, allowedHosts: undefined } } }; // even with no hosts to hold it
  const fake = env({ answers: [FILL(FIRST)], page: signInPage(), known });
  fake.tab.url = "https://accounts.google.com/v3/signin/identifier?flowName=GlifWebSignIn";
  await fake.run();
  await resumeCodeFills(7, fake.fetch, fake.chrome, fake.wait, known);
  assert.deepEqual([fake.of("read"), fake.of("google"), fake.of("fill"), fake.calls.length], [[], [], [], 0]);
});

test("a Google control gone before the click: nothing is clicked nor posted, and the next read decides again", async () => {
  const fake = env({ answers: [GOOGLE, DONE], page: signInPage() });
  fake.state.onLock = () => { fake.page.gone = true; }; // as the lock is set, after applAI answered
  await fake.run();
  assert.deepEqual([fake.page.google.clicks, fake.of("/api/browser/code-fills/42/google")], [0, []]);
  assert.deepEqual(fake.of("/api/browser/code-fills/42").map(([, read]) => read.google_sign_in), [true, false]);
});

test("a click applAI refuses, or cannot keep, is never made", async () => {
  for (const refuse of [(fake) => { fake.state.google = 409; }, (fake) => { fake.state.onLock = () => { fake.state.down = true; }; }]) {
    const fake = env({ answers: [GOOGLE, GOOGLE], page: signInPage() });
    refuse(fake);
    await fake.run();
    assert.deepEqual([fake.page.google.clicks, fake.of("/api/browser/code-fills/42").length], [0, 1]);
  }
});

test("a Google control is Workday's, else a button or link labelled to sign in or continue with Google", () => {
  for (const label of ["Sign in with Google", "Continue with Google", "Se connecter avec Google", "Continuer avec Google"]) {
    const page = signInPage(control(label), false);
    assert.equal(googleSignIn(page, true), true, label);
    assert.equal(page.google.clicks, 1, label);
  }
  const aria = signInPage(control("", { "aria-label": "Continuer avec Google" }), false);
  assert.equal(googleSignIn(aria, false), true);
  assert.equal(aria.google.clicks, 0); // read only
  assert.equal(googleSignIn(signInPage(control("Google Workspace"), false), true), false);
});

test("two applications ask for a tab: each opens, not active, in the ApplAI group, is posted, and its loop starts", async () => {
  const fake = env({ answers: [DONE, DONE], locks: [], asked: ASKED });
  await fake.open();
  await settle();

  const tabs = [...fake.opened.values()].map(({ url, active, groupId, open }) => ({ url, active, groupId, open }));
  assert.deepEqual(tabs, ASKED.map(({ url }) => ({ url, active: false, groupId: 5, open: true })));
  assert.deepEqual(fake.tabsPosted(), [["/api/browser/code-fills/42/tab", 100], ["/api/browser/code-fills/43/tab", 101]]);
  assert.deepEqual(fake.readsPosted(), [["/api/browser/code-fills/42", 100], ["/api/browser/code-fills/43", 101]]);
});

test("a tab post answered 409, or lost as applAI stops: the tab just opened is closed, no loop starts; the next round opens one", async () => {
  for (const status of [409, 0]) {
    const fake = env({ answers: [DONE], locks: [], asked: [ASKED[0]] });
    fake.state.tabStatus = status;
    await fake.open();
    await settle();
    assert.deepEqual([fake.of("remove"), fake.opened.get(100).open, fake.readsPosted()], [[["remove", 100]], false, []]);

    fake.state.tabStatus = 202; // applAI still lists it: the next round opens one tab, posted once
    await fake.open();
    await settle();
    assert.deepEqual([fake.tabsPosted().at(-1), [...fake.opened.values()].filter((tab) => tab.open).length], [["/api/browser/code-fills/42/tab", 101], 1]);
    assert.deepEqual(fake.readsPosted(), [["/api/browser/code-fills/42", 101]]);
  }
});

test("applAI unreachable: no tab opens", async () => {
  const fake = env({ answers: [], locks: [], asked: ASKED });
  fake.state.down = true;
  await fake.open();
  assert.equal(fake.opened.size, 0);
});

test("the minute's alarm and a wake from applAI's page at once: one tab per application; a wake from another page opens none", async () => {
  const fake = env({ answers: [DONE, DONE], locks: [], asked: ASKED }), listeners = {}, real = { chrome: globalThis.chrome, fetch: globalThis.fetch };
  const on = (name) => ({ addListener: (listener) => { listeners[name] = listener; } });
  const runtime = { ...fake.chrome.runtime, id: "applai", getURL: (path) => `chrome-extension://applai/${path}`, onMessage: on("message") };
  [globalThis.chrome, globalThis.fetch] = [{ ...fake.chrome, runtime, alarms: { onAlarm: on("alarm") }, tabs: { ...fake.chrome.tabs, onUpdated: on("updated") } }, fake.fetch];
  try {
    await import("./code_fill.js?wake");
    listeners.message({ type: "applai-wake" }, { id: "applai", url: "https://www.example.org/" });
    await settle();
    assert.equal(fake.opened.size, 0);

    listeners.alarm({ name: READ });
    listeners.message({ type: "applai-wake" }, { id: "applai", url: `${APPLAI}/review` });
    await settle();
    assert.deepEqual(fake.tabsPosted(), [["/api/browser/code-fills/42/tab", 100], ["/api/browser/code-fills/43/tab", 101]]);
    assert.equal(fake.opened.size, 2);
  } finally { [globalThis.chrome, globalThis.fetch] = [real.chrome, real.fetch]; }
});
