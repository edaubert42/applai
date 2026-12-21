// What several test files of the worker share: fictional pages, and Chrome's tab groups and overlay, faked.
import manifest from "../manifest.json" with { type: "json" };
import { hideOverlay, showOverlay } from "../overlay.js";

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
