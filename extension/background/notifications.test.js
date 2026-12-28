// The notifications of the good offers just found and their « Postuler » (#1421), through the worker's
// real listeners, with applAI's answers and Chrome faked; run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { READ } from "../background.js";
import { openAskedTabs } from "../code_fill.js";
import manifest from "../manifest.json" with { type: "json" };
import { APPLAI } from "./connection.js";
import { lastLocks, syncLocks } from "./send_lock.js";

const OFFER = (id, more = {}) => ({ id, title: `Data engineer ${id}`, company: "Pivoine Analytics", score: 82, earlier_application: null, ...more });
const FORM = (id) => `https://jobs.lever.co/pivoine-analytics/${id}/apply`;
const ASKED = (id) => ({ application_id: id, url: FORM(id) });
const REVIEW = { state: "created", title: "Data engineer", company: "Pivoine Analytics", form_url: null, offer_closed: false, copilot_tab_closed: false };
const [POSTULER, VOIR] = [0, 1];
let started = 0, tabIds = 100;

// applAI (state: what it lists and answers; down: stopped) and a Chrome with window 3 in front. start()
// is the worker starting, afresh each time; minute() the alarm, as the worker's modules hear it; click()
// a click on a notification, on its button or, with none, on itself.
async function env(state = {}) {
  state = { offers: [], asked: [], review: REVIEW, accept: (id) => Response.json({ application_id: id + 30 }), tabStatus: 202, windows: [3], panels: [], ...state };
  const posts = [], shown = new Map(), tabs = new Map(), focused = [], panel = [], session = {}, local = {}, listeners = {};
  const on = (name) => ({ addListener: (listener) => { listeners[name] = listener; } });
  const fetch = async (url, { body } = {}) => {
    const path = url.replace(APPLAI, "");
    if (state.down || state.fails?.test(path)) throw new TypeError("Failed to fetch");
    if (body) posts.push([path, JSON.parse(body)]);
    const [, id, last] = path.match(/\/(\d+)\/(\w+)$/) ?? [];
    if (path === "/api/browser/notifications") return Response.json(state.offers);
    if (path === "/api/browser/notifications/shown") {
      state.offers = state.offers.filter((offer) => !JSON.parse(body).offer_ids.includes(offer.id));
      return new Response(null, { status: 204 });
    }
    if (last === "accept") return state.accept(Number(id));
    if (path === "/api/browser/code-fills") return Response.json(state.asked);
    if (path === "/api/browser/locks") return Response.json(state.locks ?? []);
    if (/locks\/\d+$/.test(path)) return Response.json({ status: state.lock });
    if (last === "tab") {
      if (state.tabStatus === 202) state.asked = state.asked.filter((asked) => asked.application_id !== Number(id));
      return Response.json({}, { status: state.tabStatus });
    }
    if (last === "review") return typeof state.review === "number" ? new Response(null, { status: state.review }) : Response.json(state.review);
    return Response.json([]);
  };
  const windowOf = (id = state.windows[0]) => (state.windows.includes(id) ? id : Promise.reject(new Error(`No window with id: ${id}.`)));
  const chrome = {
    alarms: { onAlarm: on("alarm") },
    notifications: {
      create: async (id, options) => { if (state.muted) throw new Error("muted"); shown.set(id, options); (state.toasts ??= []).push(id); return id; },
      clear: async (id) => shown.delete(id),
      getAll: async () => Object.fromEntries([...shown.keys()].map((id) => [id, true])),
      onClicked: on("clicked"), onButtonClicked: on("button"),
    },
    runtime: { getManifest: () => manifest, getURL: (path) => `chrome-extension://applai/${path}`, getContexts: async () => state.panels.map((windowId) => ({ windowId })) },
    sidePanel: {
      open: async ({ windowId }) => { panel.push(["open", windowId]); if (state.noGesture) throw new Error("No user gesture"); },
      close: async ({ windowId }) => { panel.push(["close", windowId]); },
    },
    storage: {
      session: { get: async () => structuredClone(session), set: async (items) => { Object.assign(session, structuredClone(items)); }, remove: async (key) => { delete session[key]; } },
      local: {
        get: async () => {
          if (state.unreadable) throw new Error("storage");
          return structuredClone({ ...local, ...(state.language && { language: state.language }) });
        },
        set: async (items) => { Object.assign(local, structuredClone(items)); },
      },
    },
    scripting: { executeScript: async () => [] },
    tabGroups: { query: async () => [{ id: 5 }] },
    tabs: {
      create: async ({ url, windowId, active = true }) => {
        const tab = { id: ++tabIds, url, windowId: await windowOf(windowId), active, status: "complete", groupId: -1 };
        return (tabs.set(tab.id, tab), { ...tab });
      },
      get: async (id) => (await state.loading, tabs.has(id) ? { ...tabs.get(id) } : Promise.reject(new Error(`No tab with id: ${id}.`))),
      update: async (id, { active }) => { tabs.get(id).active = active; },
      remove: async (id) => { tabs.delete(id); },
      group: async () => 5,
    },
    windows: {
      getLastFocused: async () => ({ id: await windowOf() }),
      update: async (id, options) => { focused.push([id, options.focused]); },
      create: async ({ url }) => {
        const tab = { id: ++tabIds, url, windowId: 9, active: true, status: "complete", groupId: -1 };
        state.windows.push(9);
        tabs.set(tab.id, tab);
        return { id: 9, tabs: [{ ...tab }] };
      },
    },
  };
  [globalThis.chrome, globalThis.fetch] = [chrome, fetch];
  const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
  const start = async () => { lastLocks.tabs = null; await import(`./notifications.js?worker=${started++}`); };
  await start();
  return {
    state, posts, shown, tabs, focused, panel, session, start, settle,
    minute: async () => { listeners.alarm({ name: READ }); openAskedTabs(); await settle(); },
    click: (id, button) => { if (button === undefined) listeners.clicked(id); else listeners.button(id, button); return settle(); },
    urls: () => [...tabs.values()].map(({ url, active, windowId }) => [url, active, windowId]),
    accepts: () => posts.filter(([path]) => path.endsWith("/accept")).length,
    texts: () => [...shown.values()].map(({ title, message }) => `${title} | ${message}`),
  };
}

// An offer notified, then its « Postuler » clicked: application 42 of offer 12.
async function postuler(state) {
  const fake = await env({ offers: [OFFER(12)], ...state });
  await fake.minute();
  await fake.click("offers:12:3", POSTULER);
  return fake;
}

test("an offer listed gives one notification at the next minute, is marked shown, and says an earlier application at the company", async () => {
  const earlier_application = { company: "Brightlake", title: "Data analyst", status: "sent", count: 1 };
  const fake = await env({ offers: [OFFER(12), OFFER(13, { company: "Brightlake", score: 64, earlier_application })] });
  await fake.minute();
  assert.deepEqual([...fake.shown], [
    ["offers:12:3", { title: "Data engineer 12", message: "Pivoine Analytics · 82/100" }],
    ["offers:13:3", { title: "Data engineer 13", message: "Brightlake · 64/100\nDéjà postulé chez Brightlake : Data analyst" }],
  ].map(([id, texts]) => [id, { type: "basic", iconUrl: "chrome-extension://applai/icon-128.png", ...texts, buttons: [{ title: "Postuler" }, { title: "Voir l'offre" }] }]));
  assert.deepEqual(fake.posts, [["/api/browser/notifications/shown", { offer_ids: [12, 13] }]]);

  fake.shown.clear(); // the candidate dismissed them
  await fake.minute();
  assert.deepEqual([fake.shown.size, fake.tabs.size], [0, 0]);
});

test("an offer whose application is started under another link says so, a sent one at the company coming first; « Postuler » stays offered", async () => {
  const started_application = "Data engineer (stage 6 mois, Lyon)";
  const earlier_application = { company: "Pivoine Analytics", title: "Data analyst", status: "sent", count: 1 };
  const fake = await env({ offers: [OFFER(12, { started_application }), OFFER(13, { started_application, earlier_application })] });
  await fake.minute();
  assert.deepEqual([...fake.shown.values()].map(({ message, buttons }) => [message, buttons.length]), [
    [`Pivoine Analytics · 82/100\nDéjà commencée dans applAI : ${started_application}`, 2],
    ["Pivoine Analytics · 82/100\nDéjà postulé chez Pivoine Analytics : Data analyst", 2],
  ]);

  fake.state.offers = [1, 2, 3, 4].map((id) => OFFER(id, { started_application }));
  fake.shown.clear();
  await fake.minute();
  assert.deepEqual(fake.texts(), ["4 bonnes offres trouvées | Clique pour les voir dans applAI."]);
});

test("applAI not reached when marking it shown: the same notification again, never a second one beside it, whatever window or offers came since", async () => {
  const fake = await env({ offers: [OFFER(12)], fails: /shown/ });
  await fake.minute();
  fake.state.windows = [4, 3];
  await fake.minute();
  assert.deepEqual(fake.state.toasts, ["offers:12:3", "offers:12:3"]);

  fake.state.offers = [12, 13, 14, 15].map((id) => OFFER(id));
  await fake.minute();
  assert.deepEqual([...fake.shown.keys()], ["offers:12,13,14,15:4"]);

  [fake.state.offers, fake.state.fails] = [[OFFER(13)], null];
  await fake.minute();
  assert.deepEqual([[...fake.shown.keys()], fake.posts], [["offers:13:4"], [["/api/browser/notifications/shown", { offer_ids: [13] }]]]);
});

test("a notification Chrome did not show is not marked; the next start of the worker shows it", async () => {
  const fake = await env({ offers: [OFFER(12)], muted: true });
  await fake.minute();
  assert.deepEqual(fake.posts, []);
  fake.state.muted = false;
  await fake.start();
  await fake.minute();
  assert.deepEqual([[...fake.shown.keys()], fake.posts.length], [["offers:12:3"], 1]);
});

test("two rounds at once show and mark an offer once; applAI stopped shows nothing, and the next minute does", async () => {
  const fake = await env({ offers: [OFFER(12)], down: true });
  await fake.minute();
  assert.equal(fake.shown.size, 0);
  fake.state.down = false;
  await Promise.all([fake.minute(), fake.minute()]);
  assert.deepEqual([fake.state.toasts, fake.posts.length], [["offers:12:3"], 1]);
});

test("more than 3 offers give one notification that says how many and opens To review; 3 give one each", async () => {
  const fake = await env({ offers: [1, 2, 3, 4].map((id) => OFFER(id)) });
  await fake.minute();
  assert.deepEqual(fake.texts(), ["4 bonnes offres trouvées | Clique pour les voir dans applAI."]);
  assert.deepEqual(fake.posts, [["/api/browser/notifications/shown", { offer_ids: [1, 2, 3, 4] }]]);
  await fake.click("offers:1,2,3,4:3");
  assert.deepEqual([fake.urls(), fake.accepts(), fake.shown.size], [[[`${APPLAI}/`, true, 3]], 0, 0]);

  fake.state.offers = [5, 6, 7].map((id) => OFFER(id));
  await fake.minute();
  assert.equal(fake.shown.size, 3);
});

test("« Postuler » accepts, and the tab opens in front once the form's URL is known, after a worker restart too; the others open behind", async () => {
  const fake = await postuler();
  assert.deepEqual([fake.accepts(), fake.tabs.size, fake.shown.size], [1, 0, 0]);
  await fake.minute(); // its form's URL is not known yet
  assert.deepEqual([fake.tabs.size, fake.shown.size], [0, 0]);

  await fake.start();
  fake.state.asked = [ASKED(41), ASKED(42)];
  await fake.minute();
  assert.deepEqual([fake.urls().sort(), fake.focused], [[[FORM(41), false, 3], [FORM(42), true, 3]], [[3, true]]]);
  await fake.minute(); // brought to the front once: the candidate may be elsewhere since
  assert.deepEqual([fake.focused.length, fake.session], [1, {}]);
  assert.deepEqual(fake.posts.map(([path]) => path), [ // nothing that sends, authorizes or decides more
    "/api/browser/notifications/shown", "/api/browser/notifications/12/accept", "/api/browser/code-fills/42/tab", "/api/browser/code-fills/41/tab",
  ]);
});

test("« Postuler » clicked twice: one application, one tab, brought to the front again", async () => {
  const fake = await env({ asked: [ASKED(42)] });
  await Promise.all([fake.click("offers:12:3", POSTULER), fake.click("offers:12:3", POSTULER)]);
  assert.deepEqual(fake.urls(), [[FORM(42), true, 3]]);

  [...fake.tabs.values()][0].active = false; // the candidate went to another tab
  await fake.click("offers:12:3", POSTULER);
  assert.deepEqual([fake.urls(), fake.focused.at(-1), fake.session], [[[FORM(42), true, 3]], [3, true], {}]);
});

test("« Postuler » after « Intéressé »: its tab, still loading or locked since, comes to the front in its window, no other opens", async () => {
  let load;
  const fake = await env({ asked: [ASKED(42)], loading: new Promise((resolve) => { load = resolve; }) });
  openAskedTabs(); // the wake of applAI's page
  await fake.settle();
  await fake.click("offers:12:3", POSTULER);
  assert.deepEqual(fake.urls(), [[FORM(42), false, 3]]);
  load();
  await fake.settle();
  assert.deepEqual([fake.urls(), fake.focused], [[[FORM(42), true, 3]], [[3, true]]]);

  const locked = await env({ windows: [3, 4] });
  locked.tabs.set(7, { id: 7, url: FORM(42), windowId: 4, active: false }).set(8, { id: 8, url: FORM(43), windowId: 3, active: false });
  lastLocks.tabs = { 7: { applicationId: 42, reads: true, copilot: true }, 8: { applicationId: 43, reads: true, copilot: true } };
  await locked.click("offers:12:3", POSTULER);
  assert.deepEqual([locked.urls(), locked.focused], [[[FORM(42), true, 4], [FORM(43), false, 3]], [[4, true]]]);
});

test("the form_reader's tab is not the application's: not brought to the front, and the 2 min notification still says so", async () => {
  mock.timers.enable({ apis: ["Date"] });
  try {
    const fake = await env();
    fake.tabs.set(7, { id: 7, url: FORM(42), windowId: 3, active: false });
    lastLocks.tabs = { 7: { applicationId: 42, reads: false } }; // no CV source: applAI asks for no tab
    await fake.click("offers:12:3", POSTULER);
    mock.timers.tick(120_000);
    await fake.minute();
    assert.deepEqual([fake.focused, fake.tabs.get(7).active, fake.state.toasts], [[], false, ["tab:42"]]);
  } finally { mock.timers.reset(); }
});

test("a copilot tab whose lock failed or was lifted, still open, comes to the front after a worker restart; one locked since goes first", async () => {
  const LOCK = (application_id, tab_id, copilot = true) => ({ application_id, tab_id, set: true, copilot });
  for (const lock of ["failed", "lifted"]) {
    const fake = await env({ locks: [LOCK(42, 7), LOCK(43, 8), LOCK(42, 9, false)], lock }); // 9: the form_reader's
    for (const id of [6, 7, 8, 9]) fake.tabs.set(id, { id, url: FORM(id), windowId: 3, active: false, groupId: -1 });
    const front = async () => {
      await fake.start();
      for (const tab of fake.tabs.values()) tab.active = false;
      await fake.click("offers:12:3", POSTULER);
      return [...fake.tabs.values()].filter(({ active }) => active).map(({ id }) => id);
    };
    await syncLocks();
    fake.state.locks = [];
    for (const _ of [1, 2]) await syncLocks(); // kept from one sync to the next
    assert.deepEqual(Object.values(lastLocks.tabs).map(({ copilot }) => copilot), [undefined, undefined, undefined]); // code types in none
    assert.deepEqual([await front(), fake.session], [[7], {}], lock);

    fake.state.locks = [LOCK(42, 6)]; // « Remplir avec applAI » in another tab
    await syncLocks();
    assert.deepEqual(await front(), [6], lock);
  }
});

test("no Chrome window open: « Voir l'offre » and « Postuler » open one", async () => {
  const card = await env({ windows: [] });
  await card.click("offers:12:", VOIR);
  assert.deepEqual([card.urls(), card.focused], [[[`${APPLAI}/?offer=12`, true, 9]], [[9, true]]]);

  const form = await env({ windows: [], asked: [ASKED(42)] });
  await form.click("offers:12:", POSTULER);
  assert.deepEqual([form.urls(), form.focused], [[[FORM(42), true, 9]], [[9, true]]]);
});

test("a tab applAI did not take is closed, never shown in front; the next round's is", async () => {
  const fake = await postuler({ asked: [ASKED(42)], tabStatus: 503 });
  assert.deepEqual([fake.tabs.size, fake.focused], [0, []]);
  fake.state.tabStatus = 202;
  await fake.minute();
  assert.deepEqual([fake.urls(), fake.focused], [[[FORM(42), true, 3]], [[3, true]]]);
});

test("the window closed since the notification: the tab opens in front in another one", async () => {
  const fake = await env({ asked: [ASKED(42)], windows: [4] });
  await fake.click("offers:12:3", POSTULER);
  assert.deepEqual([fake.urls(), fake.focused], [[[FORM(42), true, 4]], [[4, true]]]);
  await fake.click("offers:12:3", VOIR);
  assert.deepEqual(fake.urls()[1], [`${APPLAI}/?offer=12`, true, 4]);
});

test("no tab 2 min after « Postuler »: a notification says why, once, and opens applAI; the tab still opens in front later", async () => {
  mock.timers.enable({ apis: ["Date"] });
  try {
    const cases = [
      [{}, "Formulaire pas encore trouvé | Data engineer, Pivoine Analytics : ouvre applAI pour suivre la candidature."],
      [{ asked: [ASKED(42)], tabStatus: 503 }, "Formulaire pas encore ouvert | Data engineer, Pivoine Analytics : son onglet ne s'ouvre pas, l'extension réessaie chaque minute."],
      [{ review: { ...REVIEW, copilot_tab_closed: true } }, "Aucun onglet ouvert | Data engineer, Pivoine Analytics : ouvre applAI pour suivre la candidature."],
      [{ review: { ...REVIEW, form_url: FORM(42) } }, "Aucun onglet ouvert | Data engineer, Pivoine Analytics : ouvre applAI pour suivre la candidature."],
      [{ review: { ...REVIEW, state: "drafted" } }, "Aucun onglet ouvert | Data engineer, Pivoine Analytics : ouvre applAI pour suivre la candidature."],
      [{ review: 500 }, "applAI a répondu 500 | L'offre est acceptée, mais aucun onglet ne s'est ouvert."],
      [{ fails: /code-fills|review/ }, "applAI ne répond pas | L'offre est acceptée, mais aucun onglet ne s'est ouvert : relance applAI."],
    ];
    for (const [state, text] of cases) {
      const fake = await postuler(state);
      mock.timers.tick(119_999);
      await fake.minute();
      assert.deepEqual(fake.texts(), [], text);
      mock.timers.tick(1);
      await fake.minute();
      await fake.minute();
      assert.deepEqual([fake.texts(), fake.state.toasts], [[text], ["offers:12:3", "tab:42"]]);
      await fake.click("tab:42");
      assert.deepEqual([fake.urls(), fake.shown.size], [[[`${APPLAI}/`, true, 3]], 0]);
    }

    const late = await postuler();
    mock.timers.tick(120_000);
    await late.minute();
    late.state.asked = [ASKED(42)];
    await late.minute();
    assert.deepEqual([late.urls(), late.texts()], [[[FORM(42), true, 3]], []]); // and it is no longer said missing
  } finally { mock.timers.reset(); }
});

test("an application that ended, or whose offer the site closed, is said so at once, and once", async () => {
  const cases = [
    [{ state: "sent" }, "Candidature déjà envoyée"], [{ state: "refused" }, "Candidature déjà refusée par l'entreprise"],
    [{ state: "dropped" }, "Candidature déjà abandonnée"], [{ offer_closed: true }, "Offre fermée par le site"],
  ];
  for (const [review, title] of cases) {
    const fake = await postuler({ review: { ...REVIEW, ...review } });
    await fake.minute();
    assert.deepEqual([fake.texts(), fake.state.toasts.length, fake.session], [[`${title} | Data engineer, Pivoine Analytics : aucun onglet ne s'ouvre.`], 2, {}]);
  }
});

test("the side panel opens in the click, in its window; when Chrome refuses, the tab still opens", async () => {
  for (const noGesture of [false, true]) {
    const fake = await env({ asked: [ASKED(42)], noGesture });
    const clicked = fake.click("offers:12:3", POSTULER);
    assert.deepEqual(fake.panel, [["open", 3]]); // no await before: Chrome still takes the click
    await clicked;
    assert.deepEqual([fake.urls(), fake.panel.length], [[[FORM(42), true, 3]], 1]);
  }
});

test("« Voir l'offre », or a click on the notification itself, opens the offer's card in front and accepts nothing", async () => {
  for (const button of [VOIR, undefined]) {
    const fake = await env({ offers: [OFFER(12)] });
    await fake.minute();
    await fake.click("offers:12:3", button);
    assert.deepEqual([fake.urls(), fake.focused, fake.shown.size], [[[`${APPLAI}/?offer=12`, true, 3]], [[3, true]], 0]);
    assert.deepEqual([fake.accepts(), fake.panel, fake.session], [0, [], {}]);
  }
});

test("refused by applAI: nothing stays open, and a notification says which, that opens the offer's card", async () => {
  const cases = [
    [404, "offer_unknown", "Offre introuvable | applAI ne connaît pas cette offre. Aucune candidature créée."],
    [409, "offer_declined", "Offre déjà déclinée | Tu as décliné cette offre dans applAI. Aucune candidature créée."],
    [409, "offer_closed", "Offre fermée | Le site a fermé cette offre. Aucune candidature créée."],
    [409, "company_full", "Plus de place chez cette entreprise | Ta limite de candidatures y est atteinte. Aucune candidature créée."],
    [403, "demo", "applAI est en démo | La démo n'accepte aucune offre. Aucune candidature créée."],
  ];
  for (const [status, detail, text] of cases) {
    const fake = await postuler({ asked: [], accept: () => Response.json({ detail }, { status }) });
    await fake.minute();
    assert.deepEqual([fake.texts(), fake.tabs.size, fake.session], [[text], 0, {}]);
    assert.deepEqual([fake.panel, fake.shown.get("offers:12:3").buttons], [[["open", 3], ["close", 3]], undefined]);
    await fake.click("offers:12:3");
    assert.deepEqual(fake.urls(), [[`${APPLAI}/?offer=12`, true, 3]]);
  }
});

test("applAI stopped, or an error it does not name: nothing opens, « Postuler » is offered again, and works once it is back", async () => {
  const error = () => Response.json({ detail: "company_limits.yaml: max must be 1 or more" }, { status: 500 });
  for (const [broken, text] of [
    [{ fails: /accept/ }, "applAI ne répond pas | Relance-le, puis clique de nouveau sur « Postuler »."],
    [{ accept: error }, "applAI a répondu 500 | « Postuler » n'a pas abouti : ouvre applAI, ou réessaie."],
  ]) {
    const fake = await postuler({ ...broken, panels: [3] });
    assert.deepEqual([fake.texts(), fake.tabs.size, fake.session], [[text], 0, {}]);
    assert.deepEqual(fake.panel, [["open", 3]]); // open before the click: left open

    Object.assign(fake.state, { fails: null, accept: () => Response.json({ application_id: 42 }), asked: [ASKED(42)] });
    await fake.click("offers:12:3", POSTULER);
    assert.deepEqual([fake.urls(), fake.shown.size], [[[FORM(42), true, 3]], 0]);
  }
});

// Before the tests in English: this worker has read no other language yet.
test("Chrome's storage fails when the language is read: the notification shows in French, its offers marked shown", async () => {
  const fake = await env({ offers: [OFFER(12)], language: "en", unreadable: true });
  await fake.minute();
  assert.deepEqual(fake.texts(), ["Data engineer 12 | Pivoine Analytics · 82/100"]);
  assert.deepEqual(fake.shown.get("offers:12:3").buttons, [{ title: "Postuler" }, { title: "Voir l'offre" }]);
  assert.deepEqual(fake.posts, [["/api/browser/notifications/shown", { offer_ids: [12] }]]);
});

test("in English, chosen since the worker started: one offer, one applied to or started already, and several", async () => {
  const earlier_application = { company: "Brightlake", title: "Data analyst", status: "sent", count: 1 };
  const started_application = "Data engineer (Lyon)";
  const fake = await env({ offers: [OFFER(12), OFFER(13, { earlier_application }), OFFER(14, { started_application })] });
  fake.state.language = "en";
  await fake.minute();
  assert.deepEqual([...fake.shown.values()].map(({ title, message, buttons }) => [title, message, buttons.map((b) => b.title)]), [
    ["Data engineer 12", "Pivoine Analytics · 82/100", ["Apply", "See the offer"]],
    ["Data engineer 13", "Pivoine Analytics · 82/100\nAlready applied at Brightlake: Data analyst", ["Apply", "See the offer"]],
    ["Data engineer 14", `Pivoine Analytics · 82/100\nAlready started in applAI: ${started_application}`, ["Apply", "See the offer"]],
  ]);

  fake.state.offers = [1, 2, 3, 4].map((id) => OFFER(id));
  fake.shown.clear();
  await fake.minute();
  assert.deepEqual(fake.texts(), ["4 good offers found | Click to see them in applAI."]);
});

test("in English: each refusal of « Apply », applAI's error and applAI stopped", async () => {
  const refused = (detail, status = 409) => ({ accept: () => Response.json({ detail }, { status }) });
  const cases = [
    [refused("offer_unknown", 404), "Offer not found | applAI does not know this offer. No application created."],
    [refused("offer_declined"), "Offer already declined | You declined this offer in applAI. No application created."],
    [refused("offer_closed"), "Offer closed | The site closed this offer. No application created."],
    [refused("company_full"), "No room left at this company | Your limit of applications there is reached. No application created."],
    [refused("demo", 403), "applAI is in demo | The demo accepts no offer. No application created."],
    [refused("company_limits.yaml: max must be 1 or more", 500), "applAI answered 500 | “Apply” did not go through: open applAI, or try again."],
    [{ fails: /accept/ }, "applAI is not answering | Restart it, then click “Apply” again."],
  ];
  for (const [broken, text] of cases) {
    const fake = await postuler({ language: "en", ...broken });
    assert.deepEqual(fake.texts(), [text]);
    for (const { title } of fake.shown.get("offers:12:3").buttons ?? []) assert.ok(["Apply", "See the offer"].includes(title), title);
  }
});

test("in English: each reason why no tab opened", async () => {
  mock.timers.enable({ apis: ["Date"] });
  try {
    const at = "Data engineer, Pivoine Analytics";
    const follow = `${at}: open applAI to follow the application.`, never = `${at}: no tab will open.`;
    const cases = [
      [{}, `Form not found yet | ${follow}`],
      [{ asked: [ASKED(42)], tabStatus: 503 }, `Form not open yet | ${at}: its tab does not open, the extension tries again every minute.`],
      [{ review: { ...REVIEW, state: "drafted" } }, `No tab open | ${follow}`],
      [{ review: 500 }, "applAI answered 500 | The offer is accepted, but no tab opened."],
      [{ fails: /code-fills|review/ }, "applAI is not answering | The offer is accepted, but no tab opened: restart applAI."],
      [{ review: { ...REVIEW, state: "sent" } }, `Application already sent | ${never}`],
      [{ review: { ...REVIEW, state: "refused" } }, `Application already refused by the company | ${never}`],
      [{ review: { ...REVIEW, state: "dropped" } }, `Application already dropped | ${never}`],
      [{ review: { ...REVIEW, offer_closed: true } }, `Offer closed by the site | ${never}`],
    ];
    for (const [state, text] of cases) {
      const fake = await postuler({ language: "en", ...state });
      mock.timers.tick(120_000);
      await fake.minute();
      assert.deepEqual(fake.texts(), [text]);
    }
  } finally { mock.timers.reset(); }
});
