// The side panel on the page of a fictional Northwind offer accepted with « Postuler », before copilot takes
// its application (extension/panel/offer.js): the offer, where its form stands, then copilot's panel.
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { onKept, onLocks, onMoved, openPanel } from "../../extension/panel.js";
import { later, setup, STATUS } from "./tests/extension-panel-fakes";

beforeEach(() => void vi.useFakeTimers({ toFake: ["setTimeout"] }));
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const PAGE = "https://www.linkedin.com/jobs/view/4100000012", NONE = "Aucune candidature d'applAI dans cet onglet.";
const LOOKED_FOR = "applAI cherche le formulaire.";
const OFFER = {
  title: "Chargée de logistique", company: "Northwind", score: 82, form: "looked_for", mission: ["Piloter l'entrepôt de Lyon"],
  pros: [{ text: "Poste en CDI", topic: "job" }], cons: [{ text: "Salaire non précisé", verdict: "?" }],
};
const UNTAKEN = { ...STATUS, state: "created", language: null, photo: null, files: [], filled: null, by_code: false, offer: OFFER as object | null };
const TAKEN = { ...STATUS, state: "created", files: [], filled: null, by_code: true, offer: null };

// The window's tab 7 on the offer's page; applAI knows the offer at PAGE only, as it is `now`.
function offerTab(status: unknown = UNTAKEN, tab: object = { url: PAGE }) {
  const now = { status, tab };
  const fake = setup({
    lock: null, status: () => now.status,
    route: (path) => (path.startsWith("/api/browser/copilot?") && !path.includes("jobs%2Fview%2F4100000012") ? { status: 404, body: {} } : undefined),
  });
  fake.chrome.tabs.query = async () => [{ id: 7, url: "", ...now.tab }];
  for (const listener of [onKept(fake.view), onLocks(fake.view)]) fake.chrome.storage.onChanged.addListener(listener);
  return { ...fake, now, line: () => fake.view.querySelector(".lock")?.textContent, moved: (url: string) => ((now.tab = { url }), onMoved(fake.view)(7, { url })) };
}
const opened = async (...args: Parameters<typeof offerTab>) => {
  const tab = offerTab(...args);
  await openPanel(tab.view);
  return tab;
};

test("the offer as Triage's card has it, and « applAI cherche le formulaire »; nothing is posted, nor run in the page", async () => {
  const tab = await opened();
  expect([...tab.view.querySelectorAll(".title, .company, .tags, .lock, .score, h2, li")].map((node) => node.textContent)).toEqual([
    "Chargée de logistique", "Northwind", "Lyon · Hybride · CDI", LOOKED_FOR, "Score 82/100",
    "La mission", "Piloter l'entrepôt de Lyon", "Pour", "Poste en CDI", "Contre", "Salaire non précisé"]);
  await later(4000);
  expect(tab.fetch.mock.calls.filter(([, init]) => init?.method !== "GET")).toEqual([]);
  expect([tab.chrome.scripting.executeScript.mock.calls, tab.clicked]).toEqual([[], []]);
});

test("an offer with no Triage card shows its title and company only", async () => {
  const tab = await opened({ ...UNTAKEN, offer: { ...OFFER, score: null, mission: [], pros: [], cons: [] } });
  expect(tab.view.textContent).toBe(`NOChargée de logistiqueNorthwind${LOOKED_FOR}`); // NO: its logo
});

test.each([
  ["opening", "applAI a trouvé le formulaire et l'ouvre.", false],
  ["not_found", "applAI n'a pas trouvé le formulaire : colle son adresse dans applAI.", true],
  ["closed", "Le site a fermé cette offre : aucun formulaire ne s'ouvre.", false],
  ["prepared", "applAI prépare cette candidature : suis-la dans applAI.", true],
  ["failed", "applAI n'a pas pu préparer cette candidature : ouvre applAI pour voir pourquoi.", true],
])("the form %s: the panel says so by itself, no longer that it is looked for; applAI down, it stays as it was", async (form, said, link) => {
  const tab = await opened();
  tab.now.status = "unreachable";
  await later(2000);
  expect(tab.line()).toBe(LOOKED_FOR);
  tab.now.status = { ...UNTAKEN, offer: { ...OFFER, form } };
  await later(2000);
  expect([tab.line(), tab.view.textContent?.includes(LOOKED_FOR)]).toEqual([said, false]);
  expect(tab.view.querySelectorAll("a")).toHaveLength(link ? 1 : 0);
});

test("English chosen in applAI: every state of the form and the card's titles are in English, an open panel once it opens again", async () => {
  const tab = await opened();
  await tab.chrome.storage.local.set({ language: "en" });
  await later(2000);
  expect(tab.line()).toBe(LOOKED_FOR);
  await openPanel(tab.view);
  expect([...tab.view.querySelectorAll(".lock, .score, h2")].map((node) => node.textContent)).toEqual([
    "applAI is looking for the form.", "Score 82/100", "The mission", "Pros", "Cons"]);
  for (const [form, said, link] of [
    ["opening", "applAI found the form and is opening it."],
    ["not_found", "applAI did not find the form: paste its address in applAI.", "Open applAI"],
    ["closed", "The site closed this offer: no form opens."],
    ["prepared", "applAI is preparing this application: follow it in applAI.", "Open applAI"],
    ["failed", "applAI could not prepare this application: open applAI to see why.", "Open applAI"],
  ]) {
    tab.now.status = { ...UNTAKEN, offer: { ...OFFER, form } };
    await later(2000);
    expect([tab.line(), tab.view.querySelector("a")?.textContent]).toEqual([said, link]);
  }
});

test("opened before the accept is recorded,on the offer's page: it shows the offer by itself once it is", async () => {
  const tab = await opened(null);
  expect(tab.view.textContent).toBe(NONE);
  tab.now.status = UNTAKEN;
  await tab.chrome.storage.session.set({ "front:42": { at: 1, tabId: 9 } }); // the worker's, at the accept
  await later(0);
  expect(tab.line()).toBe(LOOKED_FOR);
});

test("the tab « Postuler » just opened, its page not shown yet, shows the offer; gone to another page, no longer; back, again", async () => {
  const tab = await opened(UNTAKEN, { pendingUrl: PAGE });
  expect(tab.line()).toBe(LOOKED_FOR);
  await tab.moved("https://www.linkedin.com/jobs/view/4100000077"); // another offer of the site
  expect(tab.view.textContent).toBe(NONE);
  await tab.moved(`${PAGE}/?trk=alerte`);
  expect(tab.line()).toBe(LOOKED_FOR);
  await onMoved(tab.view)(8, { url: "https://jobs.example.org/" }); // another tab's
  expect(tab.line()).toBe(LOOKED_FOR);
});

test("copilot takes the tab, which goes to the form: its panel comes by itself, and never says there is no application", async () => {
  const tab = await opened(), said: (string | null)[] = [];
  const seen = new MutationObserver(() => said.push(tab.view.textContent));
  seen.observe(tab.view, { childList: true });
  tab.now.status = TAKEN;
  await tab.chrome.storage.session.set({ "copilot-tab:7": { url: PAGE, card: { title: OFFER.title, company: OFFER.company } } }); // the worker's (code_fill.js)
  await tab.moved("https://jobs.example.org/northwind/apply");
  await later(2000);
  seen.disconnect();
  expect(tab.view.querySelectorAll(".answers")).toHaveLength(2);
  expect([tab.line(), said.some((text) => text?.includes(NONE))]).toEqual([undefined, false]);
});

test("taken with « Remplir avec applAI », ended, or taken by hand: the panel leaves the offer by itself", async () => {
  for (const [status, said] of [
    [TAKEN, "Pourquoi Northwind ?"], [null, NONE], [{ ...UNTAKEN, offer: null }, NONE],
    [{ ...UNTAKEN, state: "dropped", offer: null }, "Candidature abandonnée."], [{ ...UNTAKEN, state: "sent", offer: null }, "Candidature envoyée."],
  ] as const) {
    const tab = await opened();
    tab.now.status = status;
    await later(2000);
    expect(tab.view.textContent).toContain(said);
    expect(tab.view.textContent).not.toContain(LOOKED_FOR);
  }
});
