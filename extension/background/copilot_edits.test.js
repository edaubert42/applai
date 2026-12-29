// What the candidate types in a copilot tab (ADR 0014), saved by copilot_edits.js, run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { copilotFields, copilotSaved } from "./copilot_edits.js";
import { APPLAI } from "./connection.js";
import { COPILOT_PAGE, copilotEnv, LOCKED, SENT } from "./fakes.test.js";

test("copilotFields posts page fields for a copilot tab and ignores an agent's own tab or offline applAI", async () => {
  const ok = copilotEnv();
  await copilotFields(7, COPILOT_PAGE, ok.fetch, ok.chrome, ok.known);
  assert.deepEqual(ok.posts(), [[`${APPLAI}/api/browser/copilot/42/fields`, { ...SENT, body: JSON.stringify({ fields: COPILOT_PAGE }) }]]);
  const locked = copilotEnv({ locks: { 7: LOCKED(42, false) } });
  await copilotFields(7, COPILOT_PAGE, locked.fetch, locked.chrome, locked.known);
  assert.deepEqual(locked.calls, []);
  const down = copilotEnv({ postStatus: null });
  await copilotFields(7, COPILOT_PAGE, down.fetch, down.chrome, down.known);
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

test("a page the candidate turns before the form is filled posts its fields, and saves none for a retry", async () => {
  const env = copilotEnv({ locks: { 7: { ...LOCKED(42), copilot: true } }, read: COPILOT_PAGE });
  await copilotFields(7, COPILOT_PAGE, env.fetch, env.chrome, env.known);
  await copilotSaved(7, COPILOT_PAGE, env.fetch, env.chrome, env.known, env.pending);
  await env.save();
  assert.deepEqual(env.posts().map(([url]) => url), [`${APPLAI}/api/browser/copilot/42/fields`]);
});
