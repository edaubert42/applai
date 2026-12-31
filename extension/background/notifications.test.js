// The notifications of the good offers just found and their « Postuler » (#1421), and the tabs of resumed
// applications (#1539), through the worker's real listeners, with applAI's answers and Chrome faked; run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { READ } from "../background.js";
import { openAskedTabs } from "../code_fill.js";
import manifest from "../manifest.json" with { type: "json" };
import { APPLAI } from "./connection.js";
import { lastLocks, syncLocks } from "./send_lock.js";

const OFFER = (id, more = {}) => ({ id, title: `Data engineer ${id}`, company: "Pivoine Analytics", score: 82, earlier_application: null, ...more });
const FORM = (id) => `https://jobs.lever.co/pivoine-analytics/${id}/apply`;
const PAGE = (id) => `https://www.linkedin.com/jobs/view/${id}`; // the offer's, by its application's id
const ASKED = (id) => ({ application_id: id, url: FORM(id) });
const REVIEW = { state: "created", title: "Data engineer", company: "Pivoine Analytics", form_url: null, offer_closed: false, copilot_tab_closed: false };
const [POSTULER, VOIR] = [0, 1];
let started = 0, tabIds = 100;

// applAI (state: what it lists and answers; down: stopped) and a Chrome with window 3 in front. start()
// is the worker starting, afresh each time; minute() the alarm, as the worker's modules hear it; click()
// a click on a notification, on its button or, with none, on itself.
async function env(state = {}) {
  state = { offers: [], asked: [], review: REVIEW, accept: (id) => Response.json({ application_id: id + 30, offer_url: PAGE(id + 30) }), tabStatus: 202, windows: [3], panels: [], ...state };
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
    if (path.startsWith("/api/browser/copilot?")) { // the application of the offer at a URL
      const at = new URL(url).searchParams.get("url").match(/jobs\/view\/(?:[a-z-]+-)?(\d+)/)?.[1];
      state.answering?.();
      if (state.copilot) return new Response(null, { status: state.copilot });
      return at ? Response.json({ application_id: Number(at), offer: { title: "Data engineer", company: "Pivoine Analytics" } }) : Response.json({ detail: "Aucune" }, { status: 404 });
    }
    if (path === "/api/browser/locks") return Response.json(state.locks ?? []);
    if (/locks\/\d+$/.test(path)) return Response.json({ status: state.lock });
    if (last === "tab") {
      state.posting?.();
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
      get: async (id) => (tabs.get(id)?.url.endsWith("/apply") && await state.loading, tabs.has(id) ?{ ...tabs.get(id) } : Promise.reject(new Error(`No tab with id: ${id}.`))),
      update: async (id, changes) => { Object.assign(tabs.get(id), changes.url ? { pendingUrl: undefined } : {}, changes); if (changes.url) state.moved?.(); },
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
    fronts: () => Object.keys(session).filter((key) => key.startsWith("front:")),
    tabsPosted: () => posts.filter(([path]) => path.endsWith("/tab")).map(([path, { tab_id }]) => [path.match(/\d+/)[0], tab_id]),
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

test("« Postuler » accepts, and the offer's page opens at once in front; once the form's URL is known, after a worker restart too, the same tab goes to it, in front again; the others open behind", async () => {
  const fake = await postuler();
  assert.deepEqual([fake.accepts(), fake.urls(), fake.focused, fake.shown.size], [1, [[PAGE(42), true, 3]], [[3, true]], 0]);
  await fake.minute(); // its form's URL is not known yet
  assert.deepEqual([fake.urls(), fake.focused.length, fake.shown.size], [[[PAGE(42), true, 3]], 1, 0]);

  const [[id, tab]] = fake.tabs;
  tab.active = false; // the candidate went to another tab
  await fake.start();
  fake.state.asked = [ASKED(41), ASKED(42)];
  await fake.minute();
  assert.deepEqual([fake.urls().sort(), fake.focused.length], [[[FORM(41), false, 3], [FORM(42), true, 3]], 2]);
  assert.equal(fake.tabs.get(id).url, FORM(42));
  assert.deepEqual(fake.tabsPosted(), [["42", id], ["41", id + 1]]);
  const offer = { title: "Data engineer", company: "Pivoine Analytics" }; // kept for the panel, which finds the application by it
  assert.deepEqual(fake.session, { [`copilot-tab:${id}`]: { url: PAGE(42), card: offer, ...offer } });
  await fake.minute(); // brought to the front once: the candidate may be elsewhere since
  assert.equal(fake.focused.length, 2);
  assert.deepEqual(fake.posts.map(([path]) => path), [ // nothing that sends, authorizes or decides more
    "/api/browser/notifications/shown", "/api/browser/notifications/12/accept", "/api/browser/code-fills/42/tab", "/api/browser/code-fills/41/tab",
  ]);
});

test("« Postuler » clicked twice, at once or later: one application, one tab, brought to the front again, on the offer's page then on its form", async () => {
  const page = await env();
  await Promise.all([page.click("offers:12:3", POSTULER), page.click("offers:12:3", POSTULER)]);
  assert.deepEqual(page.urls(), [[PAGE(42), true, 3]]);
  [...page.tabs.values()][0].active = false;
  await page.click("offers:12:3", POSTULER);
  assert.deepEqual([page.urls(), page.fronts()], [[[PAGE(42), true, 3]], ["front:42"]]);

  const fake = await env({ asked: [ASKED(42)] });
  await Promise.all([fake.click("offers:12:3", POSTULER), fake.click("offers:12:3", POSTULER)]);
  assert.deepEqual(fake.urls(), [[FORM(42), true, 3]]);

  [...fake.tabs.values()][0].active = false; // the candidate went to another tab
  await fake.click("offers:12:3", POSTULER);
  assert.deepEqual([fake.urls(), fake.focused.at(-1), fake.fronts()], [[[FORM(42), true, 3]], [3, true], []]);
});

test("the offer's tab closed, or gone to another page, another offer of the site included: left alone, the form opens in a new tab in front; a click before that opens the offer again", async () => {
  const OTHER = [PAGE(77), "https://www.linkedin.com/feed/", null];
  for (const [url, again] of OTHER.flatMap((page) => [[page, false], [page, true]])) {
    const fake = await postuler(), [[id, tab]] = fake.tabs;
    if (url) Object.assign(tab, { url, active: false });
    else fake.tabs.delete(id);
    const left = url ? [[url, false, 3]] : [];
    if (again) {
      await fake.click("offers:12:3", POSTULER);
      assert.deepEqual(fake.urls(), [...left, [PAGE(42), true, 3]]);
    }
    fake.state.asked = [ASKED(42)];
    await fake.minute();
    assert.deepEqual([fake.urls(), fake.fronts()], [[...left, [FORM(42), true, 3]], []]);
    assert.deepEqual(fake.tabsPosted().map(([, tabId]) => tabId === id), [false]);
  }
});

test("the offer's tab on its way to another page, not shown yet, is left alone; on its way to the offer, it is the offer's", async () => {
  for (const [url, pendingUrl, left] of [[PAGE(42), "https://www.linkedin.com/feed/", true], ["", PAGE(42), false]]) {
    const fake = await postuler(), [[id, tab]] = fake.tabs;
    Object.assign(tab, { url, pendingUrl });
    fake.state.asked = [ASKED(42)];
    await fake.minute();
    assert.deepEqual(fake.tabsPosted().map(([, tabId]) => tabId === id), [!left]);
    assert.equal(fake.tabs.get(id).url, left ? url : FORM(42));
  }
});

test("applAI does not say whether the tab still shows the offer: nothing opens nor moves, even clicked again, and the next round takes it to the form", async () => {
  for (const [broken, mended] of [[{ copilot: 500 }, { copilot: null }], [{ fails: /copilot\?/ }, { fails: null }]]) {
    const fake = await postuler();
    Object.assign(fake.state, { asked: [ASKED(42)], ...broken });
    await fake.minute();
    await fake.click("offers:12:3", POSTULER);
    assert.deepEqual([fake.urls(), fake.tabsPosted()], [[[PAGE(42), true, 3]], []]);
    Object.assign(fake.state, mended);
    await fake.minute();
    assert.deepEqual([fake.urls(), fake.fronts()], [[[FORM(42), true, 3]], []]);
  }
});

test("the offer's tab closed as it goes to the form: nothing is posted, and the next round opens the form in a new tab", async () => {
  const fake = await postuler(), [[id]] = fake.tabs;
  Object.assign(fake.state, { asked: [ASKED(42)], moved: () => fake.tabs.delete(id) });
  await fake.minute();
  assert.deepEqual([fake.urls(), fake.tabsPosted()], [[], []]);
  fake.state.moved = null;
  await fake.minute();
  assert.deepEqual([fake.urls(), fake.tabsPosted().length], [[[FORM(42), true, 3]], 1]);
});

test("the offer's tab is posted only once its form loaded: a slow form keeps its whole draw wait", async () => {
  let load;
  const fake = await postuler({ loading: new Promise((resolve) => { load = resolve; }) }), [[id, tab]] = fake.tabs;
  fake.state.asked = [ASKED(42)];
  await fake.minute();
  assert.deepEqual([tab.url, fake.tabsPosted()], [FORM(42), []]);
  load();
  await fake.settle();
  assert.deepEqual(fake.tabsPosted(), [["42", id]]);
});

test("a page the candidate opens while applAI answers, the form loads or the tab is refused is not replaced nor posted: another offer or another site's, for a form on the offer's own site (Easy Apply) too", async () => {
  const OPENED = [PAGE(77), "https://fr.linkedin.com/jobs/view/77", "https://www.example.org/"];
  const forms = [FORM(42), PAGE(42)].flatMap((url) => OPENED.map((page) => [url, page]));
  for (const [when, more] of [["answering", {}], ["moved", {}], ["posting", { tabStatus: 409 }]]) {
    for (const [url, page] of forms) {
      const fake = await postuler(), [[id, tab]] = fake.tabs;
      tab.url = "https://fr.linkedin.com/jobs/view/42"; // where LinkedIn may take the offer's page
      Object.assign(fake.state, { asked: [{ application_id: 42, url }], ...more, [when]: () => { fake.state[when] = null; tab.url = page; } });
      await fake.minute();
      assert.deepEqual([tab.url, fake.tabsPosted().length, fake.session[`copilot-tab:${id}`]], [page, when === "posting" ? 1 : 0, undefined], `${when}: ${url}`);
    }
  }
});

test("a form that redirects is posted in the offer's tab; not loaded in time, that tab goes back to the offer, and the next round opens no second one", async () => {
  const ATS = "https://pivoine.wd3.myworkdayjobs.com", OWN = `${ATS}/jobs/view/42`; // an offer read on its own ATS
  const redirects = [
    [FORM(42), `${FORM(42)}?step=1`], [PAGE(42), `${PAGE(42)}/?trk=apply`],
    ["https://boards.greenhouse.io/pivoine/jobs/42", "https://job-boards.greenhouse.io/pivoine/jobs/42?gh_src=a"],
    [`${OWN}/apply/applyManually`, `${ATS}/login?redirect=${encodeURIComponent("/jobs/view/42/apply/applyManually")}`, OWN],
    // « www. » added or dropped, a locale added first, on a sign-in's way back too
    ["https://brindille.example.org/jobs/42", "https://www.brindille.example.org/jobs/42"], ["https://www.example.org/jobs/42", "https://example.org/jobs/42"],
    [`${OWN}/apply`, `${ATS}/fr/jobs/view/42/apply`, OWN],
    [`${OWN}/apply`, `${ATS}/en-US/login?redirect=${encodeURIComponent("/en-US/jobs/view/42/apply")}`, OWN],
    // an accented path, encoded once more by the site or not, and a sign-in on another host that names the form's
    [`${OWN}/Ing%C3%A9nieur_R42`, `${ATS}/login?redirect=${encodeURIComponent("/jobs/view/42/Ing%C3%A9nieur_R42")}`, OWN],
    [`${OWN}/Ing%C3%A9nieur_R42`, `${ATS}/login?redirect=${encodeURIComponent("/jobs/view/42/Ingénieur_R42")}`, OWN],
    [`${OWN}/apply`, `https://login.myworkdayjobs.com/?next=${encodeURIComponent(`${OWN}/apply`)}`, OWN],
  ];
  for (const [url, landed, page = PAGE(42)] of redirects) {
    for (const slow of [false, true]) {
      const fake = await postuler({ accept: () => Response.json({ application_id: 42, offer_url: page }) }), [[id, tab]] = fake.tabs;
      const moved = () => { fake.state.moved = null; Object.assign(tab, { url: landed, status: slow ? "loading" : "complete" }); };
      Object.assign(fake.state, { asked: [{ application_id: 42, url }], moved });
      await openAskedTabs(fetch, chrome, async () => {}); // the 30 s a form has to load pass at once
      assert.deepEqual([tab.url, fake.tabsPosted().length], slow ? [page, 0] : [landed, 1]);
      tab.status = "complete";
      await fake.minute();
      assert.deepEqual([fake.tabs.size, fake.tabsPosted()], [1, [["42", id]]]);
    }
  }
});

test("a page that only looks like the form's redirect is not posted nor replaced: another offer, linking back to this one or not, another company of the same ATS, another site", async () => {
  const GREENHOUSE = "https://boards.greenhouse.io/pivoine/jobs/42", RECRUITEE = "https://pivoine.recruitee.com/o/data-engineer";
  const lookalikes = [
    ...["https://job-boards.greenhouse.io/pivoine/jobs/421", "https://www.example.org/pivoine/jobs/42", "https://my.greenhouse.io/login?redirect=%2Fpivoine%2Fjobs%2F77", "https://my.greenhouse.io/100%",
      "https://job-boards.greenhouse.io/glycine/jobs/77?back=/pivoine/jobs/42"].map((page) => [GREENHOUSE, page]),
    ...["https://glycine.recruitee.com/o/data-engineer", "https://glycine.recruitee.com/login?redirect=%2Fo%2Fdata-engineer"].map((page) => [RECRUITEE, page]),
    ...["https://www.linkedin.com/jobs/view/77?back=/jobs/view/42", "https://www.linkedin.com/jobs/view/sso-engineer-77?back=/jobs/view/42"].map((page) => [PAGE(42), page]),
  ];
  for (const [form, page] of lookalikes) {
    for (const refused of [false, true]) { // opened as the form loads, or as applAI refuses the tab
      const fake = await postuler(), [[, tab]] = fake.tabs, when = refused ? "posting" : "moved";
      Object.assign(fake.state, { asked: [{ application_id: 42, url: form }], ...(refused && { tabStatus: 409 }), [when]: () => { fake.state[when] = null; tab.url = page; } });
      await fake.minute();
      assert.deepEqual([tab.url, fake.tabsPosted().length], [page, refused ? 1 : 0], page);
    }
  }
});

test("Easy Apply, redirected: applAI does not say whether the page is still the offer's, or the candidate leaves as it answers: not posted, and the next round takes the tab only if it is", async () => {
  for (const left of [false, true]) {
    const fake = await postuler(), [[id, tab]] = fake.tabs;
    const answering = () => { if (left) tab.url = PAGE(77); else fake.state.copilot = 500; };
    const moved = () => { tab.url = "https://www.linkedin.com/jobs/view/data-engineer-42/"; Object.assign(fake.state, { moved: null, answering }); };
    Object.assign(fake.state, { asked: [{ application_id: 42, url: PAGE(42) }], moved });
    await fake.minute();
    assert.deepEqual([fake.tabs.size, fake.tabsPosted()], [1, []]);
    Object.assign(fake.state, { answering: null, copilot: null });
    await fake.minute();
    assert.deepEqual([fake.tabs.size, fake.tabsPosted().map(([, tabId]) => tabId === id)], left ? [2, [false]] : [1, [true]]);
  }
});

test("an application copilot, the candidate or its end keeps from opening the offer: no page opens, as an older applAI that gives none", async () => {
  for (const offer_url of [null, undefined, "javascript:alert(1)"]) {
    const fake = await postuler({ accept: () => Response.json({ application_id: 42, offer_url }) });
    assert.deepEqual([fake.tabs.size, fake.fronts()], [0, ["front:42"]]);
  }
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

test("« Postuler » while the round loads another application's tab: the offer's page opens at once, and that round's form goes in it", async () => {
  let load;
  const fake = await env({ asked: [ASKED(41), ASKED(42)], loading: new Promise((resolve) => { load = resolve; }) });
  openAskedTabs(); // « Intéressé » asked for both
  await fake.settle();
  await fake.click("offers:12:3", POSTULER);
  assert.deepEqual(fake.urls(), [[FORM(41), false, 3], [PAGE(42), true, 3]]);
  load();
  await fake.settle();
  assert.deepEqual([fake.urls(), fake.fronts()], [[[FORM(41), false, 3], [FORM(42), true, 3]], []]);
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
    assert.deepEqual([fake.focused.length, fake.tabs.get(7).active, fake.state.toasts], [1, false, ["tab:42"]]); // the offer's page alone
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
    for (let sync = 0; sync < 2; sync++) await syncLocks(); // kept from one sync to the next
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
  assert.deepEqual([form.urls(), form.focused.at(-1)], [[[FORM(42), true, 9]], [9, true]]);
});

test("applAI refuses the offer's tab, or does not answer: it stays on the offer, and the next round takes it to the form", async () => {
  for (const [broken, mended] of [[{ tabStatus: 503 }, { tabStatus: 202 }], [{ tabStatus: 409 }, { tabStatus: 202 }], [{ fails: /\/tab$/ }, { fails: null }]]) {
    const fake = await postuler({ asked: [ASKED(42)], ...broken }), [[id]] = fake.tabs;
    assert.deepEqual([fake.urls(), fake.fronts()], [[[PAGE(42), true, 3]], ["front:42"]]);
    Object.assign(fake.state, mended);
    await fake.minute();
    assert.deepEqual([fake.urls(), fake.tabs.has(id), fake.fronts()], [[[FORM(42), true, 3]], true, []]);
  }
});

test("a new tab applAI did not take is closed, never shown in front; the next round's is", async () => {
  const fake = await postuler();
  fake.tabs.clear(); // the candidate closed the offer's
  Object.assign(fake.state, { asked: [ASKED(42)], tabStatus: 503 });
  await fake.minute();
  assert.deepEqual([fake.tabs.size, fake.focused.length], [0, 1]);
  fake.state.tabStatus = 202;
  await fake.minute();
  assert.deepEqual([fake.urls(), fake.focused.length], [[[FORM(42), true, 3]], 2]);
});

test("the window closed since the notification: the tab opens in front in another one", async () => {
  const fake = await env({ asked: [ASKED(42)], windows: [4] });
  await fake.click("offers:12:3", POSTULER);
  assert.deepEqual([fake.urls(), fake.focused.at(-1)], [[[FORM(42), true, 4]], [4, true]]);
  await fake.click("offers:12:3", VOIR);
  assert.deepEqual(fake.urls()[1], [`${APPLAI}/?offer=12`, true, 4]);
});

test("no tab 2 min after « Postuler »: a notification says why, once, and opens applAI; the tab still opens in front later", async () => {
  mock.timers.enable({ apis: ["Date"] });
  try {
    const cases = [
      [{}, "Formulaire pas encore trouvé | Data engineer, Pivoine Analytics : ouvre applAI pour suivre la candidature."],
      [{ asked: [ASKED(42)], tabStatus: 503 }, "Formulaire pas encore ouvert | Data engineer, Pivoine Analytics : son formulaire ne s'ouvre pas, l'extension réessaie chaque minute."],
      [{ review: { ...REVIEW, copilot_tab_closed: true } }, "Formulaire non ouvert | Data engineer, Pivoine Analytics : ouvre applAI pour suivre la candidature."],
      [{ review: { ...REVIEW, form_url: FORM(42) } }, "Formulaire non ouvert | Data engineer, Pivoine Analytics : ouvre applAI pour suivre la candidature."],
      [{ review: { ...REVIEW, state: "drafted" } }, "Formulaire non ouvert | Data engineer, Pivoine Analytics : ouvre applAI pour suivre la candidature."],
      [{ review: 500 }, "applAI a répondu 500 | L'offre est acceptée, mais son formulaire ne s'est pas ouvert."],
      [{ fails: /code-fills|review/ }, "applAI ne répond pas | L'offre est acceptée, mais son formulaire ne s'est pas ouvert : relance applAI."],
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
      assert.deepEqual([fake.urls(), fake.shown.size], [[[PAGE(42), true, 3], [`${APPLAI}/`, true, 3]], 0]);
    }

    const late = await postuler();
    mock.timers.tick(120_000);
    await late.minute();
    late.state.asked = [ASKED(42)];
    await late.minute(); // told, and still in the offer's tab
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
    assert.deepEqual([fake.texts(), fake.state.toasts.length, fake.session], [[`${title} | Data engineer, Pivoine Analytics : aucun formulaire ne s'ouvre.`], 2, {}]);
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

    Object.assign(fake.state, { fails: null, accept: () => Response.json({ application_id: 42, offer_url: PAGE(42) }), asked: [ASKED(42)] });
    await fake.click("offers:12:3", POSTULER);
    assert.deepEqual([fake.urls(), fake.shown.size], [[[FORM(42), true, 3]], 0]);
  }
});

// The candidate resumes application 42 in applAI (#1539): applAI lists it in front, with its tab if it knows one.
const RESUMED = (more = {}, id = 42) => ({ ...ASKED(id), front: true, tab_id: null, ...more });
const RESUMED_AT = "Data engineer, Pivoine Analytics";
// Tab 7 shows its form in window 4, behind, under this lock of the extension's.
async function withTab(lock, state = {}) {
  const fake = await env({ asked: [RESUMED({ tab_id: 7 })], windows: [3, 4], ...state });
  fake.tabs.set(7, { id: 7, url: FORM(42), windowId: 4, active: false, status: "complete", groupId: -1 });
  lastLocks.tabs = lock && { 7: lock };
  return fake;
}

test("resumed, its tab open, copilot's, left by it or the form_filler's: that tab comes to the front with its window and is posted, no other opens nor moves", async () => {
  for (const lock of [{ copilot: true }, { copilot: true, reads: true }, { wasCopilot: true }, { copilot: true, working: true }, {}]) {
    const fake = await withTab({ applicationId: 42, reads: false, ...lock });
    fake.state.moved = () => assert.fail("the tab went to another page");
    await fake.minute();
    assert.deepEqual([fake.urls(), fake.focused, fake.tabsPosted()], [[[FORM(42), true, 4]], [[4, true]], [["42", 7]]]);
    await fake.minute(); // once: the candidate may be elsewhere since
    assert.deepEqual([fake.focused.length, fake.session, fake.shown.size], [1, {}, 0]);
  }
});

test("resumed, its tab closed, none known, or its number now another page's: a new one opens in front at once, in the window last used, and is posted once loaded", async () => {
  const other = { applicationId: 41, reads: false, copilot: true }, reader = { applicationId: 42, reads: false };
  for (const [lock, tab_id] of [["closed", 7], [null, 7], [other, 7], [reader, null]]) { // reader: applAI never names its tab
    let load;
    const fake = await withTab(lock === "closed" ? { applicationId: 42, copilot: true } : lock, { asked: [RESUMED({ tab_id })] });
    if (lock === "closed") fake.tabs.delete(7);
    const left = lock === "closed" ? [] : [["https://mail.example.org/", false, 4]];
    if (left.length) fake.tabs.get(7).url = "https://mail.example.org/";
    fake.state.loading = new Promise((resolve) => { load = resolve; });
    await fake.minute();
    assert.deepEqual([fake.urls(), fake.tabsPosted()], [[...left, [FORM(42), true, 3]], []]);
    load();
    await fake.settle();
    assert.deepEqual([fake.urls(), fake.focused, fake.session], [[...left, [FORM(42), true, 3]], [[3, true]], {}]);
    assert.deepEqual(fake.tabsPosted(), [["42", [...fake.tabs.keys()].at(-1)]]);
  }
});

test("listed with front: false, or by an older applAI that says nothing: opens behind; one resumed goes first", async () => {
  const fake = await env({ asked: [ASKED(40), { ...ASKED(41), front: false, tab_id: null }, RESUMED()] });
  await fake.minute();
  assert.deepEqual(fake.urls(), [[FORM(42), true, 3], [FORM(40), false, 3], [FORM(41), false, 3]]);
  assert.deepEqual([fake.focused, fake.session], [[[3, true]], {}]);
});

test("resumed, a LinkedIn offer with no link to a form: its page on LinkedIn opens in front; an address that sends to a login page is posted there", async () => {
  const LOGIN = "https://login.example.org/?next=form";
  for (const [url, landed] of [[PAGE(42), PAGE(42)], [FORM(42), LOGIN]]) {
    const fake = await env({ asked: [RESUMED({ url })] }), create = chrome.tabs.create;
    chrome.tabs.create = async (options) => { const tab = await create(options); return (Object.assign(fake.tabs.get(tab.id), { url: landed }), tab); };
    await fake.minute();
    assert.deepEqual([fake.urls(), fake.tabsPosted().length, fake.focused], [[[landed, true, 3]], 1, [[3, true]]]);
  }
});

test("resumed twice, or a wake and the minute's alarm together: one tab, one post, brought back by a later click", async () => {
  const fake = await env({ asked: [RESUMED()] });
  await Promise.all([openAskedTabs(), openAskedTabs(), fake.minute()]);
  assert.deepEqual([fake.urls(), fake.tabsPosted().length], [[[FORM(42), true, 3]], 1]);

  const [[id, tab]] = fake.tabs;
  tab.active = false;
  fake.state.asked = [RESUMED({ tab_id: id })]; // clicked again, its lock not listed yet
  await fake.minute();
  assert.deepEqual([fake.urls(), fake.tabsPosted()], [[[FORM(42), true, 3]], [["42", id], ["42", id]]]);
});

test("resumed, applAI refuses the post or does not answer: a tab opened for it is closed, the candidate's own stays, behind; the next round tries again, a new tab behind until it is posted", async () => {
  for (const [broken, mended] of [[{ tabStatus: 409 }, { tabStatus: 202 }], [{ tabStatus: 503 }, { tabStatus: 202 }], [{ fails: /\/tab$/ }, { fails: null }]]) {
    const own = await withTab({ applicationId: 42, reads: false, copilot: true }, broken);
    for (let round = 0; round < 2; round++) await own.minute();
    assert.deepEqual([own.urls(), own.focused], [[[FORM(42), false, 4]], []]);
    Object.assign(own.state, mended);
    await own.minute();
    assert.deepEqual([own.urls(), own.focused, own.fronts()], [[[FORM(42), true, 4]], [[4, true]], []]);

    const fake = await env({ asked: [RESUMED()], ...broken }), create = chrome.tabs.create, opened = [];
    chrome.tabs.create = (options) => (opened.push(options.active), create(options));
    for (let round = 0; round < 2; round++) await fake.minute();
    assert.deepEqual([fake.urls(), fake.focused, opened], [[], [], [true, false]]); // the candidate went on elsewhere
    Object.assign(fake.state, mended);
    await fake.minute();
    assert.deepEqual([fake.urls(), fake.fronts()], [[[FORM(42), true, 3]], []]);
  }
});

test("resumed, its new tab closed while it loads: nothing is posted nor opened again in the round, even after a wake; the next round opens one", async () => {
  let load;
  const fake = await env({ asked: [RESUMED()], loading: new Promise((resolve) => { load = resolve; }) });
  await fake.minute();
  openAskedTabs(); // a wake: this round lists the applications again
  fake.tabs.clear();
  load();
  await fake.settle();
  assert.deepEqual([fake.urls(), fake.tabsPosted()], [[], []]);
  await fake.minute();
  assert.deepEqual([fake.urls(), fake.tabsPosted().length], [[[FORM(42), true, 3]], 1]);
});

test("resumed after « Postuler » left on the offer's page: that tab goes to the form, no second one opens", async () => {
  const fake = await postuler(), [[id]] = fake.tabs;
  fake.state.asked = [RESUMED()];
  await fake.minute();
  assert.deepEqual([fake.urls(), fake.tabsPosted(), fake.fronts()], [[[FORM(42), true, 3]], [["42", id]], []]);
});

test("resumed, Chrome's session storage fails: the tab still comes to the front", async () => {
  for (const tab of [null, 7]) {
    const fake = await withTab({ applicationId: 42, reads: false }, { asked: [RESUMED({ tab_id: tab })] });
    const broken = async () => { throw new Error("storage"); };
    Object.assign(chrome.storage.session, { get: broken, set: broken });
    await fake.minute();
    assert.deepEqual([fake.urls().at(-1), fake.tabsPosted().length], [[FORM(42), true, tab ? 4 : 3], 1]);
  }
});

// What a notification says of a resumed application, and once: applAI's state, then its text in French and in English.
const NOT_RESUMED = [
  [{ asked: [RESUMED()], tabStatus: 503 },
    `Candidature non reprise | ${RESUMED_AT} : l'extension réessaie chaque minute, jusqu'à 10 minutes après ton clic sur « Reprendre ».`,
    `Application not resumed | ${RESUMED_AT}: the extension tries again every minute, up to 10 minutes after your click on “Resume”.`],
  [{ asked: [RESUMED()], tabStatus: 503, review: 500 },
    "applAI a répondu 500 | Une candidature n'est pas reprise : ouvre applAI, puis clique de nouveau sur « Reprendre ».",
    "applAI answered 500 | An application is not resumed: open applAI, then click “Resume” again."],
  [{ asked: [RESUMED({ url: "javascript:alert(1)" })] }, "Candidature non reprise", "Application not resumed"], // no tab opens on it
];
const NOT_LISTED = [ // no longer listed since: held back, the ask too old, or validated
  [{ fails: /code-fills|review/ },
    "applAI ne répond pas | Une candidature n'est pas reprise : relance applAI, puis clique de nouveau sur « Reprendre ».",
    "applAI is not answering | An application is not resumed: restart applAI, then click “Resume” again."],
  [{ asked: [] }, `Candidature non reprise | ${RESUMED_AT} : ouvre applAI pour suivre la candidature.`, `Application not resumed | ${RESUMED_AT}: open applAI to follow the application.`],
  [{ asked: [], review: { ...REVIEW, state: "validated" } }, `Candidature non reprise | ${RESUMED_AT} : ouvre applAI pour suivre la candidature.`, `Application not resumed | ${RESUMED_AT}: open applAI to follow the application.`],
];

async function noTab(language) {
  mock.timers.enable({ apis: ["Date"] });
  try {
    for (const [state, ...texts] of [...NOT_RESUMED, ...NOT_LISTED]) {
      const text = texts[language === "en" ? 1 : 0];
      const fake = await env({ asked: [RESUMED()], tabStatus: 503, language });
      if (state.asked?.length) Object.assign(fake.state, state);
      await fake.minute();
      await fake.start(); // Chrome stopped the worker meanwhile: the 2 minutes go on
      Object.assign(fake.state, state);
      mock.timers.tick(119_999);
      await fake.minute();
      assert.deepEqual(fake.texts(), [], text);
      mock.timers.tick(1);
      for (let round = 0; round < 3; round++) await fake.minute();
      assert.equal(fake.state.toasts.length, 1, text);
      assert.ok(fake.texts()[0].startsWith(text), fake.texts()[0]);

      Object.assign(fake.state, { asked: [RESUMED()], tabStatus: 202, fails: null });
      await fake.minute(); // it still comes to the front later, and is no longer said missing
      assert.deepEqual([fake.urls(), fake.texts(), fake.fronts()], [[[FORM(42), true, 3]], [], []]);
    }
  } finally { mock.timers.reset(); }
}
test("resumed, no tab after 2 minutes: a notification says why, once; the tab still comes to the front later", () => noTab("fr"));

test("resumed, then ended or its offer closed: said at once, and once; the next ask that fails is said again", async () => {
  mock.timers.enable({ apis: ["Date"] });
  try {
    const cases = [
      [{ state: "sent" }, "Candidature déjà envoyée"], [{ state: "refused" }, "Candidature déjà refusée par l'entreprise"],
      [{ state: "dropped" }, "Candidature déjà abandonnée"], [{ state: "form_checked", form_url: FORM(42), offer_closed: true }, "Offre fermée par le site"],
    ];
    for (const [review, title] of cases) {
      const fake = await env({ asked: [RESUMED()], tabStatus: 409 });
      await fake.minute();
      Object.assign(fake.state, { asked: [], review: { ...REVIEW, ...review } });
      for (let round = 0; round < 2; round++) await fake.minute();
      assert.deepEqual([fake.texts(), fake.state.toasts.length, fake.session], [[`${title} | ${RESUMED_AT} : aucun formulaire ne s'ouvre.`], 1, {}]);

      Object.assign(fake.state, { asked: [RESUMED()], review: REVIEW }); // rescued, then resumed
      await fake.minute();
      mock.timers.tick(120_000);
      await fake.minute();
      assert.deepEqual([fake.state.toasts.length, fake.texts()[0].split(" | ")[0]], [2, "Candidature non reprise"]);
    }
  } finally { mock.timers.reset(); }
});

test("resumed after « Postuler » was said to have no form: its own 2 minutes start, then its own sentence", async () => {
  mock.timers.enable({ apis: ["Date"] });
  try {
    const fake = await postuler();
    mock.timers.tick(120_000);
    await fake.minute();
    Object.assign(fake.state, { asked: [RESUMED()], tabStatus: 503 });
    await fake.minute();
    assert.equal(fake.state.toasts.length, 2);
    mock.timers.tick(120_000);
    await fake.minute();
    assert.deepEqual([fake.state.toasts.length, fake.texts()[0].split(" | ")[0]], [3, "Candidature non reprise"]);
  } finally { mock.timers.reset(); }
});

test("resumed, then filled in another tab from the extension's window, or taken over: that tab is the application's, shown once, and nothing is said", async () => {
  const fake = await env({ asked: [RESUMED()], tabStatus: 409 });
  await fake.minute();
  fake.state.asked = [];
  fake.tabs.set(9, { id: 9, url: FORM(42), windowId: 3, active: false });
  lastLocks.tabs = { 9: { applicationId: 42, reads: true, copilot: true } };
  for (let round = 0; round < 2; round++) await fake.minute();
  assert.deepEqual([fake.urls(), fake.focused.length, fake.session, fake.shown.size], [[[FORM(42), true, 3]], 1, {}, 0]);
});

test("resumed too long ago and still listed as « Intéressé »'s: its tab opens behind", async () => {
  const fake = await env({ asked: [RESUMED()], tabStatus: 503 });
  await fake.minute();
  Object.assign(fake.state, { asked: [{ ...ASKED(42), front: false, tab_id: null }], tabStatus: 202 });
  await fake.minute();
  assert.deepEqual([fake.urls(), fake.focused, fake.session], [[[FORM(42), false, 3]], [], {}]);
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

test("in English: each reason why no form opened", async () => {
  mock.timers.enable({ apis: ["Date"] });
  try {
    const at = "Data engineer, Pivoine Analytics";
    const follow = `${at}: open applAI to follow the application.`, never = `${at}: no form will open.`;
    const cases = [
      [{}, `Form not found yet | ${follow}`],
      [{ asked: [ASKED(42)], tabStatus: 503 }, `Form not open yet | ${at}: its form does not open, the extension tries again every minute.`],
      [{ review: { ...REVIEW, state: "drafted" } }, `Form not opened | ${follow}`],
      [{ review: 500 }, "applAI answered 500 | The offer is accepted, but its form did not open."],
      [{ fails: /code-fills|review/ }, "applAI is not answering | The offer is accepted, but its form did not open: restart applAI."],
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

test("in English: each reason why no tab came for a resumed application", () => noTab("en"));
