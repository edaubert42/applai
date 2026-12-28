// The menu « applAI : rédiger la réponse » on a box of the page (contexts: editable). Its click opens
// the side panel on that tab at once (chrome.sidePanel.open: the click is the gesture Chrome asks
// for), and keeps the tab and the words selected in chrome.storage.session for the panel
// (panel/question.js), which finds the box the click focused. It reads nothing in the page, posts
// nothing and sends nothing (ADR 0003).
import { readLanguage, t } from "../texts.js";

export const MENU = "applai-question";
export const QUESTION = "applai-question"; // chrome.storage.session's key: { tabId, selection }

// Made once installed or updated, and again when the language changes: Chrome keeps it; the one made
// before goes first. One at a time: two at once would keep the first one's title.
let making = Promise.resolve();
export const addMenu = (chrome) => (making = making.catch(() => {}).then(async () => {
  await chrome.contextMenus.removeAll();
  await readLanguage(chrome);
  chrome.contextMenus.create({ id: MENU, title: t("menu.write_answer"), contexts: ["editable"] });
}));

export function menuClicked(info, tab, chrome) {
  if (info?.menuItemId !== MENU || tab?.id === undefined) return;
  chrome.sidePanel.open({ tabId: tab.id }).catch(() => {}); // first, while the gesture holds
  chrome.storage.session.set({ [QUESTION]: { tabId: tab.id, selection: info.selectionText ?? "" } }).catch(() => {});
}
