// The notifications of the good offers the LinkedIn search just found (applai.offers.notifications). Each
// minute applAI lists those not notified yet: each gives one, more than MANY give a single one, and
// they are then marked shown; not marked, the same ones show again under the same id. « Postuler » accepts
// the offer, as « Intéressé » does, and its tab opens in front (fronts.js) with the side panel, or a
// notification says why not. « Voir l'offre » and a click on the notification open applAI. The worker may
// start at the click: the notification's id holds its offers and the window in front as it was shown,
// where the panel opens. Nothing here sends or authorizes a send (ADR 0003).
import { READ } from "../background.js";
import { openAskedTabs } from "../code_fill.js";
import { APPLAI, applaiFetch, send } from "./connection.js";
import { askFront, notify, openIn, showTab, TAB } from "./fronts.js";
import { lastLocks } from "./send_lock.js";

const LISTED = "/api/browser/notifications";
const MANY = 3;
const IDS = 40; // offers named in an id, which Chrome cuts at 500 characters
const ID = /^offers:([\d,]+):(\d*)$/; // the offers, then the window
const POSTULER = [{ title: "Postuler" }, { title: "Voir l'offre" }];
const REFUSED = {
  offer_unknown: ["Offre introuvable", "applAI ne connaît pas cette offre."],
  offer_declined: ["Offre déjà déclinée", "Tu as décliné cette offre dans applAI."],
  offer_closed: ["Offre fermée", "Le site a fermé cette offre."],
  company_full: ["Plus de place chez cette entreprise", "Ta limite de candidatures y est atteinte."],
  demo: ["applAI est en démo", "La démo n'accepte aucune offre."],
};

function worded([offer, ...others]) {
  if (others.length) return { title: `${others.length + 1} bonnes offres trouvées`, message: "Clique pour les voir dans applAI." };
  const { title, company, score, earlier_application: earlier, started_application: started } = offer;
  const known = earlier ? `\nDéjà postulé chez ${earlier.company} : ${earlier.title}`
    : started ? `\nDéjà commencée dans applAI : ${started}` : "";
  return { title, message: `${company} · ${score}/100${known}`, buttons: POSTULER };
}

async function notifyOffers(fetch, browser) {
  let offers;
  try {
    const answer = await applaiFetch(fetch, browser, LISTED);
    if (!answer.ok) return;
    offers = await answer.json();
  } catch {
    return; // applAI is not running
  }
  if (!offers.length) return;
  const shown = Object.keys(await browser.notifications.getAll());
  const inFront = await browser.windows.getLastFocused({ windowTypes: ["normal"] }).catch(() => null);
  const groups = new Map((offers.length > MANY ? [offers] : offers.map((offer) => [offer])).map((group) => {
    const start = `offers:${group.slice(0, IDS).map(({ id }) => id).join()}:`;
    return [shown.find((id) => id.startsWith(start)) ?? `${start}${inFront?.id ?? ""}`, group];
  }));
  // One not marked shown, whose offers are now told in another notification.
  const listed = new Set(offers.map(({ id }) => String(id)));
  for (const id of shown) {
    if (!groups.has(id) && id.match(ID)?.[1].split(",").some((offer) => listed.has(offer))) await browser.notifications.clear(id);
  }
  const marked = [];
  for (const [id, group] of groups) if (await notify(id, worded(group), browser)) marked.push(...group.map((offer) => offer.id));
  if (marked.length) await send(fetch, browser, `${LISTED}/shown`, { offer_ids: marked });
}

async function openPage(path, windowId, browser) {
  const tab = await openIn(windowId, { url: APPLAI + path }, browser);
  await browser.windows.update(tab.windowId, { focused: true });
}

function clicked(id, button, fetch = globalThis.fetch, browser = globalThis.chrome) {
  const [, offers, inFront] = id.match(ID) ?? [];
  if (!offers && !id.startsWith(TAB)) return;
  const windowId = inFront ? Number(inFront) : undefined, one = offers && !offers.includes(",");
  let done;
  if (one && button === 0) {
    // Before any await: Chrome takes the panel from a click only, if it takes a notification's.
    const panels = browser.runtime.getContexts({ contextTypes: ["SIDE_PANEL"] }).catch(() => []);
    if (windowId !== undefined) browser.sidePanel.open({ windowId }).catch(() => {});
    done = apply(offers, id, windowId, panels, fetch, browser);
  } else done = openPage(one ? `/?offer=${offers}` : "/", windowId, browser);
  browser.notifications.clear(id).catch(() => {});
  done.catch(() => {}); // Chrome has no window: nothing opens
}

// « Postuler »; refused, the panel this click opened is closed (Chrome 141), and a notification of the same
// offer says why, « Postuler » offered again only where it may work.
async function apply(offer, id, windowId, panels, fetch, browser) {
  const answer = await send(fetch, browser, `${LISTED}/${offer}/accept`, {});
  const body = await answer?.json().catch(() => null), applicationId = body?.application_id;
  if (answer?.ok && Number.isInteger(applicationId)) {
    if (await showTab(applicationId, browser, lastLocks)) return;
    await askFront(applicationId, windowId, browser).catch(() => {}); // not kept: the tab opens behind
    await openAskedTabs(fetch, browser);
    return;
  }
  const [title, why] = REFUSED[body?.detail] ?? [];
  await notify(id, title ? { title, message: `${why} Aucune candidature créée.` }
    : answer ? { title: `applAI a répondu ${answer.status}`, message: "« Postuler » n'a pas abouti : ouvre applAI, ou réessaie.", buttons: POSTULER }
      : { title: "applAI ne répond pas", message: "Relance-le, puis clique de nouveau sur « Postuler ».", buttons: POSTULER }, browser);
  const wasOpen = (await panels).some((panel) => [windowId, -1].includes(panel.windowId)); // -1: Chrome does not say
  if (windowId !== undefined && !wasOpen) await browser.sidePanel.close?.({ windowId });
}

if (globalThis.chrome?.notifications) {
  let notifying = null; // one round at a time: an offer is told once
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name !== READ) return;
    notifying ??= notifyOffers(globalThis.fetch, chrome).catch(() => {}).finally(() => { notifying = null; });
  });
  chrome.notifications.onClicked.addListener((id) => clicked(id));
  chrome.notifications.onButtonClicked.addListener((id, button) => clicked(id, button));
}
