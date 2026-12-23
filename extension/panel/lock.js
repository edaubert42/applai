// The side panel on a tab an agent reads, fills or filled (ADR 0011): whose application it is, whether
// its send is locked and why, and « Débloquer l'envoi », which posts the takeover (ADR 0023), then
// waits for the tab's lock to let the send through. The tab's entry in chrome.storage.local
// (background/send_lock.js) names the application; applAI says the rest. On copilot's panel, what
// stands above the overview once the send is the candidate's. It clicks nothing in the page and
// sends nothing (ADR 0003).
import { lockedTabs, lockEntry } from "../background/send_lock.js";
import { APPLAI, button, call, h, offerCard, problemList, statusPath, tags, unconfirmed } from "../popup.js";

const WAKE = "applai-wake"; // background.js's: the worker asks applAI for the locks at once
const FILLED = ["filled", "reviewed", "form_checked"];
export const ENDED = { sent: "Candidature envoyée.", refused: "L'entreprise a refusé cette candidature.", dropped: "Candidature abandonnée." };
export const NONE = "Aucune candidature d'applAI dans cet onglet.";
const UNLOCKED = "Envoi débloqué : clique toi-même sur le bouton d'envoi du site.";
const UNLOCKING = "Déblocage…";
const STOPPED = { text: "Envoi bloqué : le remplissage s'est arrêté. Relance-le dans applAI.", link: true };
const OLD = { text: "Cet onglet est un ancien remplissage : ferme-le. La candidature est dans un autre onglet.", over: true };
const LOST = "Envoi bloqué : applAI ne suit plus cet onglet. « Reprendre la candidature » dans applAI remplit le formulaire de nouveau.";

export const entryOf = async (tabId) => lockEntry((await lockedTabs(chrome, {}))[String(tabId)]);
const refusalOf = ({ data, status }) => (typeof data?.detail === "string" ? data.detail : `applAI a refusé (${status}).`);

// The sentence for the tab, the first case that holds, null when the tab is copilot's. link: it names
// applAI; unlock: « Débloquer l'envoi »; over: nothing more is waited for. The entry is read first,
// then the lock, then the application: a lifted entry is never read with an older application.
function lineOf(tabId, entry, lock, review, status) {
  const { state, fill_again: again, fill_error: failed } = review;
  const here = lock.tab_id === tabId, elsewhere = lock.tab_id !== null && !here, filled = FILLED.includes(state);
  if (state in ENDED) return { text: ENDED[state], over: true };
  if (state === "validated" && !again) {
    if (elsewhere) return OLD;
    if (review.send_authorized && review.form_url) return { text: "applAI envoie cette candidature : ne clique pas." };
    if (review.send_error === "send_not_confirmed") return { text: "Elle est peut-être partie : vérifie la page et tes e-mails avant de cliquer." };
    if (!entry.lifted) return { text: UNLOCKING };
    return { text: review.send_error ? "applAI n'a pas pu l'envoyer : clique toi-même sur le bouton d'envoi du site." : UNLOCKED };
  }
  if (entry.lifted) { // validated once, and back to an earlier stage since: this tab stays unlocked
    if (again && !failed) return { text: "applAI remplit de nouveau ce formulaire dans un autre onglet : n'envoie pas depuis celui-ci." };
    if (elsewhere && !again) return OLD;
    return { text: "Cet onglet n'est plus à jour : n'envoie pas depuis celui-ci. Suis la candidature dans applAI.", link: true };
  }
  if (status.language !== null && !elsewhere) return here && filled && !again && !entry.copilot ? { text: UNLOCKING } : null;
  if (lock.working && here) return { text: "Envoi bloqué : applAI travaille dans cet onglet." };
  if (again) return failed ? STOPPED : { text: "Envoi bloqué : applAI remplit de nouveau ce formulaire dans un autre onglet." };
  if (status.failed === "read") return { text: "Envoi bloqué : la lecture du formulaire s'est arrêtée. Relance-la dans applAI.", link: true };
  if (state === "answers_checked" && failed) return STOPPED;
  if (!filled) return { text: "Envoi bloqué : applAI remplira ce formulaire dans un autre onglet." };
  if (lock.working) return { text: "Envoi bloqué : applAI relit ce formulaire dans un autre onglet." };
  if (elsewhere) return OLD;
  if (!here) return { text: LOST, link: true };
  if (review.review_error !== null) return { text: "La relecture a échoué : relis la page toi-même, puis débloque.", unlock: true };
  // A form filled before Review ran on it has none, and none will come (status.review: null).
  if (review.problems === null && !(state === "filled" && status.review === null)) return { text: "Envoi bloqué : relecture en cours." };
  return { text: "Envoi bloqué jusqu'à ta vérification : relis la page, puis débloque.", unlock: true, problems: status.problems };
}

// The takeovers asked, by tab, kept when the panel opens again: "posted" until applAI answers, then
// "taken" until its application is read again.
const asked = new Map();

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
    if (last && last.line.text !== now.line.text) said = ""; // the refusal was of the line before
    last = now;
    const waiting = asked.has(tabId), line = waiting ? { text: UNLOCKING } : now.line;
    const shape = JSON.stringify([line, now.card, said, waiting]);
    if (shape === drawn) return;
    drawn = shape;
    show(offerCard(now.card), h("p", { class: "note lock" }, line.text),
      line.problems?.length > 0 && h("div", { class: "block warn review" }, problemList(line.problems)),
      line.unlock && button("Débloquer l'envoi", unlock, "start"),
      said && h("p", { class: "note" }, said),
      line.link && h("div", { class: "actions" }, h("a", { class: "voir", href: APPLAI, target: "_blank", rel: "noopener" }, "Ouvrir applAI")));
    if (line.text === UNLOCKING && !waiting) chrome.runtime.sendMessage({ type: WAKE }).catch(() => {}); // the minute's alarm syncs too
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
    asked.set(tabId, "posted");
    said = "";
    draw(last);
    try {
      const answer = await call(`/api/browser/copilot/${last.id}/take-over`, { tab_id: tabId }, "POST");
      if (!answer.ok) said = refusalOf(answer);
    } catch {
      said = "applAI ne répond pas : rien n'est débloqué. Relance-le, puis réessaie.";
    }
    if (said) asked.delete(tabId);
    else asked.set(tabId, "taken");
    draw(last);
    await refresh();
  };
  return { read, draw, refresh, over: () => Boolean(last?.line.over) };
}

// What stands above copilot's overview (applicationId, current(): the status read last, redraw: the
// panel's draw, reopen): in a tab whose send is the candidate's and that code does not fill, that it
// is unlocked; after a send click applAI saw no confirmation of, « Je l'ai envoyée », and never
// « clique ». lock(entry) takes the tab's entry.
export function sendSection({ applicationId, current, redraw, reopen, entry: first }) {
  let entry = first, posting = false, said = "";
  const unlocked = () => Boolean(entry?.reads && current().by_code === false && !(current().state in ENDED));
  const sent = async () => {
    if (posting) return; // a second click while applAI answers posts nothing
    [posting, said] = [true, ""];
    redraw();
    try {
      const answer = await call(`/api/browser/copilot/${applicationId}/sent-by-hand`, undefined, "POST");
      if (answer.ok) return await reopen();
      said = refusalOf(answer);
    } catch {
      said = "applAI ne répond pas : relance-le, puis réessaie.";
    }
    posting = false;
    redraw();
  };
  const nodes = () => (current().send_unconfirmed ? [unconfirmed(current(), !posting && sent), said && h("p", { class: "note" }, said)]
    : [unlocked() && h("p", { class: "note lock" }, UNLOCKED)]);
  const lock = (now) => {
    const before = unlocked();
    entry = now;
    if (unlocked() !== before) redraw();
  };
  return { nodes, lock };
}
