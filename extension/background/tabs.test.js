// The applAI tab group the worker reports, run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import manifest from "../manifest.json" with { type: "json" };
import { APPLAI } from "./connection.js";
import { IN_GROUP, LEVER, OFFER, SENT } from "./fakes.test.js";
import { framed, reportTabs } from "./tabs.js";

test("the frame of a tab in use is in the language kept: French when none, English once chosen", async () => {
  const stored = {}, shown = [];
  const chrome = {
    storage: { local: { get: async (k) => ({ [k]: stored[k] }) } },
    scripting: { executeScript: async ({ args }) => { if (args) shown.push(...args); } },
  };
  await framed({ id: 7 }, chrome, async () => {});
  stored.language = "en";
  await framed({ id: 7 }, chrome, async () => {});
  assert.deepEqual(shown, ["applAI utilise cet onglet", "applAI is using this tab"]);
});

// The URLs of the tabs of the applAI group, posted each minute so applAI shows which forms are still open.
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

test("reportTabs posts the URLs of the tabs in the applAI group, and never another tab's", async () => {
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
