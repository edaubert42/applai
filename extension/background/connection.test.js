// The worker's calls to applAI: the version it sends, and the reload when applAI ships a newer one.
import assert from "node:assert/strict";
import { test } from "node:test";

import manifest from "../manifest.json" with { type: "json" };
import { isConfirmed } from "../send.js";
import { APPLAI } from "./connection.js";
import { faked, IN_GROUP, LEVER, LINKEDIN, OFFER } from "./fakes.test.js";
import { readApplyPages, readPages } from "./reads.js";
import { sendForms } from "./sends.js";
import { reportTabs } from "./tabs.js";

// The extension at the manifest's version, asking applAI for its pages; applAI answers with this
// shipped version. reloads counts chrome.runtime.reload(); stored is chrome.storage.local.
function shippedBy(shipped, { stored = {}, readable = true } = {}) {
  const reloads = [];
  const browser = {
    runtime: { getManifest: () => manifest, reload: () => reloads.push("reload") },
    storage: {
      local: {
        get: async (key) => { if (!readable) throw new Error("storage unavailable"); return key in stored ? { [key]: stored[key] } : {}; },
        set: async (items) => { if (!readable) throw new Error("storage unavailable"); Object.assign(stored, items); },
      },
    },
  };
  const fetch = async () => Response.json([], { headers: { "X-ApplAI-Shipped-Extension": shipped } });
  return { reloads, stored, ask: () => readPages(fetch, browser) };
}

const bump = (version) => version.split(".").map((part, i, parts) => (i === parts.length - 1 ? Number(part) + 1 : part)).join(".");

test("an answer with a shipped version newer than the manifest's reloads the extension once, and later answers for it do not", async () => {
  const newer = shippedBy(bump(manifest.version));

  await newer.ask();
  await newer.ask();
  await newer.ask();

  assert.deepEqual(newer.reloads, ["reload"]);
  assert.equal(newer.stored["reloaded-for"], bump(manifest.version)); // the copy failed: no loop
});

test("calls answered together reload the extension once", async () => {
  const newer = shippedBy(bump(manifest.version));

  await Promise.all([newer.ask(), newer.ask(), newer.ask()]);

  assert.deepEqual(newer.reloads, ["reload"]);
});

test("a version shipped after the one it reloaded for reloads it again", async () => {
  const newer = shippedBy(bump(bump(manifest.version)), { stored: { "reloaded-for": bump(manifest.version) } });

  await newer.ask();

  assert.deepEqual(newer.reloads, ["reload"]);
  assert.equal(newer.stored["reloaded-for"], bump(bump(manifest.version)));
});

test("the same or an older shipped version, or none valid, reloads nothing", async () => {
  for (const shipped of [manifest.version, "0.0.1", `${manifest.version}.0`, "", "newer", "9.0.0-beta"]) {
    const answered = shippedBy(shipped);
    await answered.ask();
    assert.deepEqual([answered.reloads, answered.stored], [[], {}], shipped);
  }
});

test("versions are compared as numbers, not as text", async () => {
  const answered = shippedBy("0.10.0");
  const old = { ...manifest, version: "0.9.0" };
  const browser = { runtime: { getManifest: () => old, reload: () => answered.reloads.push("reload") }, storage: { local: { get: async () => ({}), set: async () => {} } } };

  await readPages(async () => Response.json([], { headers: { "X-ApplAI-Shipped-Extension": "0.10.0" } }), browser);

  assert.deepEqual(answered.reloads, ["reload"]);
});

test("when it cannot keep the version it reloaded for, it does not reload: no loop", async () => {
  const answered = shippedBy(bump(manifest.version), { readable: false });

  await answered.ask();

  assert.deepEqual(answered.reloads, []);
});

test("every fetch to applAI carries X-ApplAI-Extension with the manifest's version, never external sites", async () => {
  const seen = [];
  const chrome = { runtime: { getManifest: () => manifest } };
  const record = (handler) => async (url, init) => {
    seen.push([url, init?.headers?.["X-ApplAI-Extension"]]);
    return handler(url, init);
  };
  const ok = (body) => new Response(body, { status: body ? 200 : 204 });
  await readPages(record(async (u) => (u.endsWith("/pages") ? Response.json([{ offer_id: 7, url: OFFER }]) : ok(u.startsWith(APPLAI) ? null : "<html>offer</html>"))), chrome, async () => {});
  await readApplyPages(record(async (u) => (u.endsWith("/apply-links") ? Response.json([{ application_id: 3, url: LINKEDIN }]) : ok(u.startsWith(APPLAI) ? null : "<html>li</html>"))), chrome);
  const fake = faked([], {});
  await sendForms(record(async (u) => (u.endsWith("/sends") ? Response.json([{ application_id: 22, url: LEVER, tab_id: 7 }]) : ok(null))), {
    ...chrome, ...fake, storage: { local: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
    tabs: { ...fake.tabs, query: async () => [{ id: 7, url: LEVER, status: "complete", windowId: 1, groupId: -1 }], get: async (id) => ({ id, status: "complete", url: LEVER }) },
    scripting: { executeScript: async ({ func }) => [{ result: func === isConfirmed ? true : { ok: true, beforeText: "Form" } }] },
  }, async () => {}, new Map());
  await reportTabs(record(async () => ok(null)), { ...chrome, tabGroups: { query: async () => IN_GROUP }, tabs: { query: async () => [{ id: 1, url: LEVER, groupId: 100 }] } });

  const applaiCalls = seen.filter(([u]) => u.startsWith(APPLAI));
  const externalCalls = seen.filter(([u]) => !u.startsWith(APPLAI));
  assert.ok(applaiCalls.some(([u]) => u.includes("/sends")) && externalCalls.length >= 2);
  for (const [url, version] of applaiCalls) assert.equal(version, manifest.version, url);
  for (const [url, version] of externalCalls) assert.equal(version, undefined, url);
});
