// The side panel on a tab an agent reads, fills or filled (ADR 0011): whose application it is, whether
// its send is locked and why, and Take over, which posts the takeover (ADR 0023, 0026: it ends the
// agent's run first, 10 s at most), then waits for the tab's lock to let the send through. The tab's
// entry in chrome.storage.local (background/send_lock.js) names the application; applAI says the rest.
// On copilot's panel, what stands above the overview: Take over while an agent works in the tab, then
// that the send is the candidate's. It clicks nothing in the page and sends nothing (ADR 0003).
import { lockedTabs, lockEntry } from "../background/send_lock.js";
import { APPLAI, button, call, h, offerCard, problemList, statusPath, tags, unconfirmed, worded } from "../popup.js";
import { lookup, t } from "../texts.js";

const WAKE = "applai-wake"; // background.js's: the worker asks applAI for the locks at once
const FILLED = ["filled", "reviewed", "form_checked"];
export const ENDED = { sent: "lock.sent", refused: "lock.refused", dropped: "lock.dropped" }; // keys, as NONE and every line's
export const NONE = "lock.none";
export const sentence = (key) => lookup(key) ?? key;
const UNLOCKING = "lock.unlocking";
const STOPPED = { key: "lock.stopped", link: true };
const OLD = { key: "lock.old", over: true };

export const entryOf = async (tabId) => lockEntry((await lockedTabs(chrome, {}))[String(tabId)]);
export const refusalOf = ({ data, status }) => (typeof data?.detail === "string" ? worded(data.detail) : t("lock.refused_status", { status }));

// The line for the tab, the first case that holds, null when the tab is copilot's. key: its sentence's
// in the dictionaries; link: it names applAI; unlock: Take over, wherever applAI may take the tab (it
// refuses with its own sentence otherwise); over: nothing more is waited for. The entry is
// read first, then the lock, then the application: a lifted entry is never read with an older application.
function lineOf(tabId, entry, lock, review, status) {
  const { state, fill_again: again, fill_error: failed } = review;
  const here = lock.tab_id === tabId, elsewhere = lock.tab_id !== null && !here, filled = FILLED.includes(state);
  if (state in ENDED) return { key: ENDED[state], over: true };
  if (state === "validated" && !again) {
    if (elsewhere) return OLD;
    if (review.send_authorized && review.form_url) return { key: "lock.sending" };
    if (review.send_error === "send_not_confirmed") return { key: "lock.not_confirmed" };
    if (!entry.lifted) return { key: UNLOCKING };
    return { key: review.send_error ? "lock.send_failed" : "lock.unlocked" };
  }
  if (entry.lifted) { // validated once, and back to an earlier stage since: this tab stays unlocked
    if (again && !failed) return { key: "lock.refilling_unlocked" };
    if (elsewhere && !again) return OLD;
    return { key: "lock.outdated", link: true };
  }
  if (status.language !== null && elsewhere) return OLD; // copilot's, or taken over, in another tab
  if (status.language !== null) return here && !entry.copilot ? { key: UNLOCKING } : null;
  const mine = here && state !== "validated"; // validated, and filled again: applAI's to send
  if (lock.working && here) return { key: "lock.working", unlock: mine };
  if (again) return failed ? { ...STOPPED, unlock: mine } : { key: "lock.refilling", unlock: mine };
  if (status.failed === "read") return { key: "lock.read_failed", link: true, unlock: mine };
  if (state === "answers_checked" && failed) return { ...STOPPED, unlock: true };
  if (!filled) return { key: "lock.fills_elsewhere", unlock: true }; // the form was read in this tab
  if (lock.working) return { key: "lock.rereading", unlock: true };
  if (elsewhere) return OLD;
  if (!here) return { key: "lock.lost", link: true };
  if (review.review_error !== null) return { key: "lock.review_failed", unlock: true };
  // A form filled before Review ran on it has none, and none will come (status.review: null).
  if (review.problems === null && !(state === "filled" && status.review === null)) return { key: "lock.reviewing", unlock: true };
  return { key: "lock.to_check", unlock: true, problems: status.problems };
}

// The takeovers asked, by tab, kept when the panel opens again: "posted" until applAI answers, then
// "taken" until its application is read again.
const asked = new Map();
const wake = () => chrome.runtime.sendMessage({ type: WAKE }).catch(() => {}); // the minute's alarm syncs too

// Posts the takeover of the tab: why it is not taken over, or "" once it is.
async function takeOver(tabId, applicationId) {
  asked.set(tabId, "posted");
  let why = "";
  try {
    const answer = await call(`/api/browser/copilot/${applicationId}/take-over`, { tab_id: tabId }, "POST");
    if (!answer.ok) why = refusalOf(answer);
  } catch {
    why = t("lock.take_over.stopped");
  }
  if (why) asked.delete(tabId);
  else asked.set(tabId, "taken");
  return why;
}

// What it shows (tabId, show: the panel's draw, current(): whether this opening is the last, reopen():
// opens the panel again): read() is the tab as it is now: its line (none: copilot's, its status read
// at path), refused when applAI answers an error, else null; draw(read) shows it; refresh() reads and
// draws it again, over() says nothing more will change.
export function lockSection({ tabId, show, current, reopen }) {
  let last = null, reads = 0, drawn = "", said = "";
  const read = async () => {
    const taken = asked.get(tabId) === "taken", entry = await entryOf(tabId);
    if (!entry) return null;
    const id = entry.applicationId, lock = await call(`/api/browser/locks/${id}`), review = await call(`/api/applications/${id}/review`);
    if ([lock, review].some((answer) => answer.status === 404)) return null;
    if (!lock.ok || !review.ok) return { refused: lock.ok ? review.status : lock.status };
    const { url, title, company } = review.data, path = statusPath(url, { title, company }), status = await call(path);
    if (!status.ok) return { refused: status.status };
    if (taken) asked.delete(tabId);
    const card = { title, company, tags: tags(status.data) };
    if (status.data.language !== null && lock.data.tab_id === tabId) { // as the window's click keeps it (popup.js)
      await chrome.storage.session.set({ [`copilot-tab:${tabId}`]: { url, card, title, company } });
    }
    return { id, url, path, card, status: status.data, line: lineOf(tabId, entry, lock.data, review.data, status.data) };
  };
  const draw = (now) => {
    if (last && last.line.key !== now.line.key) said = ""; // the refusal was of the line before
    last = now;
    const waiting = asked.has(tabId), line = waiting ? { key: UNLOCKING } : now.line;
    const shape = JSON.stringify([line, now.card, said, waiting]);
    if (shape === drawn) return;
    drawn = shape;
    show(offerCard(now.card), h("p", { class: "note lock" }, sentence(line.key)),
      line.problems?.length > 0 && h("div", { class: "block warn review" }, problemList(line.problems)),
      line.unlock && button(t("lock.take_over"), unlock, "start"),
      said && h("p", { class: "note" }, said),
      line.link && h("div", { class: "actions" }, h("a", { class: "voir", href: APPLAI, target: "_blank", rel: "noopener" }, t("lock.open_applai"))));
    if (line.key === UNLOCKING && !waiting) wake();
  };
  const refresh = async () => {
    const mine = ++reads;
    try {
      const now = await read();
      if (mine !== reads || !current() || now?.refused) return; // an older read, or applAI's error: as it was
      if (now?.line) draw(now);
      else await reopen(); // copilot's from now on, or no application's any more
    } catch { /* applAI is down for now: the panel stays as it was */ }
  };
  const unlock = async () => {
    if (asked.has(tabId)) return; // a second click while applAI answers posts nothing
    said = "";
    const taking = takeOver(tabId, last.id);
    draw(last);
    said = await taking;
    draw(last);
    await refresh();
  };
  return { read, draw, refresh, over: () => Boolean(last?.line.over) };
}

// What stands above copilot's overview (applicationId, tabId, current(): the status read last, redraw: the
// panel's draw, reopen): while an agent works in the tab, Take over; in a tab whose send is the
// candidate's and that code does not fill, that it is unlocked; after a send click applAI saw no
// confirmation of, « Je l'ai envoyée », and never « clique ». lock(entry) takes the tab's entry.
export function sendSection({ applicationId, tabId, current, redraw, reopen, entry: first }) {
  let entry = first, posting = false, said = "";
  const works = () => Boolean(entry?.working && !(current().state in ENDED));
  const unlocked = () => Boolean(entry && !entry.working && (entry.reads || current().taken_over) && current().by_code === false && !(current().state in ENDED));
  if (!works()) asked.delete(tabId); // the lock followed
  const take = async () => {
    if (asked.has(tabId)) return; // a second click while applAI answers posts nothing
    said = "";
    const taking = takeOver(tabId, applicationId);
    redraw();
    said = await taking;
    if (said) return redraw();
    wake();
    await reopen(); // its status says it is taken over
  };
  const sent = async () => {
    if (posting) return; // a second click while applAI answers posts nothing
    [posting, said] = [true, ""];
    redraw();
    try {
      const answer = await call(`/api/browser/copilot/${applicationId}/sent-by-hand`, undefined, "POST");
      if (answer.ok) return await reopen();
      said = refusalOf(answer);
    } catch {
      said = t("lock.sent_by_hand.stopped");
    }
    posting = false;
    redraw();
  };
  const working = () => [h("p", { class: "note lock" }, sentence(asked.has(tabId) ? UNLOCKING : "lock.working")),
    !asked.has(tabId) && button(t("lock.take_over"), take, "start")];
  const nodes = () => {
    const check = current().send_unconfirmed && unconfirmed(current(), !posting && sent);
    const above = works() ? working() : [!check && unlocked() && h("p", { class: "note lock" }, t("lock.unlocked"))];
    return [...above, check, said && h("p", { class: "note" }, said)];
  };
  const lock = (now) => {
    const before = [unlocked(), works()].join();
    entry = now;
    if (!works()) asked.delete(tabId);
    if ([unlocked(), works()].join() === before) return;
    said = ""; // it was of the lock before
    redraw();
  };
  return { nodes, lock };
}
