// The side panel on a tab an agent reads, fills or filled (extension/panel/lock.js): why its send is
// locked, « Reprendre la main », and copilot's panel after it, beside a fictional Northwind tab.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, expect, test, vi } from "vitest";

// @ts-expect-error send_lock.js has no .d.ts, as code_fill.js
import { lockAnswer, syncLocks } from "../../extension/background/send_lock.js";
import { onLocks, onSend, openPanel } from "../../extension/panel.js";
import { attachables, DRAFT, FILE_PAGE, FILES, joindre, later, LETTER, names, openWindow, type Reply, settle, setup, STATUS, TEAM, WHY } from "./tests/extension-panel-fakes";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const TAB = 7, OTHER = 8, OPEN = "Ouvrir le panneau";
const ENTRY = { applicationId: 42, reads: false, allowedHosts: ["jobs.example.org"] }; // an agent's tab, as the worker keeps it
const LIFTED = { applicationId: 42, reads: false, lifted: true };
const MINE = { ...ENTRY, reads: true, copilot: true }; // taken over
const OFFER = "https://jobs.example.org/northwind/chargee-de-logistique";
const REVIEW = {
  application_id: 42, title: "Chargée de logistique", company: "Northwind", url: OFFER, form_url: `${OFFER}/apply`, state: "reviewed",
  problems: [], review_error: null, send_authorized: false, send_error: null, fill_error: null, fill_again: false,
};
const AGENTS = { ...STATUS, state: "reviewed", language: null, photo: null, by_code: false, review: null, problems: [] }; // copilot's status of it
const TAKEN = { ...AGENTS, state: "filled", language: "fr", photo: "auto", review: "done" };
const SET = { status: "set", tab_id: TAB };
const UNLOCK = "Reprendre la main", UNLOCKED = "Envoi débloqué : clique toi-même sur le bouton d'envoi du site.";
const OLD = "Cet onglet est un ancien remplissage : ferme-le. La candidature est dans un autre onglet.";
const STOPPED = "Envoi bloqué : le remplissage s'est arrêté. Relance-le dans applAI.";
const LATER = "Envoi bloqué : applAI remplira ce formulaire dans un autre onglet.";
const ENGLISH: Record<string, string> = {
  "Envoi bloqué : applAI travaille dans cet onglet.": "Sending locked: applAI is working in this tab.",
  "Envoi bloqué : la lecture du formulaire s'est arrêtée. Relance-la dans applAI.": "Sending locked: reading the form stopped. Restart it in applAI.",
  [LATER]: "Sending locked: applAI will fill this form in another tab.",
  [STOPPED]: "Sending locked: filling stopped. Restart it in applAI.",
  "Envoi bloqué : relecture en cours.": "Sending locked: review in progress.",
  "Envoi bloqué : applAI remplit de nouveau ce formulaire dans un autre onglet.": "Sending locked: applAI is filling this form again in another tab.",
  "Envoi bloqué : applAI relit ce formulaire dans un autre onglet.": "Sending locked: applAI is reading this form again in another tab.",
  "Envoi bloqué jusqu'à ta vérification : relis la page, puis reprends la main.": "Sending locked until you check: read the page again, then take over.",
  "La relecture a échoué : relis la page toi-même, puis reprends la main.": "The review failed: read the page yourself, then take over.",
  [OLD]: "This tab is an old filling: close it. The application is in another tab.",
  "Envoi bloqué : applAI ne suit plus cet onglet. « Reprendre la candidature » dans applAI remplit le formulaire de nouveau.": "Sending locked: applAI no longer follows this tab. “Resume the application” in applAI fills the form in again.",
  [UNLOCKED]: "Sending unlocked: click the site's send button yourself.",
  "Déblocage…": "Unlocking…",
  "applAI envoie cette candidature : ne clique pas.": "applAI is sending this application: do not click.",
  "Elle est peut-être partie : vérifie la page et tes e-mails avant de cliquer.": "It may have been sent: check the page and your e-mails before clicking.",
  "applAI n'a pas pu l'envoyer : clique toi-même sur le bouton d'envoi du site.": "applAI could not send it: click the site's send button yourself.",
  "applAI remplit de nouveau ce formulaire dans un autre onglet : n'envoie pas depuis celui-ci.": "applAI is filling this form again in another tab: do not send from this one.",
  "Cet onglet n'est plus à jour : n'envoie pas depuis celui-ci. Suis la candidature dans applAI.": "This tab is out of date: do not send from this one. Follow the application in applAI.",
  "Candidature envoyée.": "Application sent.",
  "L'entreprise a refusé cette candidature.": "The company refused this application.",
  "Candidature abandonnée.": "Application dropped.",
};
const speaking = async <T extends ReturnType<typeof setup>>(language: string, tab: T) => {
  await tab.chrome.storage.local.set({ language });
  return tab;
};

type Now = { entry?: unknown; review?: object; lock?: object; status?: object; takes?: Reply[]; sents?: Reply[]; down?: boolean } & Partial<Parameters<typeof setup>[0]>;

// The tab and applAI as they are now: a test changes `now`, the panel reads it again.
function agentTab({ entry = ENTRY, review = {}, lock = SET, status = {}, takes = [], sents = [], down = false, ...more }: Now = {}) {
  const now = { review: { ...REVIEW, ...review }, lock, status: { ...AGENTS, ...status } as unknown, down };
  const taken: unknown[] = [], sent: string[] = []; // the takeovers posted (path, body), the sends said by hand
  const tab = setup({
    lock: entry, status: () => (now.down ? "unreachable" : now.status), ...more,
    route: (path, init) => {
      if (now.down) return "unreachable";
      if (path === "/api/applications/42/review") return { status: 200, body: now.review };
      if (path === "/api/browser/locks/42") return { status: 200, body: now.lock };
      if (path === "/api/browser/copilot/42/take-over") {
        taken.push([path, JSON.parse(String(init?.body))]);
        return takes.shift() ?? { status: 204, body: null };
      }
      if (path === "/api/browser/copilot/42/sent-by-hand") {
        sent.push(path);
        return sents.shift() ?? { status: 204, body: null };
      }
      return more.route?.(path, init);
    },
  });
  tab.chrome.storage.onChanged.addListener(onLocks(tab.view));
  return { ...tab, now, taken, sent };
}
const drawn = async () => { for (let n = 0; n < 12; n++) await settle(); };
const opened = async (tab: ReturnType<typeof setup>) => { await openPanel(tab.view); await drawn(); };
const line = (tab: ReturnType<typeof setup>) => tab.view.querySelector(".lock")?.textContent;
const wakes = (tab: ReturnType<typeof setup>) => tab.woken().filter((m) => (m as { type: string }).type === "applai-wake");

const AGAIN = { fill_again: true }, ELSEWHERE = { lock: { status: "set", tab_id: OTHER } }, LOST = { lock: { status: "failed", tab_id: null } };
const lifted = (review: object, tab: number | null = TAB) => ({ entry: LIFTED, lock: { status: "lifted", tab_id: tab }, review: { state: "validated", ...review } });
const working = (tab: number | null) => ({ lock: { status: "set", tab_id: tab, working: true } });

test.each<[string, Now, string, ("unlock" | "link" | "both")?]>([
  ["an agent reads", { review: { state: "created" }, ...working(TAB) }, "Envoi bloqué : applAI travaille dans cet onglet.", "unlock"],
  ["an agent fills again, in its new tab", { review: AGAIN, ...working(TAB) }, "Envoi bloqué : applAI travaille dans cet onglet.", "unlock"],
  ["the reading failed", { review: { state: "created" }, status: { state: "created", failed: "read" } }, "Envoi bloqué : la lecture du formulaire s'est arrêtée. Relance-la dans applAI.", "both"],
  ["read, not filled yet", { review: { state: "drafted" }, lock: { status: "pending", tab_id: null } }, LATER, "unlock"],
  ["read, being filled in another tab", { review: { state: "answers_checked" }, ...working(OTHER) }, LATER, "unlock"],
  ["the fill failed before the form was filled", { review: { state: "answers_checked", fill_error: "fill_agent_failed" } }, STOPPED, "both"],
  ["the first review runs", { review: { state: "filled", problems: null }, status: { state: "filled", review: "running" } }, "Envoi bloqué : relecture en cours.", "unlock"],
  ["the review of a form filled again runs", { review: { problems: null } }, "Envoi bloqué : relecture en cours.", "unlock"],
  ["a fill again is asked", { review: AGAIN }, "Envoi bloqué : applAI remplit de nouveau ce formulaire dans un autre onglet.", "unlock"],
  ["a fill again failed", { review: { ...AGAIN, fill_error: "fill_agent_failed" } }, STOPPED, "both"],
  ["read again in another tab", working(OTHER), "Envoi bloqué : applAI relit ce formulaire dans un autre onglet.", "unlock"],
  ["read again, that tab not open yet", working(null), "Envoi bloqué : applAI relit ce formulaire dans un autre onglet.", "unlock"],
  ["reviewed", {}, "Envoi bloqué jusqu'à ta vérification : relis la page, puis reprends la main.", "unlock"],
  ["checked in applAI", { review: { state: "form_checked" } }, "Envoi bloqué jusqu'à ta vérification : relis la page, puis reprends la main.", "unlock"],
  ["filled before Review ran on it", { review: { state: "filled", problems: null }, status: { state: "filled" } }, "Envoi bloqué jusqu'à ta vérification : relis la page, puis reprends la main.", "unlock"],
  ["the review failed", { review: { state: "filled", problems: null, review_error: "timeout" }, status: { state: "filled", review: "failed" } }, "La relecture a échoué : relis la page toi-même, puis reprends la main.", "unlock"],
  ["a later fill took another tab", ELSEWHERE, OLD],
  ["taken over in another tab before it was filled", { ...ELSEWHERE, review: { state: "answers_checked" }, status: { state: "answers_checked", language: "fr", taken_over: true } }, OLD],
  ["its lock lost", { ...LOST, review: { fill_error: "fill_lock_failed" } }, "Envoi bloqué : applAI ne suit plus cet onglet. « Reprendre la candidature » dans applAI remplit le formulaire de nouveau.", "link"],
  ["validated, no send asked", lifted({}), UNLOCKED],
  ["validated, the lock not lifted yet", { ...lifted({}), entry: ENTRY }, "Déblocage…"],
  ["validated in a later fill's tab", lifted({}, OTHER), OLD],
  ["validated, applAI is to send it", lifted({ send_authorized: true }), "applAI envoie cette candidature : ne clique pas."],
  ["a send authorized with no form URL (LinkedIn)", lifted({ send_authorized: true, form_url: null }), UNLOCKED],
  ["sent by applAI, not confirmed", lifted({ send_error: "send_not_confirmed" }), "Elle est peut-être partie : vérifie la page et tes e-mails avant de cliquer."],
  ...["no_tab", "captcha", "no_button", "not_sent"].map((why): [string, Now, string] =>
    [`applAI could not send it: ${why}`, lifted({ send_error: `send_${why}` }), "applAI n'a pas pu l'envoyer : clique toi-même sur le bouton d'envoi du site."]),
  ["a fill again asked once validated", { ...lifted(AGAIN), ...SET }, "applAI remplit de nouveau ce formulaire dans un autre onglet : n'envoie pas depuis celui-ci."],
  ["a fill again failed once validated", lifted({ ...AGAIN, fill_error: "fill_agent_failed" }), "Cet onglet n'est plus à jour : n'envoie pas depuis celui-ci. Suis la candidature dans applAI.", "link"],
  ["filled again since it was validated", { entry: LIFTED, ...ELSEWHERE }, OLD],
  ["reopened since it was validated", { entry: LIFTED, ...LOST, review: { state: "drafted" } }, "Cet onglet n'est plus à jour : n'envoie pas depuis celui-ci. Suis la candidature dans applAI.", "link"],
  ["filled again since it was validated, by an agent at work", { review: { state: "validated", ...AGAIN }, ...working(TAB) }, "Envoi bloqué : applAI travaille dans cet onglet."],
  ["sent", { review: { state: "sent" }, lock: { status: "lifted", tab_id: null, ended: true } }, "Candidature envoyée."],
  ["refused by the company", { review: { state: "refused" }, lock: { status: "lifted", tab_id: null, ended: true } }, "L'entreprise a refusé cette candidature."],
  ["dropped", { review: { state: "dropped" }, lock: { status: "lifted", tab_id: null, ended: true } }, "Candidature abandonnée."],
])("%s", async (_, now, french, gives) => {
  for (const [language, said, takeOver, open, panel] of [["fr", french, UNLOCK, "Ouvrir applAI", OPEN], ["en", ENGLISH[french], "Take over", "Open applAI", "Open the panel"]] as const) {
    const tab = await speaking(language, agentTab(now));
    await opened(tab);

    expect(line(tab)).toBe(said);
    expect(tab.view.querySelector(".offer .company")?.textContent).toBe("Northwind");
    expect(tab.buttons(takeOver)).toHaveLength(["unlock", "both"].includes(gives ?? "") ? 1 : 0);
    expect(tab.view.querySelector<HTMLAnchorElement>("a")?.href).toBe(["link", "both"].includes(gives ?? "") ? "http://127.0.0.1:8000/" : undefined);
    expect(tab.view.querySelector("a")?.textContent).toBe(["link", "both"].includes(gives ?? "") ? open : undefined);
    expect(tab.fetch.mock.calls.some(([url]) => url.endsWith("/api/browser/locks"))).toBe(false); // it hands out the agents' groups

    // The extension's window on the same tab: the card, the sentence, the panel's button, nothing posted.
    tab.fetch.mockClear();
    tab.chrome.runtime.sendMessage.mockClear();
    const view = await openWindow();
    expect(view.querySelector(".lock")?.textContent).toBe(said);
    expect(view.querySelector(".offer .company")?.textContent).toBe("Northwind");
    expect([...document.querySelectorAll("button")].map((b) => b.textContent)).toEqual([panel]);
    expect([tab.fetch.mock.calls.filter(([, init]) => init?.method !== "GET"), tab.woken()]).toEqual([[], []]);
    expect(tab.chrome.sidePanel.open).not.toHaveBeenCalled();
  }
});

test("in English, « Take over » goes from its click to the unlocked sentence", async () => {
  const tab = await speaking("en", agentTab());
  await opened(tab);
  tab.pick("Take over");
  [tab.now.status, tab.now.review] = [TAKEN, { ...REVIEW, state: "filled" }];
  await drawn();
  expect([line(tab), tab.taken.length, wakes(tab).length > 0]).toEqual(["Unlocking…", 1, true]);
  await tab.relock(MINE);
  await drawn();
  expect(line(tab)).toBe(ENGLISH[UNLOCKED]);
});

test.each([
  ["fr", UNLOCK, "applAI a refusé (500).", "applAI ne répond pas : rien n'est débloqué. Relance-le, puis réessaie.", "Je l'ai envoyée", "applAI ne répond pas : relance-le, puis réessaie."],
  ["en", "Take over", "applAI refused (500).", "applAI is not answering: nothing is unlocked. Restart it, then try again.", "I sent it", "applAI is not answering: restart it, then try again."],
])("in %s, a takeover or « Je l'ai envoyée » that fails says so", async (language, takeOver, refused, unreached, sentIt, unsaid) => {
  const tab = await speaking(language, agentTab({ takes: [{ status: 500, body: {} }, "unreachable"] }));
  await opened(tab);
  for (const said of [refused, unreached]) {
    tab.pick(takeOver);
    await drawn();
    expect(tab.view.textContent).toContain(said);
    expect(tab.buttons(takeOver)).toHaveLength(1);
  }

  const by = await speaking(language, mine({ status: { ...TAKEN, send_unconfirmed: true }, sents: ["unreachable"] }));
  await opened(by);
  by.pick(sentIt);
  await drawn();
  expect(by.view.textContent).toContain(unsaid);
  expect(by.buttons(sentIt)).toHaveLength(1);
});

test("on an agent's tab the window never offers the form: no application, or applAI's error, says so", async () => {
  for (const [status, said] of [
    [404, "Aucune candidature d'applAI dans cet onglet."],
    [500, "applAI a répondu 500 : réessaie dans un instant."],
  ] as const) {
    setup({ lock: ENTRY, status: null, route: (path) => (path.startsWith("/api/") ? { status, body: {} } : undefined) });
    const view = await openWindow();
    expect(view.textContent).toBe(said);
    expect([...document.querySelectorAll("button")].map((b) => b.textContent)).toEqual([OPEN]);
  }
});

test("a tab with no lock, or whose application applAI does not have: no application, no button", async () => {
  for (const tab of [agentTab({ entry: null, status: { language: null } }), setup({ lock: ENTRY, status: null })]) {
    await opened(tab);
    expect(tab.view.textContent).toBe("Aucune candidature d'applAI dans cet onglet.");
  }
});

test("the review's problems are listed, worded as the window's", async () => {
  const problems = [{ severity: "blocking", field: "Ville", message: "required_empty" }, { severity: "warning", field: "Salaire", message: "unfilled" }];
  const tab = agentTab({ review: { problems: [...problems].reverse() }, status: { problems } });
  await opened(tab);

  expect([...tab.view.querySelectorAll(".review li")].map((li) => [li.className, li.textContent])).toEqual([
    ["blocking", "Ville : Champ obligatoire vide."], ["warning", "Salaire : Champ non rempli."]]);
  expect(tab.buttons(UNLOCK)).toHaveLength(1);
});

// The worker and the page's lock.js, both real, around the tab: the site's button and the clicks it gets.
function withWorker(tab: ReturnType<typeof agentTab>) {
  const frame = document.body.appendChild(document.createElement("iframe"));
  const site = frame.contentWindow as unknown as Window & typeof globalThis, clicks: string[] = [];
  site.document.body.innerHTML = '<button type="button">Envoyer ma candidature</button>';
  site.document.addEventListener("click", () => clicks.push("click"));
  const world = {}; // the extension's own world in the page
  const inPage = { runtime: { id: "applai", sendMessage: async (m: { type: string }) => (m.type === "applai-lock" ? lockAnswer(TAB, tab.chrome, tab.known) : undefined) } };
  const source = readFileSync(resolve(__dirname, "../../extension/lock.js"), "utf8"); // a classic script, run as Chrome does
  const lock = () => new Function("window", "document", "location", "chrome", "globalThis", "Node", "Event", source)(site, site.document, site.location, inPage, world, site.Node, site.Event);
  const run = tab.chrome.scripting.executeScript.getMockImplementation()!;
  tab.chrome.scripting.executeScript.mockImplementation(async (call) => ("files" in call ? (lock(), []) : run(call)));
  lock();
  return { clicks, send: () => site.document.querySelector("button")?.click(), sync: () => syncLocks(tab.fetch, tab.chrome, tab.known) as Promise<void> };
}
const listed = (send: object) => ({ status: 200, body: [{ application_id: 42, tab_id: TAB, set: true, allowed_hosts: ["jobs.example.org"], ...send }] });

test("« Reprendre la main »: one takeover of that tab, « Déblocage… » until its lock lets the send through; the site's click is cancelled before, not after", async () => {
  let answer: (reply: { status: number; body: unknown }) => void = () => {};
  let send = {};
  const tab = agentTab({ takes: [new Promise((resolve) => { answer = resolve; })], route: (path) => (path === "/api/browser/locks" ? listed(send) : undefined) });
  const { clicks, send: click, sync } = withWorker(tab);
  await opened(tab);
  click();
  expect(clicks).toEqual([]);

  const unlock = tab.buttons(UNLOCK)[0];
  unlock?.click();
  unlock?.click();
  await drawn();
  expect(tab.taken).toEqual([["/api/browser/copilot/42/take-over", { tab_id: TAB }]]);
  expect([line(tab), tab.buttons(UNLOCK), wakes(tab)]).toEqual(["Déblocage…", [], []]);
  await opened(tab); // the window's tab shown again meanwhile
  expect([line(tab), tab.buttons(UNLOCK)]).toEqual(["Déblocage…", []]);

  tab.now.status = TAKEN;
  tab.now.review = { ...REVIEW, state: "filled" };
  answer({ status: 204, body: null });
  await drawn();
  await opened(tab);
  expect(line(tab)).toBe("Déblocage…"); // applAI took it over, the tab's lock did not follow yet
  expect(wakes(tab).length).toBeGreaterThan(0);
  const card = { title: "Chargée de logistique", company: "Northwind", tags: "Lyon · Hybride · CDI" };
  expect(tab.session["copilot-tab:7"]).toEqual({ url: OFFER, card, title: card.title, company: card.company }); // as the window's click keeps it
  click();
  expect(clicks).toEqual([]);

  send = { send: "candidate", copilot: true };
  await sync(); // the worker, woken
  await drawn();
  expect(line(tab)).toBe(UNLOCKED);
  expect([...tab.view.querySelectorAll("h2")].map((h2) => h2.textContent)).toEqual(["Réponses", "Lettre", "Fichiers"]);
  expect([tab.view.firstElementChild?.className, tab.view.textContent?.includes("Clic droit")]).toEqual(["note lock", false]);
  click();
  expect(clicks).toEqual(["click"]);
  expect([tab.taken.length, tab.clicked, tab.submitted]).toEqual([1, [], []]);
});

test("a refusal shows applAI's sentence and the button again, applAI stopped says so, the lock unchanged; a new click then works", async () => {
  const tab = agentTab({ takes: [{ status: 409, body: { detail: "Un agent travaille sur cette candidature : réessaie quand il a fini." } }] });
  await opened(tab);
  tab.pick(UNLOCK);
  await drawn();
  expect(tab.view.textContent).toContain("Un agent travaille sur cette candidature");
  expect(tab.buttons(UNLOCK)).toHaveLength(1);

  tab.now.down = true;
  tab.pick(UNLOCK);
  await drawn();
  expect(tab.view.textContent).toContain("applAI ne répond pas : rien n'est débloqué.");
  expect(tab.view.textContent).not.toContain("Un agent travaille");
  expect([tab.buttons(UNLOCK).length, tab.session, await tab.chrome.storage.local.get("send-locks"), wakes(tab)]).toEqual([1, {}, { "send-locks": { 7: ENTRY } }, []]);

  [tab.now.down, tab.now.status, tab.now.review] = [false, TAKEN, { ...REVIEW, state: "filled" }];
  tab.pick(UNLOCK);
  await drawn();
  expect([line(tab), tab.taken.length]).toEqual(["Déblocage…", 2]);
});

test("a takeover whose answer is lost: the panel sees it at its next read, wakes the worker and goes on", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const tab = agentTab({ takes: ["unreachable"] });
  await openPanel(tab.view);
  tab.pick(UNLOCK);
  await later(0);
  expect(tab.view.textContent).toContain("rien n'est débloqué");
  [tab.now.status, tab.now.review] = [TAKEN, { ...REVIEW, state: "filled" }];
  await later(2000);
  expect([line(tab), wakes(tab).length]).toEqual(["Déblocage…", 1]);
  expect(tab.view.textContent).not.toContain("rien n'est débloqué");
});

test("the panel reads the tab every 2 s and draws what changed; applAI down keeps it as it was; once sent it stops", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const tab = agentTab({ review: { problems: null } });
  await openPanel(tab.view);
  expect(line(tab)).toBe("Envoi bloqué : relecture en cours.");
  tab.now.down = true;
  await later(2000);
  expect(line(tab)).toBe("Envoi bloqué : relecture en cours.");
  [tab.now.down, tab.now.review] = [false, REVIEW];
  await later(2000);
  expect(tab.buttons(UNLOCK)).toHaveLength(1);
  tab.now.review = { ...REVIEW, state: "sent" };
  await later(2000);
  expect(line(tab)).toBe("Candidature envoyée.");
  const reads = tab.fetch.mock.calls.length;
  await later(10_000);
  expect(tab.fetch.mock.calls).toHaveLength(reads);
});

test("the panel open on a tab before its agent's lock draws the application once the lock is set; another tab's lock draws nothing", async () => {
  const tab = agentTab({ entry: null });
  await opened(tab);
  const reads = tab.fetch.mock.calls.length;
  await tab.relock(ENTRY, OTHER);
  await drawn();
  expect(tab.fetch.mock.calls).toHaveLength(reads);
  await tab.relock(ENTRY);
  await drawn();
  expect([tab.view.querySelector(".offer .title")?.textContent, tab.buttons(UNLOCK).length]).toEqual(["Chargée de logistique", 1]);
});

test("two locked tabs: the panel shows, and unlocks, the active one's only", async () => {
  const theirs = { ...REVIEW, application_id: 43, company: "Brightlake", url: "https://jobs.example.org/brightlake/1" };
  const taken: string[] = [];
  const tab = agentTab({ route: (path, init) => {
    if (path === "/api/applications/43/review") return { status: 200, body: theirs };
    if (path === "/api/browser/locks/43") return { status: 200, body: { status: "set", tab_id: OTHER } };
    if (path === "/api/browser/copilot/43/take-over") taken.push(String(init?.body));
    return path.startsWith("/api/browser/copilot/43") ? { status: 204, body: null } : undefined;
  } });
  await tab.relock({ ...ENTRY, applicationId: 43 }, OTHER);
  await opened(tab);
  expect(tab.view.querySelector(".company")?.textContent).toBe("Northwind");

  tab.activate(OTHER);
  await opened(tab);
  expect(tab.view.querySelector(".company")?.textContent).toBe("Brightlake");
  tab.pick(UNLOCK);
  await drawn();
  expect([taken, tab.taken]).toEqual([['{"tab_id":8}'], []]);
});

const mine = (more: Now = {}) => agentTab({ entry: MINE, status: TAKEN, review: { state: "filled" }, ...more });

test("after the takeover, a send applAI did not see confirmed: « Je l'ai envoyée » in place of « clique », posted once; a failure says so", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const tab = mine({ sents: [{ status: 409, body: { detail: "Cette candidature est abandonnée." } }, "unreachable"] });
  await openPanel(tab.view);
  expect(line(tab)).toBe(UNLOCKED);
  tab.now.status = { ...TAKEN, send_unconfirmed: true };
  await later(2000);
  expect(tab.view.querySelector(".unconfirmed strong")?.textContent).toBe("Envoi non confirmé");
  expect(line(tab)).toBeUndefined();

  for (const said of ["Cette candidature est abandonnée.", "applAI ne répond pas"]) {
    tab.pick("Je l'ai envoyée");
    await later(0);
    expect(tab.view.textContent).toContain(said);
  }
  const button = tab.buttons("Je l'ai envoyée")[0];
  button?.click();
  button?.click();
  [tab.now.status, tab.now.review] = [{ ...TAKEN, state: "sent" }, { ...REVIEW, state: "sent" }];
  await later(0);
  expect([tab.sent.length, line(tab)]).toEqual([3, "Candidature envoyée."]);
});

test("after the takeover, a send confirmed shows « Candidature envoyée. »; an unchanged read leaves the box the candidate types in", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const tab = mine();
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  await later(0);
  const box = tab.view.querySelector("textarea");
  box?.focus();
  await later(4000);
  expect(document.activeElement).toBe(box);
  [tab.now.status, tab.now.review] = [{ ...TAKEN, state: "sent" }, { ...REVIEW, state: "sent" }];
  await later(2000);
  expect(line(tab)).toBe("Candidature envoyée.");
});

const AT_WORK = { ...ENTRY, copilot: true, working: true }, HANDED = { ...TAKEN, state: "created", filled: null, review: null, files: [], taken_over: true };
const STUCK = "L'agent ne s'est pas encore arrêté : l'onglet reste bloqué. Réessaie.";
test("in a copilot tab an agent works in: Take over above the answers, refused while the agent goes on, then the page is told the candidate's clicks pass", async () => {
  let send: object = { copilot: true, working: true };
  const tab = agentTab({
    entry: AT_WORK, status: { ...TAKEN, state: "created", filled: null, review: null, by_code: true }, review: { state: "created" }, lock: { ...SET, working: true },
    takes: [{ status: 409, body: { detail: STUCK } }, "unreachable"], route: (path) => (path === "/api/browser/locks" ? listed(send) : undefined),
  });
  const { clicks, send: click, sync } = withWorker(tab);
  await sync();
  await opened(tab);
  expect(await lockAnswer(TAB, tab.chrome, tab.known)).not.toHaveProperty("copilot");
  expect([line(tab), tab.view.querySelectorAll(".answers").length > 0]).toEqual(["Envoi bloqué : applAI travaille dans cet onglet.", true]);
  for (const said of [STUCK, "applAI ne répond pas : rien n'est débloqué."]) {
    tab.pick(UNLOCK);
    await drawn();
    expect(tab.view.textContent).toContain(said);
    click();
    expect([tab.buttons(UNLOCK).length, clicks, wakes(tab)]).toEqual([1, [], []]);
  }

  tab.now.status = HANDED;
  const unlock = tab.buttons(UNLOCK)[0];
  unlock?.click();
  unlock?.click();
  await drawn();
  expect([line(tab), tab.buttons(UNLOCK), tab.taken.length, wakes(tab).length]).toEqual(["Déblocage…", [], 3, 1]);
  send = { copilot: true };
  tab.now.lock = SET;
  await sync(); // the worker, woken
  await drawn();
  expect(await lockAnswer(TAB, tab.chrome, tab.known)).toMatchObject({ locked: true, copilot: true }); // ADR 0024
  expect([line(tab), tab.view.textContent?.includes(STUCK)]).toEqual([UNLOCKED, false]);
  expect(tab.view.textContent).toContain("Aucun fichier préparé : tu as repris la main avant qu'applAI les fasse.");
  expect(tab.view.textContent).not.toContain("Clic droit"); // code writes no answer there
});

test("a send not confirmed, then a fill again in the copilot tab: Take over while the agent works, beside « Je l'ai envoyée »", async () => {
  const tab = agentTab({ entry: AT_WORK, status: { ...TAKEN, send_unconfirmed: true }, review: { state: "filled" }, lock: { ...SET, working: true } });
  await opened(tab);
  expect([line(tab), tab.buttons(UNLOCK).length, tab.buttons("Je l'ai envoyée").length]).toEqual(["Envoi bloqué : applAI travaille dans cet onglet.", 1, 1]);
  tab.pick(UNLOCK);
  await drawn();
  expect(tab.taken).toHaveLength(1);
});

test("an agent that starts, then ends by itself in the open panel's tab: Take over comes, then goes", async () => {
  const tab = agentTab({ entry: { ...AT_WORK, working: undefined }, status: { ...TAKEN, state: "answers_checked" }, review: { state: "answers_checked" } });
  await opened(tab);
  expect(tab.buttons(UNLOCK)).toEqual([]);
  await tab.relock(AT_WORK);
  await drawn();
  expect(tab.buttons(UNLOCK)).toHaveLength(1);
  await tab.relock(MINE);
  await drawn();
  expect([tab.buttons(UNLOCK), line(tab)]).toEqual([[], UNLOCKED]);
});

test.each(["created", "form_captured", "drafted", "answers_checked"])("taken over at %s: an answer adjusted is the candidate's to copy, and the window says no agent goes on", async (state) => {
  const tab = agentTab({ entry: EARLY, status: { ...HANDED, state }, review: { state }, rewrites: [{ status: 200, body: NEW }] });
  await opened(tab);
  expect(line(tab)).toBe(UNLOCKED);
  tab.pick("Pourquoi Northwind ?");
  tab.pick("Plus court");
  await drawn();
  expect(tab.view.textContent).toContain("Réponse ajustée : copie-la dans la page.");
  const view = await openWindow();
  expect(view.querySelector(".block strong")?.textContent).toBe("Tu as repris la main");
  expect(view.querySelector('[data-state="running"], [data-state="error"]')).toBeNull();
});

test("a Review the takeover ended is said stopped in the window, not failed, and can be run again", async () => {
  agentTab({ entry: MINE, status: { ...TAKEN, review: "stopped", taken_over: true }, review: { state: "filled" } });
  const review = (await openWindow()).querySelector(".review");
  expect([review?.className, review?.querySelector("strong")?.textContent]).toEqual(["block review", "Relecture arrêtée : tu as repris la main"]);
  expect(review?.querySelector("button")?.textContent).toBe("Relancer la relecture");
});

const EARLY = { ...MINE, reads: false }, BEFORE = { ...TAKEN, state: "created", filled: null, review: null, by_code: true };
const REPORT = { "copilot-send:42": { path: "/sent", body: {} } }; // as the worker keeps a send applAI has not taken
test.each([
  ["fr", "applAI ne répond pas : ton envoi n'est pas enregistré. Relance-le : il l'enregistrera en une minute.", "Candidature envoyée."],
  ["en", "applAI is not answering: your send is not recorded. Restart it: it will record it within a minute.", "Application sent."],
])("applAI not reached at the send, in %s: the open panel says it is not recorded, another application's never; recorded, that it is sent", async (language, said, sent) => {
  const tab = await speaking(language, agentTab({ entry: EARLY, status: BEFORE, review: { state: "created" } }));
  tab.chrome.storage.onChanged.addListener(onSend(tab.view));
  await opened(tab);
  tab.now.down = true;
  await tab.chrome.storage.local.set({ "copilot-send:43": REPORT["copilot-send:42"] });
  await drawn();
  expect(tab.view.textContent).not.toContain(said);
  await tab.chrome.storage.local.set(REPORT);
  await drawn();
  expect(tab.view.textContent).toBe(said);
  await opened(tab); // closed, then opened again
  expect(tab.view.textContent).toBe(said);
  [tab.now.down, tab.now.status, tab.now.review] = [false, { ...BEFORE, state: "sent" }, { ...REVIEW, state: "sent" }];
  await tab.chrome.storage.local.remove("copilot-send:42"); // applAI took it at the minute's alarm
  await drawn();
  expect(line(tab)).toBe(sent);
});

test.each([
  ["fr", "applAI ne répond pas : ton envoi n'est pas enregistré. Relance-le, puis clique « Je l'ai envoyée » quand il s'affiche, en une minute."],
  ["en", "applAI is not answering: your send is not recorded. Restart it, then click “I sent it” when it shows, within a minute."],
])("applAI not reached at an unconfirmed send, in %s: the panel asks for the click that records it", async (language, said) => {
  const tab = await speaking(language, agentTab({ entry: EARLY, status: BEFORE, review: { state: "created" } }));
  await tab.chrome.storage.local.set({ "copilot-send:42": { path: "/unconfirmed", body: {} } });
  tab.now.down = true;
  await opened(tab);
  expect(tab.view.textContent).toBe(said);
});

test("applAI stopped with no send waiting: the panel only says it does not answer", async () => {
  const tab = agentTab({ entry: EARLY, down: true });
  await opened(tab);
  expect(tab.view.textContent).toBe("applAI ne répond pas : relance-le, puis rouvre ce panneau.");
});

test("a send from before the form was filled: « Je l'ai envoyée » when unconfirmed, « Candidature envoyée. » once recorded", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const tab = agentTab({ entry: EARLY, status: BEFORE, review: { state: "created" } });
  await openPanel(tab.view);
  tab.now.status = { ...BEFORE, send_unconfirmed: true };
  await later(2000);
  expect(tab.view.querySelector(".unconfirmed strong")?.textContent).toBe("Envoi non confirmé");
  [tab.now.status, tab.now.review] = [{ ...BEFORE, state: "sent" }, { ...REVIEW, state: "sent" }];
  await later(2000); // recorded on its own: no click here
  expect([tab.sent.length, line(tab)]).toEqual([0, "Candidature envoyée."]);
});

test("copilot's tab whose offer's URL was not kept is found by its lock; the line follows its lock", async () => {
  const tab = agentTab({ entry: { ...MINE, reads: false }, review: { state: "filled" }, status: TAKEN });
  const byForm = tab.fetch.getMockImplementation()!;
  tab.fetch.mockImplementation(async (url, init) => (url.includes("northwind%2Fapply") ? new Response("{}", { status: 404 }) : byForm(url, init)));
  await opened(tab);
  expect([tab.view.querySelectorAll(".answers").length, line(tab)]).toEqual([2, undefined]);
  await tab.relock(MINE);
  await drawn();
  expect(line(tab)).toBe(UNLOCKED);
  await tab.relock(ENTRY); // no longer copilot's
  tab.now.lock = { status: "set", tab_id: OTHER };
  await drawn();
  expect(line(tab)).toBe(OLD);
});

const NEW = { ...DRAFT, answers: DRAFT.answers.map((a) => (a.id === 0 ? { ...a, text: "Texte ajusté." } : a)) };
test.each([
  ["code does not fill", MINE, TAKEN, "copie-la dans la page.", 0],
  ["code fills", undefined, { ...STATUS, by_code: true }, "applAI la met dans la page.", 1],
  ["an agent is still to fill", undefined, { ...TAKEN, state: "drafted" }, "applAI la met dans la page.", 1],
])("an answer adjusted, then a variant picked, in a tab %s: what the candidate has to do", async (_, entry, status, said, loops) => {
  const tab = setup({ status, rewrites: [{ status: 200, body: NEW }], ...(entry ? { lock: entry } : {}) });
  if (loops === 0) tab.field("why").value = "Ma propre phrase."; // nothing replaces it: nothing to confirm
  await openPanel(tab.view);
  tab.pick("Pourquoi Northwind ?");
  await settle();
  tab.pick("Plus court");
  await drawn();
  expect(tab.view.textContent).toContain(`Réponse ajustée : ${said}`);
  expect(tab.woken()).toHaveLength(loops);

  tab.pick("‹ Tout");
  await drawn();
  tab.pick("Une réussite en équipe ?");
  await settle();
  tab.pick("3 variantes");
  await drawn();
  tab.pick("Choisir");
  await drawn();
  expect(tab.view.textContent).toContain(`Variante choisie : ${said}`);
  expect([tab.woken().length, tab.field("team").value]).toEqual([2 * loops, TEAM]);
  expect(tab.field("why").value).toBe(loops ? WHY : "Ma propre phrase.");
});

test("a letter attached as a file, adjusted in a tab code does not fill: the page's is old until « Joindre ici » replaces it", async () => {
  const shorter = { ...DRAFT, answers: DRAFT.answers.map((a) => (a.id === 2 ? { ...a, text: LETTER.replace("Cordialement.", "Bien à vous.") } : a)) };
  const tab = mine({ html: FILE_PAGE("Lettre jointe"), status: { ...TAKEN, files: [FILES[1]] }, rewrites: [{ status: 200, body: shorter }], letters: ["ok"] });
  const slot = attachables(tab)[0], old = new File(["old"], "Lettre Northwind.pdf");
  Object.defineProperty(slot, "files", { value: [old], configurable: true, writable: true });
  await opened(tab);
  tab.pick("Lettre de motivation");
  tab.pick("Plus court");
  await drawn();

  const REPLACE = "Lettre ajustée : remplace-la dans la page avec « Joindre ici ».";
  expect(tab.view.textContent).toContain(REPLACE);
  expect(tab.view.textContent).not.toContain("applAI la met dans la page");
  tab.pick("‹ Tout");
  await drawn();
  expect(tab.view.querySelector(".file .kind")?.textContent).toBe("Lettre · ancienne version dans la page");
  tab.pick("Lettre de motivation");
  tab.pick("Joindre ici");
  await drawn();
  expect([slot?.files?.[0] === old, names(slot)]).toEqual([false, ["cover_letter.pdf"]]);
  expect(tab.view.textContent).toContain("Joint.");
  expect(tab.view.textContent).not.toContain(REPLACE);
});

const REPLACE = "Lettre ajustée : remplace-la dans la page avec « Joindre ici ».";
// The letter the form takes as a file, the old one in the page, in a tab code does not fill.
function letterTab(status: object = {}, held = FILES[1]!.name) {
  const shorter = { ...DRAFT, answers: DRAFT.answers.map((a) => (a.id === 2 ? { ...a, text: LETTER.replace("Cordialement.", "Bien à vous.") } : a)) };
  const tab = mine({ html: FILE_PAGE("Lettre jointe"), status: { ...TAKEN, files: [FILES[1]], ...status }, rewrites: [{ status: 200, body: shorter }], letters: ["ok", "ok", "ok"] });
  Object.defineProperty(attachables(tab)[0], "files", { value: [new File(["old"], held)], configurable: true, writable: true });
  return tab;
}
const adjustLetter = async (tab: ReturnType<typeof setup>) => {
  tab.pick("Lettre de motivation");
  tab.pick("Plus court");
  await drawn();
};
const kind = (tab: ReturnType<typeof setup>) => tab.view.querySelector(".file .kind")?.textContent;

test("a « Joindre ici » under way when the letter is adjusted leaves the old version marked", async () => {
  const tab = letterTab({}, "Autre.pdf");
  const real = tab.chrome.runtime.sendMessage.getMockImplementation()!;
  let go = () => {};
  const held = new Promise<void>((resolve) => { go = resolve; });
  tab.chrome.runtime.sendMessage.mockImplementationOnce(async (message) => { await held; return real(message); });
  await opened(tab);
  joindre(tab);
  await drawn();
  await adjustLetter(tab);
  go();
  await drawn();

  expect(tab.view.textContent).toContain(REPLACE);
  expect(tab.view.textContent).not.toContain("Joint.");
});

test("the old version's mark stays through a fill again that fails, and goes once one filled the form", async () => {
  const tab = letterTab({ fill_count: 1 });
  await opened(tab);
  await adjustLetter(tab);
  expect(tab.view.textContent).toContain(REPLACE);

  tab.now.status = { ...TAKEN, files: [FILES[1]], fill_count: 1, fill_error: "fill_agent_failed" };
  await opened(tab);
  expect(kind(tab)).toBe("Lettre · ancienne version dans la page");

  tab.now.status = { ...TAKEN, files: [FILES[1]], fill_count: 2 };
  await opened(tab);
  expect(kind(tab)).toBe("Lettre · joint");
  tab.pick("Lettre de motivation");
  expect(tab.view.textContent).not.toContain(REPLACE);
});

const STOPPED_FILL = "Réponse ajustée : elle ira dans la page quand tu relanceras le remplissage dans applAI.";
test.each<[string, object, string, string]>([
  ["a fill again is asked or runs", { filling_again: true }, "Réponse ajustée : applAI la met dans la page.", ""],
  ["the first fill is to come", { state: "answers_checked" }, "Réponse ajustée : applAI la met dans la page.", ""],
  ["a fill again failed", { filling_again: true, fill_error: "fill_agent_failed" }, STOPPED_FILL, ""],
  ["the first fill failed", { state: "answers_checked", fill_error: "fill_agent_failed" }, STOPPED_FILL, ""],
  ["the first fill failed, finished by hand", { state: "answers_checked", fill_error: "fill_agent_failed", by_hand: true }, "Réponse ajustée : copie-la dans la page.", REPLACE],
])("in a tab an agent fills, %s: an answer, then a letter's file, adjusted say who puts them there", async (_, status, said, replace) => {
  const tab = letterTab(status);
  await opened(tab);
  tab.pick("Pourquoi Northwind ?");
  tab.pick("Plus court");
  await drawn();
  expect(tab.view.textContent).toContain(said);
  tab.pick("‹ Tout");
  await drawn();
  await adjustLetter(tab);
  expect(tab.view.textContent).toContain(replace || said);
  expect(tab.view.textContent?.includes(REPLACE)).toBe(replace !== "");
  tab.side("Aperçu");
  await drawn();
  expect(tab.view.textContent?.includes(REPLACE)).toBe(replace !== "");
  expect(tab.woken().some((m) => (m as { type: string }).type === "applai-code-fill")).toBe(false);
});

test("a fill again asked since the last read is known once the text is adjusted; what is said follows its failure, a retry and its end", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const tab = letterTab({ fill_count: 1 });
  const at = (status: object) => { tab.now.status = { ...TAKEN, files: [FILES[1]], ...status }; };
  await openPanel(tab.view);
  await later(0);
  at({ fill_count: 1, filling_again: true });
  tab.pick("Pourquoi Northwind ?");
  tab.pick("Plus court");
  await later(0);
  expect(tab.view.textContent).toContain("Réponse ajustée : applAI la met dans la page.");

  await tab.relock({ ...MINE, reads: false }); // locked again for that fill
  at({ fill_count: 1, filling_again: true, fill_error: "fill_agent_failed" });
  await later(2000);
  expect(tab.view.textContent).toContain(STOPPED_FILL);
  at({ fill_count: 1, filling_again: true });
  await later(2000);
  expect(tab.view.textContent).toContain("Réponse ajustée : applAI la met dans la page.");
  at({ fill_count: 2 });
  await later(2000);
  expect(tab.view.textContent).not.toContain("Réponse ajustée");
});

test("a letter adjusted just after a fill was stored, not read yet, stays the old version until the next one", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const tab = letterTab({ fill_count: 1 });
  await openPanel(tab.view);
  await later(0);
  tab.now.status = { ...TAKEN, files: [FILES[1]], fill_count: 2 };
  tab.pick("Lettre de motivation");
  tab.pick("Plus court");
  await later(2000);
  tab.pick("‹ Tout");
  await later(0);
  expect(kind(tab)).toBe("Lettre · ancienne version dans la page");
  tab.now.status = { ...TAKEN, files: [FILES[1]], fill_count: 3 };
  await later(2000);
  expect(kind(tab)).toBe("Lettre · joint");
});

test.each([
  ["to replace", {}, "Pas joint : cette case prend le CV et la lettre", "Lettre ajustée : sa case prend aussi le CV"],
  ["about to be filled again", { filling_again: true }, "Pas maintenant : applAI remplit cet onglet", "Réponse ajustée : applAI la met dans la page."],
])("the CV and the letter in one field an agent filled, %s: neither takes the other's place", async (_, status, refused, adjusted) => {
  const tab = letterTab({ files: FILES, letter_with_cv: true, ...status }, `CV_${FILES[1]!.name}`);
  const slot = attachables(tab)[0], [file] = slot!.files!;
  const kinds = () => [...tab.view.querySelectorAll(".file .kind")].map((k) => k.textContent);
  await opened(tab);
  expect(kinds()).toEqual(["CV · joint", "Lettre · joint"]);

  await adjustLetter(tab);
  expect(tab.view.textContent).toContain(adjusted);
  expect(tab.view.textContent).not.toContain(REPLACE);
  tab.pick("‹ Tout");
  await drawn();
  expect(kinds()).toEqual(["CV · joint", "Lettre · ancienne version dans la page"]);
  joindre(tab);
  await drawn();
  expect(tab.view.textContent).toContain(refused);

  tab.pick(FILES[0]!.name); // the CV's screen: its title edited renders it again
  const title = tab.view.querySelector<HTMLInputElement>("input.title")!;
  title.value = "Responsable logistique";
  title.dispatchEvent(new Event("input"));
  tab.pick("Modifier");
  await drawn();
  expect([tab.titled.length, tab.view.textContent?.includes(refused), tab.view.textContent?.includes("rejoint dans la page")]).toEqual([1, true, false]);
  expect([slot?.files?.[0] === file, tab.woken()]).toEqual([true, []]);
});

test("« Nouvelle réponse » in a tab code does not fill: the panel says so before any post", async () => {
  const tab = mine();
  await openPanel(tab.view, { tabId: TAB, selection: "Pourquoi nous ?" });
  await drawn();
  expect(tab.view.textContent).toContain("applAI n'écrit pas dans cette page : écris ta réponse toi-même.");
  expect([tab.buttons("Rédiger et remplir"), tab.questioned]).toEqual([[], []]);
});
