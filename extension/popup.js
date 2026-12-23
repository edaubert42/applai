// The extension's window (ADR 0014). On an offer page it asks applAI what a click would do, shows the
// offer, the language and the photo, and starts copilot; after the click it shows where the
// application stands and the files to be sent. It opens the side panel (panel.js, drawn with this
// module's helpers) as an application starts and on « Ouvrir le panneau »; on an agent's tab it says
// what the panel says of its send. It only reads and starts: it sends nothing (ADR 0003).
import { readHtml } from "./forms.js";
import { entryOf, lockSection, NONE } from "./panel/lock.js";

export const APPLAI = "http://127.0.0.1:8000"; // applai serve's address
const POLL_MS = 2000;
const LANGUAGES = { fr: "Français", en: "English" };
const IN = { fr: "en français", en: "en anglais" };
const PHOTOS = { auto: "Auto", with: "Avec", without: "Sans" };
const WORK_MODES = { remote: "Télétravail", hybrid: "Hybride", onsite: "Sur place" };
const STEPS = ["Lecture du formulaire", "Rédaction", "Remplissage", "Prêt : vérifie et envoie"];
const FAILURES = { read: "La lecture du formulaire a échoué", draft: "La rédaction a échoué", fill: "Le remplissage a échoué" };
const TAB_CLOSED = "fill_lock_failed"; // the fill's error once the form's tab is gone
const ORDER = ["created", "form_captured", "drafted", "answers_checked"]; // then filled and what follows
// The problems Review's code finds, as the app words them (frontend/src/locales/fr.json, message.*).
const CODES = {
  required_empty: "Champ obligatoire vide.",
  letter_missing: "Lettre de motivation manquante.",
  cv_missing: "CV manquant.",
  cv_title_not_tailored: "La ligne de titre du CV joint n'est pas adaptée à l'offre.",
  gender_marker: "Le texte porte la marque de genre de l'offre (H/F, (e)…).",
  cv_not_this_application: "Le CV sélectionné n'est pas celui de cette candidature.",
  unfilled: "Champ non rempli.",
  site_entry_error: "Une entrée ouverte par le site est en erreur.",
};
const worded = (message) => {
  const [code, page] = message.split(":");
  return code === "unread_field" && page ? `page ${page} : champ non lu, à remplir dans l'onglet` : CODES[message] ?? message;
};

const view = document.getElementById("view");
const header = document.querySelector("header .state");

export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (name.startsWith("on")) el.addEventListener(name.slice(2), value);
    else if (value === true) el.setAttribute(name, "");
    else if (value !== false && value != null) el.setAttribute(name, value);
  }
  el.append(...children.flat().filter((child) => child != null && child !== false));
  return el;
}

export const button = (label, onclick, kind = "ghost") => h("button", { class: kind, type: "button", onclick }, label); // the side panel's
export const head = (title, back, ...more) => h("div", { class: "head" }, button("‹ Tout", back, "back"), h("h2", {}, title), ...more); // the top of its screens but the overview

// Review's problems, blocking ones first, as copilot's status sorts them.
export const problemList = (problems) => h("ul", {}, problems.map((p) => h("li", { class: p.severity }, `${p.field} : ${worded(p.message)}`)));
// A send click applAI saw no confirmation of; sent: « Je l'ai envoyée », false while it is posted.
export const unconfirmed = (status, sent) => h("div", { class: "block warn unconfirmed" }, h("strong", {}, "Envoi non confirmé"), h("p", {}, "applAI n'a pas vu la confirmation de l'envoi."),
  status.send_read_error && h("p", {}, "Tes corrections n'ont pas été lues."), h("div", { class: "actions" }, sent && button("Je l'ai envoyée", sent)));

export async function call(path, body, method = body === undefined ? "GET" : "POST") {
  const headers = { "X-ApplAI-Extension": chrome.runtime.getManifest().version };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const answer = await fetch(APPLAI + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const data = await answer.json().catch(() => null); // a 204 has none
  return { ok: answer.ok, status: answer.status, data };
}

const show = (...nodes) => view.replaceChildren(...nodes.flat().filter(Boolean));
const lamp = (connected) => header.replaceChildren(h("i", { class: connected ? "dot" : "dot off" }), connected ? "Connecté" : "applAI ne tourne pas");
const say = (text) => show(h("p", { class: "note" }, text));
const answered = (status) => say(`applAI a répondu ${status} : réessaie dans un instant.`);
// Chrome takes it from a click only: called before any await. Its refusal stops nothing.
const openPanelOn = (tabId) => chrome.sidePanel.open({ tabId }).catch(() => {});
// The offer's company and title find it when it is known at another URL (LinkedIn, then the company's site).
export const statusPath = (url, { title, company } = {}) => `/api/browser/copilot?${new URLSearchParams({ url, ...(title && company ? { title, company } : {}) })}`;
const previewOf = (tab) => call("/api/browser/copilot/preview", { url: tab.url, html: tab.html, title: tab.title, company: tab.company });

async function main() {
  try {
    await open();
  } catch {
    lamp(false); // applAI is not running
  }
}

async function open() {
  const [found] = await chrome.tabs.query({ active: true, currentWindow: true });
  document.getElementById("panel").onclick = () => openPanelOn(found?.id);
  const entry = await entryOf(found?.id);
  if (!entry && !/^https?:\/\//.test(found?.url ?? "")) return say("Ouvre une offre dans cet onglet pour la remplir avec applAI.");
  const key = `copilot-tab:${found.id}`;
  // The page the filler took the tab to is no longer the offer: the click kept which one it was.
  const kept = (await chrome.storage.session.get(key))[key];
  const tab = { id: found.id, url: found.url, html: await pageOf(found.id) };
  if (kept && (!entry || entry.copilot)) {
    const status = await call(statusPath(kept.url, kept.card));
    lamp(true);
    if (status.ok && !["sent", "dropped"].includes(status.data.state)) return progress({ ...tab, url: kept.url, title: kept.title, company: kept.company }, kept.card, status.data);
    await chrome.storage.session.remove(key);
  }
  if (entry) return locked(tab);
  const preview = await previewOf(tab);
  lamp(true);
  if (!preview.ok) return answered(preview.status);
  await offer(tab, preview.data, key);
}

// A tab an agent fills or filled never offers the form: the panel's sentence on its send
// (panel/lock.js), or, when its application is copilot's, its steps.
async function locked(tab) {
  const now = await lockSection({ tabId: tab.id }).read();
  lamp(true);
  if (!now) return say(NONE);
  if (now.refused) return answered(now.refused);
  if (now.line) return show(offerCard(now.card), h("p", { class: "note lock" }, now.line.text));
  progress({ ...tab, url: now.url, title: now.card.title, company: now.card.company }, now.card, now.status);
}

// What the preview says the click would do: start, refuse, or find no offer in the page.
async function offer(tab, data, key) {
  const card = { title: data.title, company: data.company, tags: tags(data) };
  if (data.refusal?.status === 404) return noOffer(tab, key, data.refusal.detail);
  if (data.refusal) return refusal(card, data.refusal.detail);
  if (data.application_id !== null) {
    const status = await call(statusPath(tab.url, card));
    if (status.ok && status.data.language !== null) return progress(tab, card, status.data);
  }
  form(tab, card, data, key);
}

// No offer in the page (no JSON-LD): « Scanner l'offre » asks the Offer reader for its title and company,
// then the preview again with them. A failed read says why and can be tried again.
function noOffer(tab, key, detail, failure = "") {
  const scan = h("button", { class: "ghost", type: "button" }, "Scanner l'offre");
  scan.addEventListener("click", async () => {
    scan.disabled = true;
    try {
      const read = await call("/api/browser/copilot/read-offer", { url: tab.url, html: tab.html });
      if (read.status === 404) return show(h("div", { class: "block refusal" }, h("strong", {}, "Pas d'offre sur cette page"), h("p", {}, "Aucune candidature créée.")));
      if (!read.ok) return noOffer(tab, key, detail, `La lecture de l'offre a échoué : ${read.data?.detail ?? read.status}`);
      const scanned = { ...tab, title: read.data.title, company: read.data.company };
      const preview = await previewOf(scanned);
      if (!preview.ok) return answered(preview.status);
      await offer(scanned, preview.data, key);
    } catch {
      scan.disabled = false; // applAI unreachable: nothing read, the scan can be tried again
      lamp(false);
    }
  });
  show(h("div", { class: "block refusal" }, h("strong", {}, "Pas d'offre détectée"), h("p", {}, detail), h("div", { class: "actions" }, scan)), failure && h("p", { class: "note" }, failure));
}

async function pageOf(tabId) {
  try {
    const [read] = await chrome.scripting.executeScript({ target: { tabId }, func: readHtml });
    return read?.result ?? "";
  } catch {
    return ""; // a page Chrome does not script
  }
}

export const tags = ({ location, work_mode, contract }) => [location, WORK_MODES[work_mode], contract].filter(Boolean).join(" · ");

export function offerCard({ title, company, tags: line }) {
  const words = (company ?? "?").split(/\s+/);
  const hue = [...(company ?? "")].reduce((sum, letter) => (sum * 31 + letter.charCodeAt(0)) % 360, 7);
  const logo = h("div", { class: "logo", style: `background: hsl(${hue} 60% 90%); color: hsl(${hue} 50% 24%)` }, (words[0][0] + (words[1]?.[0] ?? words[0][1] ?? "")).toUpperCase());
  return h("div", { class: "offer" }, logo, h("div", {}, h("div", { class: "title" }, title ?? ""), h("div", { class: "company" }, company ?? ""), h("div", { class: "tags" }, line)));
}

export function segmented(name, options, value, change, unavailable = []) {
  return h("div", { class: "seg", role: "radiogroup" }, options.map(([id, label]) =>
    h("label", {}, h("input", { type: "radio", name, value: id, checked: id === value, disabled: unavailable.includes(id), onchange: () => change(id) }), h("span", {}, label))));
}

function form(tab, card, preview, key) {
  const available = preview.cv_languages;
  let language = available.includes(preview.offer_language) ? preview.offer_language : available[0];
  let photo = "auto";
  const missing = Object.keys(LANGUAGES).filter((id) => !available.includes(id));
  const start = h("button", { class: "start", type: "button" }, "Remplir avec applAI");
  start.addEventListener("click", async () => {
    openPanelOn(tab.id);
    start.disabled = true;
    // code_fill: the worker reads and fills the tab by code (code_fill.js), and its first read decides.
    const body = { url: tab.url, html: tab.html, title: tab.title, company: tab.company, tab_id: tab.id, language, photo, code_fill: true };
    const started = await call("/api/browser/copilot", body).catch(() => null);
    if (!started) {
      start.disabled = false; // applAI unreachable: nothing started, the click can be tried again
      return lamp(false);
    }
    if (!started.ok) return refusal(card, started.data?.detail);
    chrome.runtime.sendMessage({ type: "applai-code-fill", applicationId: started.data.application_id, tabId: tab.id }).catch(() => {});
    await chrome.storage.session.set({ [key]: { url: tab.url, card, title: tab.title, company: tab.company } });
    const status = await call(statusPath(tab.url, card));
    if (status.ok) progress(tab, card, status.data);
    else answered(status.status);
  });
  show(
    offerCard(card),
    h("div", { class: "label" }, "Langue"),
    segmented("language", Object.entries(LANGUAGES), language, (id) => (language = id), missing),
    missing.map((id) => h("p", { class: "hint" }, `Pas de CV ${IN[id]}`)),
    language === preview.offer_language && h("p", { class: "hint" }, "Détectée dans l'offre"),
    h("div", { class: "label" }, "Photo sur le CV"),
    segmented("photo", Object.entries(PHOTOS), photo, (id) => (photo = id)),
    start,
    h("p", { class: "note" }, "Tu vérifies et tu envoies toi-même."),
  );
}

// What applAI refuses, in one block that names the cause (and the earlier application); the detail is
// a French sentence, the quota's figures or the earlier application.
function refusal(card, detail) {
  const link = h("a", { href: APPLAI, target: "_blank", rel: "noopener" }, "Voir les candidatures");
  let title = "Remplissage impossible", body = [typeof detail === "string" ? detail : "applAI refuse cette offre."];
  if (detail?.duplicate) {
    title = "Déjà envoyée";
    body = [`Tu as déjà postulé à cette offre : « ${detail.duplicate.title} », ${detail.duplicate.company}. `, link];
  } else if (detail?.max !== undefined) {
    const next = detail.next_free && new Date(`${detail.next_free}T00:00:00`).toLocaleDateString("fr-FR", { day: "numeric", month: "long" });
    title = `Plus de place chez ${detail.company}`;
    body = [`${detail.used} candidature${detail.used > 1 ? "s" : ""} sur ${detail.max} en ${detail.days} jours.${next ? ` Prochaine place le ${next}.` : ""} `, link];
  }
  show(offerCard(card), h("div", { class: "block refusal" }, h("strong", {}, title), h("p", {}, ...body)), h("p", { class: "note" }, "Aucune candidature créée."));
}

// A fill plan with no action: from filled on, nothing was typed.
const typedNothing = ({ state, filled }) => !ORDER.includes(state) && filled === 0;

function stepStates(status) {
  const { state, failed, filling_again: again } = status;
  const rank = ORDER.includes(state) ? ORDER.indexOf(state) : 4; // filled and later
  const nothing = typedNothing(status);
  return [
    failed === "read" ? "error" : rank >= 1 ? "done" : "running",
    failed === "draft" ? "error" : rank >= 2 ? "done" : rank === 1 ? "running" : "waiting",
    failed === "fill" || nothing ? "error" : rank >= 4 && !again ? "done" : rank >= 2 ? "running" : "waiting",
    rank >= 4 && !nothing && !again && failed !== "fill" ? "done" : "waiting",
  ];
}

// After the click: the application's steps and files, asked again while the window is open.
function progress(tab, card, first) {
  let status = first, drawn = "", message = "";
  const path = statusPath(tab.url, card), id = () => status.application_id;
  const act = async (to, body, method) => {
    try {
      const answer = await call(to, body, method);
      message = answer.ok ? "" : `applAI a refusé (${answer.status}). Réessaie dans un instant.`;
      await refresh(true);
    } catch {
      lamp(false);
    }
  };
  const retry = () => {
    openPanelOn(tab.id);
    return act("/api/browser/copilot", { url: tab.url, html: tab.html, title: tab.title, company: tab.company, tab_id: tab.id, language: status.language, photo: status.photo });
  };
  const button = (label, onclick) => h("button", { class: "ghost", type: "button", onclick }, label);
  const draw = (force) => {
    const shape = JSON.stringify([status, message]);
    if (shape === drawn && !force) return;
    drawn = shape;
    const states = stepStates(status), sent = status.state === "sent";
    const closed = status.failed === "fill" && status.fill_error === TAB_CLOSED;
    const actions = status.failed && [button(closed ? "Remplir avec applAI" : "Réessayer", retry), status.failed === "fill" && status.state === "answers_checked" && !status.by_hand && button("Je finis à la main", () => act(`/api/browser/copilot/${id()}/by-hand`, undefined, "POST"))];
    // Review warns and never holds the send back (ADR 0016); its problems come blocking first.
    const { review, problems } = status, count = problems.length;
    const reviewed = review && !sent && !status.filling_again && h("div", { class: review === "failed" || count ? "block warn review" : "block review" },
      h("strong", {}, { running: "Relecture en cours", failed: "La relecture a échoué" }[review] ?? (count ? `Relecture : ${count} problème${count > 1 ? "s" : ""}` : "Relecture : rien à signaler")),
      review === "done" && count > 0 && problemList(problems),
      review === "failed" && h("div", { class: "actions" }, button("Relancer la relecture", () => act(`/api/browser/copilot/${id()}/review`, undefined, "POST"))));
    show(
      offerCard({ ...card, tags: `${LANGUAGES[status.language]} · Photo ${PHOTOS[status.photo].toLowerCase()}` }),
      h("ol", { class: "steps" }, STEPS.map((text, index) => h("li", { "data-state": sent ? "done" : states[index] }, h("span", { class: "icon" }), text))),
      !sent && !ORDER.slice(0, 2).includes(status.state) && h("div", { class: "actions" }, button("Ajuster les réponses", () => openPanelOn(tab.id))), // once drafted
      // A sign-in page (ADR 0020): the candidate signs in there, and the fill goes on at its next page.
      status.sign_in && !sent && h("div", { class: "block warn" }, h("strong", {}, "Connecte-toi dans cet onglet"), h("p", {}, "applAI reprend le remplissage après la connexion.")),
      status.failed && h("div", { class: "block" }, h("strong", {}, closed ? "L'onglet du formulaire est fermé" : FAILURES[status.failed]), status.failed === "fill" && status.by_hand && h("p", {}, "Tu finis à la main : applAI enregistrera ton envoi."), h("div", { class: "actions" }, actions)),
      reviewed,
      // The rows code filled that no option of the site holds (option_missing), with the labels tried.
      status.missing?.length > 0 && !sent && h("div", { class: "block warn missing" }, h("strong", {}, "Absent de ce site"),
        h("ul", {}, status.missing.map((m) => h("li", {}, `${m.label} : aucun de ${m.tried.map((t) => `« ${t} »`).join(", ")} sur ce site`)))),
      typedNothing(status) && !sent && h("div", { class: "block" }, h("strong", {}, "Rien n'a été rempli"), h("p", {}, "applAI n'a trouvé aucun champ à remplir dans ce formulaire : remplis-le à la main.")),
      status.send_unconfirmed && !sent && unconfirmed(status, () => act(`/api/browser/copilot/${id()}/sent-by-hand`, undefined, "POST")),
      sent && h("p", { class: "sent" }, "Envoyée"),
      message && h("p", { class: "note" }, message),
      status.files.length > 0 && h("h2", {}, status.files.some((f) => f.attached) ? "Fichiers transmis" : "CV d'applAI"),
      status.files.length > 0 && h("ul", { class: "files" }, status.files.map((f) => file(f))),
    );
  };
  const refresh = async (force) => {
    const answer = await call(path);
    if (answer.ok) status = answer.data;
    draw(force);
  };
  draw(true);
  setInterval(() => refresh(false).catch(() => lamp(false)), POLL_MS);
}

const kind = ({ slot, warning, attached }) =>
  slot !== "cv" ? "Lettre" : !attached ? "CV non joint : le site garde le sien" : warning ? "CV non adapté" : "CV";

const file = (f) =>
  h("li", { class: "file" }, h("span", { class: "pdf" }, "PDF"), h("div", { class: "meta" }, h("div", { class: "name", title: f.name }, f.name), h("div", { class: "kind" }, kind(f))), h("a", { class: "voir", href: APPLAI + f.url, target: "_blank", rel: "noopener" }, "Voir"));

if (location.pathname.endsWith("/popup.html")) main(); // not when the panel imports its helpers
