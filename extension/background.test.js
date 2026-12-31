// The extension's loop with fetch mocked, run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { APPLAI } from "./background/connection.js";
import {
  AGENT_TAB, COPILOT_PAGE, ENDED, EVERY_FRAME, LEVER, LIFTED, LOCKED, locksWith, validatedThen,
} from "./background/fakes.test.js";
import { lastLocks, tabLeft } from "./background/send_lock.js";
import { readForm } from "./forms.js";
import manifest from "./manifest.json" with { type: "json" };

// The worker as Chrome starts it: chrome and fetch stubbed, background.js imported afresh, so its
// real listeners are registered. asked lists the applAI paths the worker fetched; reloads, each
// chrome.runtime.reload() it called.
let started = 0;
async function startWorker(held, heldSearch) {
  const listeners = {};
  const asked = [];
  const reloads = [];
  const opened = []; // the side panel's openings
  const real = { chrome: globalThis.chrome, fetch: globalThis.fetch };
  globalThis.chrome = {
    sidePanel: { open: async (options) => { opened.push(options); throw new Error("No user gesture"); } },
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
    contextMenus: { removeAll: async () => {}, create() {}, onClicked: { addListener: (f) => { listeners.menu = f; } } },
    runtime: {
      id: "applai-extension",
      getURL: (path) => `chrome-extension://applai-extension/${path}`,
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
  // send_lock.js is not imported afresh with background.js: its locks in memory start unlisted, as in a new worker.
  for (const key of Object.keys(lastLocks)) delete lastLocks[key];
  lastLocks.tabs = null;
  await import(`./background.js?worker=${started++}`);
  const done = () => { globalThis.chrome = real.chrome; globalThis.fetch = real.fetch; };
  return { listeners, asked, reloads, opened, done, settle: () => new Promise((resolve) => setTimeout(resolve, 20)) };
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

test("a wake from the side panel asks for the locks at once, even while a round runs; from another page or a tab it starts nothing", async () => {
  let release;
  const worker = await startWorker(new Promise((resolve) => { release = resolve; }));
  const panel = { id: "applai-extension", url: "chrome-extension://applai-extension/panel.html" };
  try {
    worker.listeners.message(WAKE, PAGE); // a round, held
    await worker.settle();
    worker.listeners.message(WAKE, panel);
    await worker.settle();
    assert.equal(locksAsked(worker), 2);

    const others = [{ ...panel, tab: { id: 7 } }, { ...panel, id: "other" }, { ...panel, url: "chrome-extension://applai-extension/other.html" }];
    for (const sender of others) worker.listeners.message(WAKE, sender);
    worker.listeners.message({ type: "applai-reload" }, panel);
    await worker.settle();
    assert.deepEqual([locksAsked(worker), worker.reloads], [2, []]);
  } finally { release(); worker.done(); }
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

    // The ATS searches and the sites' sessions run beside the round: the round's order is unchanged.
    const beside = ["/api/browser/ats-search", "/api/browser/sessions"];
    assert.deepEqual(worker.asked.filter((url) => beside.includes(url)), beside);
    assert.deepEqual(worker.asked.filter((url) => !beside.includes(url)), [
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

const PANEL = { type: "applai-panel" };
const TABBED = { id: "applai-extension", url: `${APPLAI}/review`, tab: { id: 4, windowId: 2 } };

test("applAI's page opens the side panel in its tab's window at once, asking applAI nothing; Chrome refusing is silent", async () => {
  const worker = await startWorker();
  try {
    worker.listeners.message(PANEL, TABBED);
    assert.deepEqual(worker.opened, [{ windowId: 2 }]); // no await before: Chrome still takes the click
    await worker.settle(); // a rejection left unhandled would fail the run

    assert.deepEqual(worker.asked, []);
  } finally { worker.done(); }
});

test("the side panel opens for applAI's own tab only, with a message that carries nothing", async () => {
  const worker = await startWorker();
  try {
    const refused = [
      [PANEL, { ...TABBED, url: "https://www.example.org/" }],
      [PANEL, { ...TABBED, url: "http://127.0.0.1:9999/" }],
      [PANEL, { ...TABBED, url: undefined }],
      [PANEL, { ...TABBED, tab: undefined }],
      [PANEL, { ...TABBED, id: "other" }],
      [{ ...PANEL, windowId: 3 }, TABBED],
    ];
    for (const [message, sender] of refused) worker.listeners.message(message, sender);
    await worker.settle();

    assert.deepEqual([worker.opened, worker.asked, worker.reloads], [[], [], []]);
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

// The content script on applAI's page, run as Chrome runs it: a classic script on window.
async function pageWith(stored = {}) {
  const page = new EventTarget();
  const relayed = [];
  page.location = new URL(APPLAI);
  page.localStorage = { getItem: (key) => stored[key] ?? null };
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

test("the page's panel is relayed only from its own window, with no other key: another site's page cannot open it", async () => {
  const page = await pageWith();
  try {
    page.post({ type: "applai-panel" }, { origin: "https://www.example.org" });
    page.post({ type: "applai-panel" }, { from: {} }); // another window or frame
    page.post({ type: "applai-panel", windowId: 2 });
    page.post("applai-panel");
    assert.deepEqual(page.relayed, []);

    page.post({ type: "applai-panel" });
    assert.deepEqual(page.relayed, [PANEL]);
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

// applAI's language (#1463): a storage that keeps, and a menu as Chrome holds it, one per id.
async function languageWorker(kept = {}) {
  const worker = await startWorker();
  const menus = new Map(), refused = [];
  const real = { set: async (values) => { Object.assign(kept, values); }, removeAll: async () => menus.clear() };
  Object.assign(globalThis.chrome.storage.local, { get: async (key) => ({ [key]: kept[key] }), set: real.set });
  Object.assign(globalThis.chrome.contextMenus, {
    removeAll: real.removeAll,
    create: ({ id, title }) => (menus.has(id) ? refused.push(title) : menus.set(id, title)),
  });
  const say = async (type, sender = PAGE) => { worker.listeners.message({ type }, sender); await worker.settle(); };
  const install = async () => { worker.listeners.installed({ reason: "update" }); await worker.settle(); };
  return { ...worker, kept, real, refused, say, install, menu: () => menus.get("applai-question") };
}

const FRENCH_MENU = "applAI : rédiger la réponse", ENGLISH_MENU = "applAI: draft the answer";

test("English from applAI's page renames the menu at once, and it is still English once the worker starts again", async () => {
  const worker = await languageWorker();
  try {
    await worker.install();
    assert.equal(worker.menu(), FRENCH_MENU);
    await worker.say("applai-language-en");
    assert.deepEqual([worker.menu(), worker.kept.language], [ENGLISH_MENU, "en"]);
  } finally { worker.done(); }
  const again = await languageWorker(worker.kept);
  try {
    await again.install();
    assert.equal(again.menu(), ENGLISH_MENU);
    await again.say("applai-language-fr");
    assert.equal(again.menu(), FRENCH_MENU);
  } finally { again.done(); }
});

test("an unknown language, or one from another origin or port, keeps the language kept before; none or unknown kept is French", async () => {
  const worker = await languageWorker({ language: "en" });
  try {
    await worker.install();
    const refused = [{ url: "https://www.example.org/" }, { url: "http://127.0.0.1:9999/" }, {}];
    for (const sender of refused) await worker.say("applai-language-fr", sender);
    for (const type of ["applai-language-de", "applai-language"]) await worker.say(type);
    worker.listeners.message({ type: "applai-language-fr", more: 1 }, PAGE);
    await worker.settle();
    assert.deepEqual([worker.menu(), worker.kept.language], [ENGLISH_MENU, "en"]);
    for (const language of [undefined, "de"]) {
      worker.kept.language = language;
      await worker.install();
      assert.equal(worker.menu(), FRENCH_MENU);
    }
  } finally { worker.done(); }
});

test("applAI stopped: the extension keeps the last language", async () => {
  const worker = await languageWorker();
  try {
    await worker.say("applai-language-en");
    globalThis.fetch = async () => { throw new TypeError("fetch failed"); };
    worker.listeners.alarm({ name: "read-pages" });
    await worker.install();
    assert.deepEqual([worker.menu(), worker.kept.language], [ENGLISH_MENU, "en"]);
  } finally { worker.done(); }
});

test("two changes of language at once: one menu, in the last one chosen", async () => {
  const worker = await languageWorker();
  try {
    let slow = true;
    globalThis.chrome.contextMenus.removeAll = async () => {
      if (slow) { slow = false; await new Promise((resolve) => setTimeout(resolve, 5)); }
      await worker.real.removeAll();
    };
    worker.listeners.message({ type: "applai-language-fr" }, PAGE);
    worker.listeners.message({ type: "applai-language-en" }, PAGE);
    await worker.settle();
    assert.deepEqual([worker.menu(), worker.refused, worker.kept.language], [ENGLISH_MENU, [], "en"]);
  } finally { worker.done(); }
});

test("a language that cannot be kept, or a menu Chrome refuses to remake, changes nothing shown, and the next message does it", async () => {
  const worker = await languageWorker();
  try {
    await worker.install();
    globalThis.chrome.storage.local.set = async () => { throw new Error("quota"); };
    await worker.say("applai-language-en");
    assert.deepEqual([worker.menu(), worker.kept.language], [FRENCH_MENU, undefined]);
    globalThis.chrome.storage.local.set = worker.real.set;
    globalThis.chrome.contextMenus.removeAll = async () => { throw new Error("no menus"); };
    await worker.say("applai-language-en");
    assert.deepEqual([worker.menu(), worker.kept.language], [FRENCH_MENU, "en"]);
    globalThis.chrome.contextMenus.removeAll = worker.real.removeAll;
    await worker.say("applai-language-en");
    assert.equal(worker.menu(), ENGLISH_MENU);
  } finally { worker.done(); }
});

test("applAI's page sends its language at its own load and on each change, and none or an unknown one not at all", async () => {
  const stored = { "applai.language": "en" };
  const page = await pageWith(stored);
  try {
    assert.deepEqual(page.relayed, [{ type: "applai-language-en" }]);
    stored["applai.language"] = "fr";
    page.post({ type: "applai-language" }, { origin: "https://www.example.org" });
    page.post({ type: "applai-language" }, { from: {} });
    page.post({ type: "applai-language", language: "fr" });
    assert.equal(page.relayed.length, 1);
    page.post({ type: "applai-language" });
    assert.deepEqual(page.relayed.at(-1), { type: "applai-language-fr" });
  } finally { page.done(); }
  for (const unknown of [{}, { "applai.language": "de" }]) {
    const other = await pageWith(unknown);
    try {
      other.post({ type: "applai-language" });
      assert.deepEqual(other.relayed, []);
    } finally { other.done(); }
  }
});

test("a key no dictionary holds shows as itself", async () => {
  const { lookup, t } = await import("./texts.js");
  assert.deepEqual([t("no.such_key", { n: 1 }), lookup("no.such_key"), t("toString")], ["no.such_key", undefined, "toString"]);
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
