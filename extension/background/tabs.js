// The tabs the worker uses: the applAI tab group, the frame shown while a tab is in use, and the wait for a tab to load.
import { hideOverlay, showOverlay } from "../overlay.js";
import { readLanguage, t } from "../texts.js";
import { send } from "./connection.js";

const LOADED_WITHIN_MS = 30_000; // a form's tab, then it is reported as not loaded

// The title stays "ApplAI": the extension finds its open group by it, so a new one would lose the tabs.
const GROUP = { title: "ApplAI", color: "green" };

// Post the URLs of the tabs in the applAI tab group, and only those, so applAI shows whether a filled
// form's tab is still open. A group list that cannot be read posts nothing: applAI then says
// "unknown" after a while, never "closed". A post that fails changes nothing there.
export async function reportTabs(fetch = globalThis.fetch, browser = globalThis.chrome) {
  let urls;
  try {
    urls = (await groupedTabs(browser)).map((t) => t.url);
  } catch {
    return;
  }
  await send(fetch, browser, "/api/browser/tabs", { urls });
}

// The tabs in the applAI tab group, and only those. Throws when the groups cannot be listed.
async function groupedTabs(browser) {
  const groups = new Set((await browser.tabGroups.query({ title: GROUP.title })).map((g) => g.id));
  return ((await browser.tabs.query({})) ?? []).filter((t) => t.url && groups.has(t.groupId));
}

// Put a tab the extension uses in its window's applAI tab group, made when missing, so the candidate
// sees which tabs it uses. A tab already in the group is left there. Never fatal: a tab that is not
// grouped is still read, filled or submitted.
export async function groupTab(tab, browser) {
  try {
    const where = tab.windowId === undefined ? {} : { windowId: tab.windowId };
    const [group] = await browser.tabGroups.query({ ...where, title: GROUP.title });
    if (!group) {
      const created = await browser.tabs.group({ tabIds: [tab.id], createProperties: where });
      await browser.tabGroups.update(created, GROUP);
    } else if (tab.groupId !== group.id) {
      await browser.tabs.group({ groupId: group.id, tabIds: [tab.id] });
    }
  } catch { /* the tab goes on ungrouped */ }
}

// Run work while the page shows the frame of a tab in use, and remove it when the work ends, success
// or failure. A frame that cannot be drawn or removed (a page Chrome does not script) is not an error.
export async function framed(tab, browser, work) {
  const run = async (func, args) => {
    try {
      await browser.scripting.executeScript({ target: { tabId: tab.id }, func, ...(args ? { args } : {}) });
    } catch { /* the page is gone or not scriptable */ }
  };
  await readLanguage(browser);
  await run(showOverlay, [t("frame.in_use")]);
  try {
    return await work();
  } finally {
    await run(hideOverlay);
  }
}

export async function loaded(tab, browser, wait) {
  for (let waited = 0; (await browser.tabs.get(tab.id)).status !== "complete"; waited += 500) {
    if (waited >= LOADED_WITHIN_MS) throw new Error("not_loaded");
    await wait(500);
  }
}

export function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
