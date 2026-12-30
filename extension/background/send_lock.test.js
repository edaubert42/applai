// The send lock of the filling agents' tabs (ADR 0011), with Chrome and applAI faked; the tests
// that start the worker are in background.test.js.
import assert from "node:assert/strict";
import { test } from "node:test";

import { APPLAI } from "./connection.js";
import { AGENT_TAB, ENDED, EVERY_FRAME, LEVER, LIFTED, LOCKED, locksWith, validatedThen } from "./fakes.test.js";
import { lastLocks, lockAnswer, sayCancelled, syncLocks, tabLeft, unlockPage } from "./send_lock.js";

test("a filling agent's tab on a web page gets the send lock in every frame, reported set once", async () => {
  const listed = [{ application_id: 3, tab_id: 7, set: false }, { application_id: 4, tab_id: 8, set: true }];
  const locks = locksWith(listed, [{ id: 7, url: LEVER, status: "complete" }, { id: 8, url: LEVER, status: "complete" }]);
  await locks.sync();
  assert.deepEqual([locks.ran, locks.posted, locks.stored["send-locks"]], [
    [[EVERY_FRAME(7), "lock.js"], [EVERY_FRAME(8), "lock.js"]], [["/api/browser/locks/3/set", { tab_id: 7 }]], { 7: LOCKED(3), 8: LOCKED(4) },
  ]);
});

test("a lock Chrome could not store is not reported set, so its agent waits; the next sync that stores it reports it", async () => {
  const locks = locksWith([{ application_id: 3, tab_id: 7, set: false }], [{ id: 7, url: LEVER, status: "complete" }]);
  const { local } = locks.browser.storage, { set } = local;
  local.set = async () => { throw new Error("QUOTA_BYTES"); };
  await locks.sync();
  assert.deepEqual([locks.ran, locks.posted], [[[EVERY_FRAME(7), "lock.js"]], []]);
  local.set = set;
  await locks.sync();
  assert.deepEqual([locks.posted, locks.stored["send-locks"]], [[["/api/browser/locks/3/set", { tab_id: 7 }]], { 7: LOCKED(3) }]);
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

test("the copilot frame is in the language kept, read again each time: a restarted worker holds none", async () => {
  const locks = locksWith([{ application_id: 3, tab_id: 7, set: true, working: true }], [{ id: 7, url: LEVER, status: "complete" }]);
  const shown = async () => {
    locks.ran.length = 0;
    await locks.sync();
    return locks.ran.find(([, script]) => script === "showOverlay")[2][0];
  };
  assert.equal(await shown(), COPILOT_FRAME);
  locks.stored.language = "en"; // kept while this worker was stopped: no message told it
  assert.equal(await shown(), "applAI is filling this tab · Wait until it is done to edit");
  const get = locks.browser.storage.local.get;
  locks.browser.storage.local.get = async (k) => (k === "language" ? Promise.reject(new Error("unreadable")) : get(k));
  assert.equal(await shown(), "applAI is filling this tab · Wait until it is done to edit");
  locks.browser.storage.local.get = get;
  locks.stored.language = "de";
  assert.equal(await shown(), COPILOT_FRAME);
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
  await locksWith(listed.map((lock) => ({ ...lock, working: undefined, send: "candidate" })), tabs, { known }).sync();
  const sent = locksWith([], tabs, { known, statuses: { 3: ENDED, 4: ENDED } });
  await sent.sync();
  assert.deepEqual([sent.closed, known.tabs], [[7, 8, 50], {}]);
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

// The candidate's clicks pass in a copilot tab no agent works in (ADR 0024): lock.js is told copilot.
test("lock.js is told copilot only in a copilot tab no agent works in, its lock failed or not", async () => {
  const told = async (entry) => (await lockAnswer(7, {}, { tabs: { 7: entry } })).copilot === true;
  const copilot = { ...LOCKED(3), copilot: true }, failed = { ...LOCKED(3), wasCopilot: true };
  assert.deepEqual(await Promise.all([copilot, failed].map(told)), [true, true]);
  const shut = [LOCKED(3), { ...copilot, working: true }, { ...failed, working: true }];
  assert.deepEqual(await Promise.all(shut.map(told)), [false, false, false]);
  const broken = { storage: { local: { get: async () => { throw new Error("storage"); } } } };
  assert.deepEqual(await lockAnswer(7, broken, { tabs: null }), { locked: true });
});

test("a click cancelled is said in the tab's page, in the language kept, naming the panel's Take over; nothing in a tab not locked, or gone", async () => {
  const locks = locksWith([], []), entry = { ...LOCKED(3), copilot: true, working: true };
  const said = async (raw) => {
    locks.ran.length = 0;
    await sayCancelled(7, locks.browser, { tabs: raw ? { 7: raw } : {} });
    return locks.ran;
  };
  const [[target, script, [french]]] = await said(entry);
  assert.deepEqual([target, script, french.includes("« Reprendre la main »")], [{ tabId: 7 }, "showNotice", true]);
  locks.stored.language = "en";
  assert.match((await said(LOCKED(3)))[0][2][0], /“Take over”/);
  assert.deepEqual([await said(null), await said(LIFTED(3))], [[], []]);
  const gone = locksWith([], [], { scriptable: false });
  await sayCancelled(7, gone.browser, { tabs: { 7: entry } });
});

test("the worker says a cancelled click when this extension's own lock.js tells it, no other sender", async () => {
  const locks = locksWith([], []), heard = [], real = globalThis.chrome, none = { addListener() {} };
  locks.stored["send-locks"] = { 7: LOCKED(3) };
  const runtime = { ...locks.browser.runtime, id: "applai", onMessage: { addListener: (listen) => heard.push(listen) }, onInstalled: none };
  const tabs = { ...locks.browser.tabs, onUpdated: none, onRemoved: none }, alarms = { get: async () => ({}), onAlarm: none };
  globalThis.chrome = { ...locks.browser, runtime, tabs, alarms, contextMenus: { onClicked: none } };
  lastLocks.tabs = null;
  try {
    await import("../background.js?cancelled");
    for (const sender of [{ id: "applai", tab: { id: 7 } }, { id: "other", tab: { id: 7 } }, { id: "applai" }]) {
      heard.forEach((listen) => listen({ type: "applai-lock-cancelled" }, sender, () => {}));
    }
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.deepEqual(locks.ran.map(([target, script]) => [target, script]), [[{ tabId: 7 }, "showNotice"]]);
  } finally { globalThis.chrome = real; }
});

test("an agent that comes to a copilot tab: the page is locked against every click before the lock is said set for it", async () => {
  const known = { tabs: null }, tabs = [{ id: 7, url: LEVER, status: "complete", groupId: -1 }];
  const listed = { application_id: 3, tab_id: 7, set: false, copilot: true };
  const before = locksWith([listed], tabs, { known });
  await before.sync();
  assert.deepEqual(before.posted, [["/api/browser/locks/3/set", { tab_id: 7 }]]);
  const env = locksWith([{ ...listed, working: true }], tabs, { known }), order = [], run = env.browser.scripting.executeScript;
  env.browser.scripting.executeScript = async (call) => {
    if (call.files) order.push([await lockAnswer(7, env.browser, known), env.posted.length]);
    return run(call);
  };
  await env.sync();
  assert.deepEqual(order, [[{ locked: true }, 0]]);
  assert.deepEqual(env.posted, [["/api/browser/locks/3/set", { tab_id: 7, working: true }]]);
});

test("a copilot lock that failed under an agent stays shut until applAI says the agent ended, applAI's silence included", async () => {
  const known = { tabs: { 7: { ...LOCKED(3), copilot: true, working: true } } }, tabs = [{ id: 7, url: LEVER, status: "complete", groupId: -1 }];
  const after = async (status) => {
    const env = locksWith([], tabs, { known, statuses: { 3: status } });
    await env.sync();
    return [(await lockAnswer(7, env.browser, known)).copilot === true, env.ran.filter(([, file]) => file === "lock.js").length];
  };
  assert.deepEqual(await after(503), [false, 0]);
  assert.deepEqual(await after({ status: "failed", tab_id: null, working: true }), [false, 0]);
  assert.deepEqual(await after({ status: "failed", tab_id: null }), [true, 1]); // the page asks again
  assert.deepEqual(await after({ status: "failed", tab_id: null }), [true, 0]);
});
