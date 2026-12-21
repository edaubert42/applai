// What several test files of the worker share: fictional pages, and Chrome's tab groups, overlay and copilot tab, faked.
import { readForm } from "../forms.js";
import manifest from "../manifest.json" with { type: "json" };
import { hideOverlay, showOverlay } from "../overlay.js";
import { isConfirmed } from "../send.js";
import { saveEdits } from "./copilot_edits.js";
import { APPLAI } from "./connection.js";
import { syncLocks } from "./send_lock.js";
import { copilotSend } from "./sends.js";

export const VERSION = { "X-ApplAI-Extension": manifest.version };
export const SENT = { method: "POST", headers: { "Content-Type": "application/json", ...VERSION } };
export const OFFER = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/4521-data-engineer";
export const LINKEDIN = "https://www.linkedin.com/jobs/view/4100000000";
export const LEVER = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer/apply";
export const IN_GROUP = [{ id: 100, windowId: 1, title: "ApplAI", color: "green" }];

// Tab groups and the overlay, faked. Every group and overlay call goes to the log in order with the
// other calls; the helpers of the tests return the other calls alone, and the log as `.log`.
export function faked(log, { groups = [], inGroup = new Map() } = {}) {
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

const MARKS = ["group", "group-update", "overlay"]; // the log's calls faked() adds: plain() leaves them out

export function plain(log) {
  const calls = log.filter(([kind]) => !MARKS.includes(kind));
  return Object.defineProperty(calls, "log", { value: log }); // not enumerable: deepEqual ignores it
}

// The send lock of the filling agents' tabs (ADR 0011): applAI lists them, Chrome has these tabs.
export function locksWith(listed, tabs, { scriptable = true, known = { tabs: null }, statuses = {} } = {}) {
  const posted = [], ran = [], stored = {};
  const fetch = async (url, options) => {
    if (url === `${APPLAI}/api/browser/locks`) return Response.json(listed);
    const status = url.match(/\/api\/browser\/locks\/(\d+)$/)?.[1];
    if (status) {
      const answer = statuses[status];
      return typeof answer === "number" ? new Response(null, { status: answer })
        : Response.json(typeof answer === "object" ? answer : { status: answer, tab_id: null });
    }
    posted.push([url.replace(APPLAI, ""), JSON.parse(options.body)]);
    return new Response(null, { status: 204 });
  };
  const moved = [], closed = [], tab = (id) => tabs.find((t) => t.id === id);
  const browser = {
    runtime: { getManifest: () => manifest },
    tabs: {
      get: async (id) => tab(id) ?? Promise.reject(new Error(`No tab ${id}`)),
      query: async ({ groupId }) => tabs.filter((t) => t.groupId === groupId),
      remove: async (id) => { closed.push(id); }, // the tab stays listed: a second close would show
      group: async ({ groupId, tabIds }) => {
        moved.push(["group", groupId, tabIds]);
        for (const id of tabIds) tab(id).groupId = groupId;
        return groupId;
      },
      ungroup: async (id) => { moved.push(["ungroup", id]); tab(id).groupId = -1; },
    },
    storage: { local: { get: async (k) => ({ [k]: stored[k] }), set: async (v) => { Object.assign(stored, v); } } },
    scripting: { executeScript: async ({ target, files, func, args }) => {
      ran.push([target, files?.[0] ?? func.name, ...(args ? [args] : [])]);
      if (!scriptable) throw new Error("Cannot access contents of the page.");
      return [{}];
    } },
  };
  return { sync: () => syncLocks(fetch, browser, known), posted, ran, moved, closed, stored, known, browser, fetch };
}

export const FIELDS = [{ label: "CV", type: "file", required: true, options: [] }];
export const ASKED = { headers: VERSION };

// Chrome's tabs and scripting, mocked: a tab with this status, a page whose script returns these fields.
export function chromeWith(calls, { status = "complete", fields = FIELDS, groups = [] } = {}) {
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
        fake.overlay(target.tabId, func) ||
        (calls.push(["run", target, func, ...(args ? [args] : [])]) && [{ result: fields }]),
    },
  };
}

export const EVERY_FRAME =(tabId) => ({ tabId, allFrames: true });

export const LOCKED = (applicationId, reads = false) => ({ applicationId, reads });

// Once its application is sent or dropped (#762), an agent's tab closes, with its group's blank tab.
export const ENDED = { status: "lifted", tab_id: null, ended: true, hosts: ["jobs.lever.co"] };
export const LIFTED = (applicationId, group) => ({ ...LOCKED(applicationId), lifted: true, ...(group === undefined ? {} : { group }) });
export const AGENT_TAB = () => ({ id: 7, url: LEVER, status: "complete", groupId: 300 }); // in its agent's group

// Application 3's agent locks tab 7; final validation lifts it (two syncs); then applAI answers end.
export async function validatedThen(end, tabs, meanwhile = () => {}) {
  const known = { tabs: null };
  await locksWith([{ application_id: 3, tab_id: 7, set: true }], tabs, { known }).sync();
  const validated = locksWith([], tabs, { known, statuses: { 3: "lifted" } });
  await validated.sync();
  await validated.sync();
  meanwhile();
  const ended = locksWith([], tabs, { known, statuses: { 3: end } });
  await ended.sync();
  return { validated, ended, known };
}

export const COPILOT_PAGE = [{ label: "Ville", value: "Lyon 3e" }, { label: "CV", file: "CV_Jeanne_Dupont.pdf" }];

export function copilotEnv({ locks = { 7: LOCKED(42, true) }, confirmedAfter = true, postStatus = 204, stored = {}, pending = new Map(), watching = new Set(), waitImpl, read = null, hang = false } = {}) {
  const calls = [];
  const chrome = {
    runtime: { getManifest: () => manifest },
    tabs: { get: async (id) => ({ id, status: "complete", url: LEVER }) },
    storage: { local: {
      get: async (k) => (k === null ? structuredClone(stored) : k in stored ? { [k]: structuredClone(stored[k]) } : {}),
      set: async (v) => calls.push(["store", Object.keys(v)]) && Object.assign(stored, structuredClone(v)),
      remove: async (k) => { delete stored[k]; },
    } },
    scripting: { executeScript: async ({ target, func }) => {
      calls.push(["run", target, func.name]);
      if (hang && func === readForm) return new Promise(() => {});
      return [{ result: func === isConfirmed ? confirmedAfter : func === readForm ? read : null }];
    } },
  };
  const fetch = async (url, init) => {
    calls.push([url, init]);
    if (postStatus === null) throw new TypeError("fetch failed");
    return new Response(null, { status: postStatus });
  };
  const wait = waitImpl ?? (async (ms) => { calls.push(["wait", ms]); });
  const known = { tabs: locks };
  const posts = () => calls.filter(([k]) => typeof k === "string" && k.startsWith(APPLAI));
  const runSend = (msg) => copilotSend(7, { url: LEVER, beforeText: "Form", ...msg }, fetch, chrome, wait, known, pending, watching);
  const save = () => saveEdits(fetch, chrome, wait, known, pending);
  return { calls, posts, runSend, save, chrome, fetch, known, stored, pending, watching };
}
