// The sends the worker clicks (sendForms) or watches (copilotSend), with fetch and Chrome mocked (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { readForm } from "../forms.js";
import manifest from "../manifest.json" with { type: "json" };
import { isConfirmed, submitForm } from "../send.js";
import { APPLAI } from "./connection.js";
import { COPILOT_PAGE, copilotEnv, faked, IN_GROUP, LEVER, LOCKED, OFFER, plain, SENT } from "./fakes.test.js";
import { flushCopilotSends, sendForms } from "./sends.js";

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
  { tabs = [{ id: 7, url: LEVER, status: "complete", windowId: 1, groupId: -1 }], groups = [], submit = { ok: true, beforeText: "Form", url: LEVER }, tabAfter, confirmedAfter = true, postStatus = 204, pending = new Map(), stored = {}, storeFails = false, sending = { now: false }, shown = null } = {},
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
        set: async (items) => {
          if (storeFails) throw new Error("quota");
          calls.push(["store", Object.keys(items)]);
          Object.assign(stored, structuredClone(items));
        },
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
        (func === isConfirmed && calls.push(["confirm", args]), calls.push(["run", target, func]) && (func === readForm ? read(args)
          : submit instanceof Error && func === submitForm ? Promise.reject(submit)
          : [{ result: func !== isConfirmed ? submit : typeof confirmedAfter === "function" ? await confirmedAfter() : confirmedAfter }])),
    },
  };
  await sendForms(
    async (url, init) => {
      calls.push([url, init]);
      if (url === `${APPLAI}/api/browser/sends`) return Response.json(sends.map((s) => ({ tab_id: 7, ...s })));
      if (postStatus === null) throw new Error("down");
      return new Response(null, { status: postStatus });
    },
    chrome,
    async (ms) => { calls.push(["wait", ms]); await new Promise((done) => setImmediate(done)); }, // after any read
    pending, sending,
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

const clicks = (log) => log.filter(([k, , fn]) => k === "run" && fn === submitForm).length;

test("sendForms waits for a slow site's confirmation, a CV still uploading, before it calls a send not confirmed (#1306)", async () => {
  let checks = 0;
  const slow = await sendFormsWith([{ application_id: 38, url: LEVER }], { confirmedAfter: () => ++checks === 31 }); // at once, then 30 s
  assert.deepEqual([clicks(slow), slow.at(-1)], [1, [`${APPLAI}/api/browser/sends/38`, { ...SENT, body: "{}" }]]);
});

test("a send whose worker stops while it waits is reported not confirmed by the next one, and never clicked again (#1306)", async () => {
  const stored = {}, send = [{ application_id: 39, url: LEVER }];
  await new Promise((waiting) => { sendFormsWith(send, { stored, confirmedAfter: () => new Promise(() => waiting()) }); });
  const next = await sendFormsWith(send, { stored });
  const notConfirmed = [`${APPLAI}/api/browser/sends/39/failure`, { ...SENT, body: JSON.stringify({ reason: "not_confirmed" }) }];
  assert.deepEqual([clicks(next), next.at(-1), stored], [0, notConfirmed, {}]);
});

test("a round that starts while an earlier one waits for a confirmation sends nothing: each form is clicked once (#1306)", async () => {
  const shared = { stored: {}, sending: { now: false }, pending: new Map() };
  const send = [{ application_id: 41, url: LEVER }, { application_id: 42, url: LEVER }];
  let confirm, first, checks = 0;
  await new Promise((waiting) => {
    first = sendFormsWith(send, { ...shared, confirmedAfter: () => ++checks > 1 || new Promise((done) => { confirm = done; waiting(); }) });
  });
  const second = await sendFormsWith(send, shared);
  confirm(true);
  const done = await first;
  assert.deepEqual([second, clicks(done), shared.stored], [[], 2, {}]);
  const posted = done.filter(([url]) => String(url).startsWith(`${APPLAI}/api/browser/sends/`)).map(([url]) => url);
  assert.deepEqual(posted, [41, 42].map((id) => `${APPLAI}/api/browser/sends/${id}`));
  assert.equal(clicks(await sendFormsWith([{ application_id: 43, url: LEVER }], shared)), 1); // the next round sends again
});

test("a send that cannot be noted before its click is not clicked (#1306)", async () => {
  const log = await sendFormsWith([{ application_id: 40, url: LEVER }], { storeFails: true });
  assert.deepEqual([clicks(log), log.at(-1)], [0, [`${APPLAI}/api/browser/sends/40/failure`, { ...SENT, body: JSON.stringify({ reason: "not_sent" }) }]]);
});

test("sendForms sends only in the tab of the last fill: another tab on the same form is never clicked", async () => {
  const before = { id: 6, url: LEVER, status: "complete", windowId: 1, groupId: -1 }, last = { ...before, id: 7 };
  const inTab = async (tabs, tab_id) => {
    const log = await sendFormsWith([{ application_id: 37, url: LEVER, tab_id }], { tabs });
    return [log.filter(([k, , fn]) => k === "run" && fn === submitForm).map(([, target]) => target.tabId), log.at(-1)];
  };
  const noTab = [`${APPLAI}/api/browser/sends/37/failure`, { ...SENT, body: JSON.stringify({ reason: "no_tab" }) }];

  assert.deepEqual(await inTab([before, last], 7), [[7], [`${APPLAI}/api/browser/sends/37`, { ...SENT, body: "{}" }]]);
  assert.deepEqual(await inTab([before], 7), [[], noTab]); // the last fill's tab closed, the one before open
  assert.deepEqual(await inTab([before], null), [[], noTab]); // it closed before final validation
  assert.deepEqual(await inTab([{ ...last, url: OFFER }], 7), [[], noTab]); // it left the form
});

test("only a send clicked in shadow roots has its confirmation read there too (#1335)", async () => {
  for (const [shadows, args] of [[true, [LEVER, "Form", null, true]], [false, [LEVER, "Form"]]]) {
    const log = await sendFormsWith([{ application_id: 44, url: LEVER }], { submit: { ok: true, beforeText: "Form", shadows } });
    assert.deepEqual(log.find(([k]) => k === "confirm")[1], args);
  }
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

// Before the form is filled (ADR 0024): the tab's entry is copilot's, not yet the candidate's to send (reads).
const EARLY = { ...LOCKED(42), copilot: true };
const ways = (env) => env.posts().map(([url]) => url.split("/").at(-1));

test("a send before the form is filled is watched and posted, also when an agent started since or the lock failed", async () => {
  for (const entry of [EARLY, { ...EARLY, working: true }, { ...LOCKED(42), wasCopilot: true }]) {
    const env = copilotEnv({ locks: { 7: entry } });
    await env.runSend({ fields: COPILOT_PAGE });
    assert.deepEqual(ways(env), ["fields", "sent"], JSON.stringify(entry));
  }
  for (const entry of [LOCKED(42), { ...EARLY, lifted: true }]) { // an agent's own tab, one sent already
    const env = copilotEnv({ locks: { 7: entry } });
    await env.runSend({ fields: COPILOT_PAGE });
    assert.deepEqual(env.calls, [], JSON.stringify(entry));
  }
});

test("before the form is filled another address confirms no send, only the site's words do; once filled it does", async () => {
  const moved = async (entry, confirmedAfter) => {
    const env = copilotEnv({ locks: { 7: entry }, confirmedAfter });
    env.chrome.tabs.get = async (id) => ({ id, status: "complete", url: `${LEVER}/2` });
    const asked = [], run = env.chrome.scripting.executeScript;
    env.chrome.scripting.executeScript = (call) => (call.func === isConfirmed && asked.push(call.args), run(call));
    await env.runSend({ fields: COPILOT_PAGE });
    return [ways(env).at(-1), asked[0]];
  };
  assert.deepEqual(await moved(EARLY, false), ["unconfirmed", ["", "Form"]]);
  assert.deepEqual(await moved(EARLY, true), ["sent", ["", "Form"]]);
  assert.deepEqual(await moved({ ...EARLY, reads: true }, false), ["sent", undefined]);
  const page = (text) => fakeDom({ text, href: `${LEVER}/2` });
  assert.equal(isConfirmed("", "Form", page("Vos expériences")), false);
  assert.equal(isConfirmed("", "Form", page("Merci, candidature envoyée")), true);
});

test("a send before the form is filled that applAI does not take is kept and posted again", async () => {
  const stored = {}, down = copilotEnv({ locks: { 7: EARLY }, postStatus: null, stored });
  await down.runSend({ fields: COPILOT_PAGE });
  const up = copilotEnv({ locks: {}, stored, pending: new Map() });
  await flushCopilotSends(up.fetch, up.chrome, up.pending, up.watching);
  assert.deepEqual([ways(up), stored], [["sent"], {}]);
});
