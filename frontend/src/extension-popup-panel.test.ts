// Which clicks of the extension's window (extension/popup.js) open the side panel, and that it opens
// first, while Chrome still takes the click, on a fictional Northwind tab.
import { afterEach, expect, test, vi } from "vitest";

import { onKept, openPanel } from "../../extension/panel.js";
import { LOCK, openWindow, type Reply, settle, setup, STATUS } from "./tests/extension-panel-fakes";

afterEach(() => vi.unstubAllGlobals());

const PREVIEW = {
  title: "Chargée de logistique", company: "Northwind", location: "Lyon", work_mode: "hybrid", contract: "CDI",
  cv_languages: ["fr"], offer_language: "fr", application_id: null, refusal: null,
};
const KEPT = { url: "https://jobs.example.org/northwind", card: { title: "Chargée de logistique", company: "Northwind" } };
const START = "Remplir avec applAI", OPEN = "Ouvrir le panneau";

const SHOWN = { ...STATUS, problems: [] }; // as the window reads it
function offerTab({ started = { status: 200, body: { application_id: 42 } } as Reply, status = SHOWN as unknown } = {}) {
  return setup({
    lock: null, status,
    route: (path) => {
      if (path === "/api/browser/copilot/preview") return { status: 200, body: PREVIEW };
      if (path === "/api/browser/copilot") return started;
      return undefined;
    },
  });
}
const button = (label: string) => [...document.querySelectorAll("button")].find((b) => b.textContent === label);
const drawn = async () => { for (let n = 0; n < 12; n++) await settle(); };
const posts = (tab: ReturnType<typeof setup>) => tab.fetch.mock.calls.flatMap(([url, init], n) =>
  (init?.method === "POST" && !url.endsWith("/preview") ? [{ url, order: tab.fetch.mock.invocationCallOrder[n] }] : []));

// The click, then at once (no await in between) the panel asked on tab 7, once and before any post.
function opensFirst(tab: ReturnType<typeof setup>, label: string) {
  button(label)?.click();
  expect(tab.chrome.sidePanel.open.mock.calls).toEqual([[{ tabId: 7 }]]);
  const [first] = posts(tab);
  if (first) expect(tab.chrome.sidePanel.open.mock.invocationCallOrder[0]).toBeLessThan(first.order as number);
}

test.each([["open", false], ["refusing", true]])("« Remplir avec applAI » opens the panel before its post; Chrome %s, the application starts and nothing says failed", async (_, refuses) => {
  const tab = offerTab();
  if (refuses) tab.chrome.sidePanel.open.mockRejectedValue(new Error("No user gesture"));
  await openWindow();
  opensFirst(tab, START);
  await drawn();

  expect(posts(tab).map((p) => p.url)).toEqual(["http://127.0.0.1:8000/api/browser/copilot"]);
  expect(document.querySelector("ol.steps")).toBeTruthy();
  expect(document.querySelector("#view .note, .refusal")).toBeNull();
  expect(tab.chrome.sidePanel.open).toHaveBeenCalledTimes(1);
});

test("a start applAI refuses shows its refusal in the window, the panel open", async () => {
  const tab = offerTab({ started: { status: 409, body: { detail: "Candidature abandonnée le 3 mars." } } });
  await openWindow();
  opensFirst(tab, START);
  await drawn();
  expect(document.querySelector(".refusal")?.textContent).toContain("Candidature abandonnée le 3 mars.");
});

test.each([
  ["Réessayer", "timeout"],
  [START, "fill_lock_failed"], // the retry of a closed tab
])("the retry « %s » opens the panel before its post", async (label, fillError) => {
  const tab = offerTab({ status: { ...SHOWN, state: "answers_checked", failed: "fill", fill_error: fillError } });
  tab.session["copilot-tab:7"] = KEPT;
  await openWindow();
  opensFirst(tab, label);
  await drawn();
  expect(posts(tab)).toHaveLength(1);
});

test("« Je finis à la main », « Relancer la relecture » and « Je l'ai envoyée » open nothing", async () => {
  for (const [label, more] of [
    ["Je finis à la main", { state: "answers_checked", failed: "fill", fill_error: "timeout" }],
    ["Relancer la relecture", { review: "failed", problems: [] }],
    ["Je l'ai envoyée", { send_unconfirmed: true }],
  ] as const) {
    const tab = offerTab({ status: { ...SHOWN, ...more } });
    tab.session["copilot-tab:7"] = KEPT;
    await openWindow();
    button(label)?.click();
    await drawn();

    expect(posts(tab)).toHaveLength(1);
    expect(tab.chrome.sidePanel.open).not.toHaveBeenCalled();
  }
});

const noWebPage = () => {
  const tab = offerTab();
  tab.chrome.tabs.query = async () => [{ id: 7, url: "chrome://newtab/" }];
  return tab;
};

test.each([
  ["an offer", () => offerTab()],
  ["a page with no offer", () => setup({ lock: null, route: () => ({ status: 200, body: { ...PREVIEW, refusal: { status: 404, detail: "Rien." } } }) })],
  ["a tab with no web page", noWebPage],
  ["applAI stopped", () => setup({ lock: null, route: () => "unreachable" })],
])("« Ouvrir le panneau » is there on %s and opens it on the tab", async (_, make) => {
  const tab = make();
  await openWindow();

  button(OPEN)?.click();

  expect(tab.chrome.sidePanel.open.mock.calls).toEqual([[{ tabId: 7 }]]);
});

test("a copilot tab the window kept no offer for (filled from applAI's « Intéressé ») shows its steps, never the offer's form", async () => {
  const tab = setup({
    lock: LOCK,
    status: { ...SHOWN, state: "answers_checked" },
    route: (path) => {
      if (path === "/api/applications/42/review") return { status: 200, body: { title: "Chargée de logistique", company: "Northwind", url: KEPT.url, state: "answers_checked", fill_again: false, fill_error: null } };
      if (path === "/api/browser/locks/42") return { status: 200, body: { status: "set", tab_id: 7 } };
      return undefined;
    },
  });
  await openWindow();

  expect(document.querySelector("ol.steps")).toBeTruthy();
  expect(button(START)).toBeUndefined();
  expect(posts(tab)).toEqual([]);
});

test.each([["after", false], ["while", true]])("an application recorded %s the panel reads none for its tab: the panel opens on it", async (_, during) => {
  let status: unknown = null, answer = () => {};
  const held = new Promise<void>((resolve) => { answer = resolve; }), tab = setup({ lock: null, status: () => status }), fetch = tab.fetch.getMockImplementation()!;
  if (during) tab.fetch.mockImplementationOnce(async (...args) => { const read = await fetch(...args); await held; return read; });
  tab.chrome.storage.onChanged.addListener(onKept(tab.view));
  const opening = openPanel(tab.view);
  await drawn();
  status = SHOWN;
  for (const id of [8, 7]) await tab.chrome.storage.session.set({ [`copilot-tab:${id}`]: KEPT }); // 8: another tab's; 7: as the window keeps it
  await drawn().then(answer);
  await opening.then(drawn);
  expect(tab.view.textContent).toContain("Pourquoi Northwind ?");
  expect([tab.view.textContent?.includes("Aucune candidature"), posts(tab)]).toEqual([false, []]);
});

test("the read of the tab left, answered after the panel shows this one, does not stop it from opening on this tab's application", async () => {
  let status: unknown = null, answer = () => {};
  const held = new Promise<void>((resolve) => { answer = resolve; }), tab = setup({ lock: null, status: () => status }), fetch = tab.fetch.getMockImplementation()!;
  tab.fetch.mockImplementationOnce(async (...args) => { const read = await fetch(...args); await held; return read; });
  await tab.relock(LOCK, 8);
  tab.chrome.storage.onChanged.addListener(onKept(tab.view));
  tab.activate(8);
  const left = openPanel(tab.view);
  await drawn();
  tab.activate(7);
  await openPanel(tab.view);
  answer();
  await left;
  status = SHOWN;
  await tab.chrome.storage.session.set({ "copilot-tab:7": KEPT });
  await drawn();
  expect(tab.view.textContent).toContain("Pourquoi Northwind ?");
});

test("a copilot tab whose application is sent says so, never the offer's form", async () => {
  const tab = setup({
    lock: LOCK, status: { ...STATUS, state: "sent" },
    route: (path) => {
      if (path === "/api/applications/42/review") return { status: 200, body: { title: "Chargée de logistique", company: "Northwind", url: KEPT.url, state: "sent", fill_again: false, fill_error: null } };
      if (path === "/api/browser/locks/42") return { status: 200, body: { status: "lifted", tab_id: null } };
      return undefined;
    },
  });
  tab.session["copilot-tab:7"] = KEPT;
  const view = await openWindow();

  expect(view.querySelector(".lock")?.textContent).toBe("Candidature envoyée.");
  expect(button(START)).toBeUndefined();
});
