// The applAI extension's service worker: it reads offer pages with this Chrome's session, locks the
// tabs of the filling agents against sending (ADR 0011), and submits only what the candidate
// authorized (ADR 0003). The form_filler agent, and on copilot code_fill.js, fill the forms. Setup: docs/extension.md.
import { APPLAI } from "./background/connection.js";
import { addMenu, menuClicked } from "./background/menu.js";
import { readApplyPages, readPages } from "./background/reads.js";
import { readAtsSearch, readGlassdoor, readMatches } from "./background/scan_reads.js";
import { reportTabs } from "./background/tabs.js";
import { COPILOT_FIELDS, COPILOT_SAVED, copilotFields, copilotSaved, saveEdits } from "./background/copilot_edits.js";
import { CANCELLED, clearLocksOnStartup, LOCK, lockAnswer, lockLost, sayCancelled, syncLocks, tabLeft } from "./background/send_lock.js";
import { COPILOT_SEND, copilotSend, flushCopilotSends, sendForms } from "./background/sends.js";
import { checkSessions } from "./background/sessions.js";
import { LANGUAGE } from "./texts.js";

export const READ = "read-pages";
export const WAKE = "applai-wake"; // the type of the message applAI's page sends (wake.js)
const RELOAD = "applai-reload"; // the type of the message its Relancer button sends (wake.js)
const PANEL = "applai-panel"; // the type of the message it sends in the click that starts an application
const LANGUAGES = { "applai-language-fr": "fr", "applai-language-en": "en" }; // the language it shows
const SEARCHES_WITHIN_MS = 900_000; // 15 searches with 5 to 10 s pauses; a longer one is stuck
const ROUND_WITHIN_MS = 300_000; // a round, then the next alarm starts another

if (globalThis.chrome?.alarms) {
  // Chrome may clear alarms when it restarts: set the minute's one again when it is missing.
  chrome.alarms.get(READ).then((alarm) => alarm ?? chrome.alarms.create(READ, { periodInMinutes: 1 }));
  // A minute may not be enough to read every form: never two rounds at once, unless one has run
  // for 5 min, which is then stuck.
  let reading = null;
  const round = async (steps) => {
    if (reading && Date.now() - reading.at < ROUND_WITHIN_MS) return;
    const mine = (reading = { at: Date.now() });
    try {
      for (const step of steps) await step();
    } finally {
      if (reading === mine) reading = null; // a stuck round ending does not unlock a newer one
    }
  };
  // Flush pending copilot sends before syncing locks so a delivered send unlocks its tab in the same round.
  // The ATS searches are not in it (searchAts): their pauses never hold the round.
  const ALL = [saveEdits, readPages, readMatches, readGlassdoor, readApplyPages, flushCopilotSends, syncLocks, sendForms, reportTabs];
  // The ATS searches pause for minutes: they run on their own guard, never holding the round's.
  let searching = null;
  const searchAts = async () => {
    if (searching && Date.now() - searching < SEARCHES_WITHIN_MS) return;
    const mine = (searching = Date.now());
    try {
      await readAtsSearch();
    } finally {
      if (searching === mine) searching = null;
    }
  };
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name !== READ) return;
    round(ALL);
    searchAts();
    checkSessions(); // beside the round too: applAI never lists a site whose check still runs
  });
  // The wake, the reload, the panel and the language of applAI's page (wake.js): only a message with that
  // type and nothing else, from a page at applAI's own origin. The wake asks for the send lock's tabs, which
  // starts the form_filler at once (#598), and never a send; the reload reloads the extension from its folder
  // (Relancer, on applAI's services), which sends nothing; the panel opens the side panel in that window;
  // the language is kept, and the menu renamed in it.
  // lock.js's messages (applai-lock, applai-lock-cancelled, applai-copilot-fields, -saved, -send) come from this
  // extension's own content script in a tab.
  chrome.runtime.onMessage.addListener((message, sender, answer) => {
    if (!message || typeof message !== "object") return;
    const ownTab = sender?.id === chrome.runtime.id && sender.tab?.id !== undefined;
    if (message.type === COPILOT_FIELDS) {
      if (ownTab) copilotFields(sender.tab.id, message.fields, globalThis.fetch, chrome);
      return;
    }
    if (message.type === COPILOT_SAVED) {
      if (ownTab) copilotSaved(sender.tab.id, message.fields, globalThis.fetch, chrome);
      return;
    }
    if (message.type === COPILOT_SEND) {
      if (!ownTab) return;
      const url = sender.frameId ? (sender.tab?.url || message.url) : (message.url || sender.tab?.url);
      copilotSend(sender.tab.id, {
        fields: message.fields ?? null,
        readError: Boolean(message.readError),
        url: typeof url === "string" ? url : "",
        beforeText: typeof message.beforeText === "string" ? message.beforeText : "",
      }, globalThis.fetch, chrome);
      return;
    }
    if (Object.keys(message).join() !== "type") return;
    if (message.type === CANCELLED) {
      if (ownTab) sayCancelled(sender.tab.id, chrome);
      return;
    }
    if (message.type === LOCK) {
      if (!ownTab) return;
      lockAnswer(sender.tab.id, chrome).then(answer);
      return true; // answered once the locks are read
    }
    if (![WAKE, RELOAD, PANEL, ...Object.keys(LANGUAGES)].includes(message.type)) return;
    // The side panel's (panel/lock.js), once the candidate took a tab over: at once, whatever round runs.
    if (message.type === WAKE && sender?.id === chrome.runtime.id && !sender.tab && sender.url === chrome.runtime.getURL("panel.html")) {
      syncLocks();
      return;
    }
    if (!sender?.url || new URL(sender.url).origin !== new URL(APPLAI).origin) return;
    if (message.type === RELOAD) chrome.runtime.reload();
    else if (message.type === WAKE) round([syncLocks]);
    else if (Object.hasOwn(LANGUAGES, message.type)) {
      // Not kept, or the menu not remade: the page's next load sends it again.
      chrome.storage.local.set({ [LANGUAGE]: LANGUAGES[message.type] }).then(() => addMenu(chrome)).catch(() => {});
    }
    // Before any await: Chrome takes the page's click only until then.
    else if (ownTab) chrome.sidePanel.open({ windowId: sender.tab.windowId }).catch(() => {});
  });
  // Installed, reloaded or updated: ask applAI for its pages at once, so applAI sees it connected
  // within seconds, not at the next alarm. It reads pages only: it sends nothing.
  // It also makes the menu « applAI : rédiger la réponse » (background/menu.js).
  chrome.runtime.onInstalled.addListener(() => {
    round([readPages]);
    addMenu(chrome).catch(() => {});
  });
  chrome.contextMenus.onClicked.addListener((info, tab) => menuClicked(info, tab, chrome));
  chrome.runtime.onStartup?.addListener(() => clearLocksOnStartup());
  // A tab that loads may be a filling agent's: its lock is set at once, not at the next round.
  chrome.tabs.onUpdated.addListener((tabId, info) => {
    if (info?.url) tabLeft(tabId, info.url, globalThis.fetch, chrome);
    if (info?.status) syncLocks();
  });
  chrome.tabs.onRemoved.addListener((tabId) => lockLost(tabId, globalThis.fetch, chrome));
}
