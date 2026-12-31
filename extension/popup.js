// The extension's window (ADR 0014). On an offer page it asks applAI what a click would do, shows the
// offer, the language and the photo, and starts copilot; after the click it shows where the
// application stands and the files to be sent. It opens the side panel (panel.js, drawn with this
// module's helpers) as an application starts and on « Ouvrir le panneau »; on an agent's tab it says
// what the panel says of its send. It only reads and starts: it sends nothing (ADR 0003).
import { readHtml } from "./forms.js";
import { entryOf, lockSection, NONE, sentence } from "./panel/lock.js";
import { isOne, lookup, readLanguage, t } from "./texts.js";

export const APPLAI = "http://127.0.0.1:8000"; // applai serve's address
const POLL_MS = 2000;
const LANGUAGES = ["fr", "en"];
const PHOTOS = ["auto", "with", "without"];
const languageName = (id) => lookup(`language.${id}`) ?? id;
const photoName = (id) => lookup(`photo.${id}`) ?? id;
const STEPS = ["read", "draft", "fill", "ready"]; // status.failed names one of the first three
const TAB_CLOSED = "fill_lock_failed"; // the fill's error once the form's tab is gone
const ORDER = ["created", "form_captured", "drafted", "answers_checked"]; // then filled and what follows
// A day in a code (refused_dropped_on), its month in letters in English; any other value as it is.
const dayed = (value) => (/^\d{4}-\d{2}-\d{2}$/.test(value)
  ? new Date(`${value}T00:00:00`).toLocaleDateString(t("lang"), t("lang") === "en" ? { day: "numeric", month: "long", year: "numeric" } : {}) : value);
// A code applAI recorded or answered, worded (message.*), what follows its ":" being
// a sentence of its own (judge_answer:opening_reused) or its {detail}; else its own words.
export const worded = (message) => {
  const [code, ...rest] = message.split(":"), own = lookup(`message.${message.replace(":", ".")}`);
  return own ?? (rest.length ? lookup(`message.${code}`)?.replace("{detail}", () => dayed(rest.join(":"))) : undefined) ?? message;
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
export const head = (title, back, ...more) => h("div", { class: "head" }, button(t("head.back"), back, "back"), h("h2", {}, title), ...more); // the top of its screens but the overview

// Review's problems, blocking ones first, as copilot's status sorts them.
export const problemList = (problems) => h("ul", {}, problems.map((p) => h("li", { class: p.severity }, t("problem.line", { field: p.field, message: worded(p.message) }))));
// A send click applAI saw no confirmation of; sent: « Je l'ai envoyée », false while it is posted.
export const unconfirmed = (status, sent) => h("div", { class: "block warn unconfirmed" }, h("strong", {}, t("unconfirmed.title")), h("p", {}, t("unconfirmed.message")),
  status.send_read_error && h("p", {}, t("unconfirmed.not_read")), h("div", { class: "actions" }, sent && button(t("unconfirmed.sent"), sent)));

// Whether a person of the company already wrote to the candidate (applai.offers.company_contact), the mail's
// sentence under it; none before copilot takes the application and once it is sent. It holds no send back.
export const contactNote = ({ contact: shown }) => {
  if (!shown) return null;
  const { state, contact } = shown, company = shown.company.trim() || t("contact.this_company");
  return h("div", { class: ["none", "checking"].includes(state) ? "block contact" : "block warn contact" },
    h("strong", {}, t(state === "found" ? "contact.found" : state === "possible" ? "contact.possible" : state === "none" ? "contact.none" : state === "checking" ? "contact.checking" : "contact.not_checked",
      { company, person: contact?.person, date: dayed(contact?.on ?? "") })),
    contact?.quote && h("p", {}, t("window.quoted", { text: contact.quote })));
};

export async function call(path, body, method = body === undefined ? "GET" : "POST") {
  const headers = { "X-ApplAI-Extension": chrome.runtime.getManifest().version };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const answer = await fetch(APPLAI + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const data = await answer.json().catch(() => null); // a 204 has none
  return { ok: answer.ok, status: answer.status, data };
}

const show = (...nodes) => view.replaceChildren(...nodes.flat().filter(Boolean));
const lamp = (connected) => header.replaceChildren(h("i", { class: connected ? "dot" : "dot off" }), t(connected ? "window.connected" : "window.not_running"));
const say = (text) => show(h("p", { class: "note" }, text));
const answered = (status) => say(t("panel.answered", { status }));
// Chrome takes it from a click only: called before any await. Its refusal stops nothing.
const openPanelOn = (tabId) => chrome.sidePanel.open({ tabId }).catch(() => {});
// The offer's company and title find it when it is known at another URL (LinkedIn, then the company's site).
export const statusPath = (url, { title, company } = {}) => `/api/browser/copilot?${new URLSearchParams({ url, ...(title && company ? { title, company } : {}) })}`;
const previewOf = (tab) => call("/api/browser/copilot/preview", { url: tab.url, html: tab.html, title: tab.title, company: tab.company });

async function main() {
  await readLanguage();
  document.documentElement.lang = t("lang");
  document.getElementById("panel").textContent = t("window.open_panel");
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
  if (!entry && !/^https?:\/\//.test(found?.url ?? "")) return say(t("window.open_offer"));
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
  if (!now) return say(sentence(NONE));
  if (now.refused) return answered(now.refused);
  if (now.line) return show(offerCard(now.card), h("p", { class: "note lock" }, sentence(now.line.key)));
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
  const scan = h("button", { class: "ghost", type: "button" }, t("window.scan"));
  scan.addEventListener("click", async () => {
    scan.disabled = true;
    try {
      const read = await call("/api/browser/copilot/read-offer", { url: tab.url, html: tab.html });
      if (read.status === 404) return show(h("div", { class: "block refusal" }, h("strong", {}, t("window.no_offer_here")), h("p", {}, t("refused.nothing_created"))));
      if (!read.ok) return noOffer(tab, key, detail, t("window.scan_failed", { why: typeof read.data?.detail === "string" ? worded(read.data.detail) : read.status }));
      const scanned = { ...tab, title: read.data.title, company: read.data.company };
      const preview = await previewOf(scanned);
      if (!preview.ok) return answered(preview.status);
      await offer(scanned, preview.data, key);
    } catch {
      scan.disabled = false; // applAI unreachable: nothing read, the scan can be tried again
      lamp(false);
    }
  });
  show(h("div", { class: "block refusal" }, h("strong", {}, t("window.no_offer")), h("p", {}, worded(detail)), h("div", { class: "actions" }, scan)), failure && h("p", { class: "note" }, failure));
}

async function pageOf(tabId) {
  try {
    const [read] = await chrome.scripting.executeScript({ target: { tabId }, func: readHtml });
    return read?.result ?? "";
  } catch {
    return ""; // a page Chrome does not script
  }
}

export const tags = ({ location, work_mode, contract }) => [location, lookup(`work_mode.${work_mode}`), contract].filter(Boolean).join(" · ");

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
  const missing = LANGUAGES.filter((id) => !available.includes(id));
  const start = h("button", { class: "start", type: "button" }, t("window.fill"));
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
  const earlier = preview.earlier_application;
  show(
    offerCard(card),
    earlier && h("p", { class: "earlier" }, t(earlier.count > 1 ? "window.earlier" : "window.earlier.one", { n: earlier.count, company: earlier.company, title: earlier.title })),
    h("div", { class: "label" }, t("window.language")),
    segmented("language", LANGUAGES.map((id) => [id, languageName(id)]), language, (id) => (language = id), missing),
    missing.map((id) => h("p", { class: "hint" }, lookup(`window.no_cv.${id}`))),
    language === preview.offer_language && h("p", { class: "hint" }, t("window.detected")),
    h("div", { class: "label" }, t("window.photo")),
    segmented("photo", PHOTOS.map((id) => [id, photoName(id)]), photo, (id) => (photo = id)),
    start,
    h("p", { class: "note" }, t("window.you_send")),
  );
}

// What applAI refuses, in one block that names the cause (and the earlier application); the detail is
// applAI's code or sentence, the quota's figures or the earlier application.
function refusal(card, detail) {
  const link = h("a", { href: APPLAI, target: "_blank", rel: "noopener" }, t("window.see_applications"));
  let title = t("window.cannot_fill"), body = [typeof detail === "string" ? worded(detail) : t("window.refused")];
  if (detail?.duplicate) {
    title = t("window.already_sent");
    body = [t("window.duplicate", detail.duplicate), " ", link];
  } else if (detail?.max !== undefined) {
    const next = detail.next_free && new Date(`${detail.next_free}T00:00:00`).toLocaleDateString(t("lang"), { day: "numeric", month: "long" });
    const places = t(isOne(detail.used) ? "window.quota.one" : "window.quota", { n: detail.used, max: detail.max, days: detail.days });
    title = t("window.company_full", { company: detail.company });
    body = [[places, next && t("window.next_free", { date: next })].filter(Boolean).join(" "), " ", link];
  }
  show(offerCard(card), h("div", { class: "block refusal" }, h("strong", {}, title), h("p", {}, ...body)), h("p", { class: "note" }, t("refused.nothing_created")));
}

// A fill plan with no action: from filled on, nothing was typed.
const typedNothing = ({ state, filled }) => !ORDER.includes(state) && filled === 0;
// Taken over before the form was filled: no agent goes on (ADR 0026).
const handsOff = ({ state, taken_over: taken }) => taken === true && ORDER.includes(state);

function stepStates(status) {
  const { state, failed, filling_again: again } = status;
  const rank = ORDER.includes(state) ? ORDER.indexOf(state) : 4; // filled and later
  const nothing = typedNothing(status), running = handsOff(status) ? "waiting" : "running";
  return [
    failed === "read" ? "error" : rank >= 1 ? "done" : running,
    failed === "draft" ? "error" : rank >= 2 ? "done" : rank === 1 ? running : "waiting",
    failed === "fill" || nothing ? "error" : rank >= 4 && !again ? "done" : rank >= 2 ? running : "waiting",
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
      // by-hand's and Review's routes answer no code: their refusal stays the status line.
      const why = to === "/api/browser/copilot" || to.endsWith("/sent-by-hand") ? answer.data?.detail : undefined;
      message = answer.ok ? "" : typeof why === "string" ? worded(why) : t("window.act_refused", { status: answer.status });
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
    const actions = status.failed && [button(t(closed ? "window.fill" : "window.retry"), retry), status.failed === "fill" && status.state === "answers_checked" && !status.by_hand && button(t("window.by_hand"), () => act(`/api/browser/copilot/${id()}/by-hand`, undefined, "POST"))];
    // Review warns and never holds the send back (ADR 0016); its problems come blocking first.
    const { review, problems } = status, count = problems.length;
    const reviewed = review && !sent && !status.filling_again && h("div", { class: review === "failed" || count ? "block warn review" : "block review" },
      h("strong", {}, lookup(`window.review.${review}`) ?? (count ? t(isOne(count) ? "window.review.problems.one" : "window.review.problems", { n: count }) : t("window.review.none"))),
      review === "done" && count > 0 && problemList(problems),
      ["failed", "stopped"].includes(review) && h("div", { class: "actions" }, button(t("window.review.retry"), () => act(`/api/browser/copilot/${id()}/review`, undefined, "POST"))));
    show(
      offerCard({ ...card, tags: t("window.chosen", { language: languageName(status.language), photo: photoName(status.photo).toLowerCase() }) }),
      contactNote(status),
      h("ol", { class: "steps" }, STEPS.map((step, index) => h("li", { "data-state": sent ? "done" : states[index] }, h("span", { class: "icon" }), lookup(`window.step.${step}`)))),
      !sent && !ORDER.slice(0, 2).includes(status.state) && h("div", { class: "actions" }, button(t("window.adjust_answers"), () => openPanelOn(tab.id))), // once drafted
      // A sign-in page (ADR 0020): the candidate signs in there, and the fill goes on at its next page.
      status.sign_in && !sent && h("div", { class: "block warn" }, h("strong", {}, t("window.sign_in")), h("p", {}, t("window.sign_in.message"))),
      handsOff(status) && !status.failed && h("div", { class: "block" }, h("strong", {}, t("window.taken_over")), h("p", {}, t("window.taken_over.message"))),
      status.failed && h("div", { class: "block" }, h("strong", {}, closed ? t("window.tab_closed") : lookup(`window.failed.${status.failed}`)), status.failed === "fill" && status.by_hand && h("p", {}, t("window.by_hand.message")), h("div", { class: "actions" }, actions)),
      reviewed,
      // The rows code filled that no option of the site holds (option_missing), with the labels tried.
      status.missing?.length > 0 && !sent && h("div", { class: "block warn missing" }, h("strong", {}, t("window.missing")),
        h("ul", {}, status.missing.map((m) => h("li", {}, t("window.missing.line", { label: m.label, tried: m.tried.map((text) => t("window.quoted", { text })).join(", ") }))))),
      typedNothing(status) && !sent && h("div", { class: "block" }, h("strong", {}, t("window.nothing_filled")), h("p", {}, t("window.nothing_filled.message"))),
      status.send_unconfirmed && !sent && unconfirmed(status, () => act(`/api/browser/copilot/${id()}/sent-by-hand`, undefined, "POST")),
      sent && h("p", { class: "sent" }, t("window.sent")),
      message && h("p", { class: "note" }, message),
      status.files.length > 0 && h("h2", {}, t(status.files.some((f) => f.attached) ? "window.files_attached" : "window.own_cv")),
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
  slot !== "cv" ? t("files.letter") : !attached ? t("window.cv_kept") : warning ? t("files.cv_untailored") : "CV";

const file = (f) =>
  h("li", { class: "file" }, h("span", { class: "pdf" }, "PDF"), h("div", { class: "meta" }, h("div", { class: "name", title: f.name }, f.name), h("div", { class: "kind" }, kind(f))), h("a", { class: "voir", href: APPLAI + f.url, target: "_blank", rel: "noopener" }, t("window.view")));

if (location.pathname.endsWith("/popup.html")) main(); // not when the panel imports its helpers
