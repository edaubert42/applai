// The code fill's loop (code_fill.js) with applAI's answers, Chrome's tabs and the timers faked, as
// background.test.js does; run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { APPLAI, lockAnswer } from "./background.js";
import { codeFill, resumeCodeFills, showsSend, startCodeFill } from "./code_fill.js";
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

// applAI answers each read in turn (a Promise: once it settles) and is unreachable while down;
// Chrome has tab 7 on the form, whose fields show values; fillFields types only what differs.
function env({ answers, locks = [LOCK], outcomes = {}, known = { tabs: null } } = {}) {
  const calls = [], typed = [], values = {}, tab = { id: 7, url: FORM, status: "complete", open: true };
  const state = { down: false, onWait: () => {}, onFill: () => {}, onLock: () => {} };
  const fetch = async (url, options = {}) => {
    if (state.down) throw new TypeError("Failed to fetch");
    const path = url.replace(APPLAI, "");
    calls.push(options.body ? [path, JSON.parse(options.body)] : [path]);
    if (path === "/api/browser/locks") return Response.json(locks);
    if (path === "/api/browser/code-fills/42") return Response.json(await answers.shift());
    if (path === "/api/applications/42/files/cv") {
      return new Response(PDF, { headers: { "Content-Type": "application/pdf", "Content-Disposition": 'inline; filename="Camille_Martin_CV.pdf"' } });
    }
    return new Response(null, { status: 204 });
  };
  const stored = {};
  const chrome = {
    runtime: { getManifest: () => manifest },
    tabs: { get: async (id) => (id === tab.id && tab.open ? { ...tab } : Promise.reject(new Error(`No tab with id: ${id}.`))) },
    storage: { local: { get: async (key) => (key in stored ? { [key]: stored[key] } : {}), set: async (items) => { Object.assign(stored, items); }, remove: async () => {} } },
    scripting: {
      executeScript: async ({ target, func, files, args }) => {
        if (files) return (calls.push([files[0], target]), state.onLock(), [{}]);
        if (func === readForm) return calls.push(["read", args]) && [{ result: FIELDS }];
        if (func === showsSend) return [{ result: true }];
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
    calls, typed, tab, state, known, fetch, chrome, wait, of, answers,
    run: () => codeFill(42, 7, fetch, chrome, wait, known),
    filled: () => of("/api/browser/code-fills/42/filled").map(([, body]) => body),
  };
}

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
  assert.deepEqual(fake.of("fill")[0][3], { locked: true, hosts: HOSTS }); // lock.js's answer while it fills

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

test("a page shows a send control when a control's own label holds one of lock.js's send words", () => {
  const control = (text, attributes = {}) => ({ tagName: "BUTTON", textContent: text, getAttribute: (name) => attributes[name] ?? null });
  const page = (...controls) => ({ querySelectorAll: () => controls });

  assert.equal(showsSend(page(control("Suivant"), control("", { "aria-label": "Soumettre ma candidature" }))), true);
  assert.equal(showsSend(page(control("Suivant"), control("Enregistrer"))), false);
});
