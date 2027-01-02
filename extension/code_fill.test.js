// The code fill's loop (code_fill.js) with applAI's answers, Chrome's tabs and the timers faked, as
// background.test.js does; run by Node's test runner (tests/test_extension.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { READ } from "./background.js";
import { APPLAI } from "./background/connection.js";
import { lastLocks, lockAnswer } from "./background/send_lock.js";
import { applyHref, attachFile, codeFill, googleSignIn, openAskedTabs, resumeCodeFills, showsSend, startCodeFill, turnPage } from "./code_fill.js";
import { fillFields } from "./fill.js";
import { readForm } from "./forms.js";
import manifest from "./manifest.json" with { type: "json" };

const FORM = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer/apply";
const HOSTS = ["jobs.lever.co"];
const FIELDS = [
  { label: "Prénom", type: "text", required: true, options: [] },
  { label: "E-mail", type: "email", required: true, options: [] },
  { label: "CV", type: "file", required: true, options: [] },
];
const FIRST = { field: 0, label: "Prénom", kind: "fill", value: "Camille" };
const EMAIL = { field: 1, label: "E-mail", kind: "fill", value: "camille.martin@example.org" };
const CV = { field: 2, label: "CV", kind: "attach", value: "/api/applications/42/files/cv" }; // as applAI serves it (tests/test_code_fill.py)
const FILL = (...actions) => ({ answer: "fill", actions });
const [WAIT, DONE, AGENT] = ["wait", "done", "agent"].map((answer) => ({ answer, actions: [] }));
const LOCK = { application_id: 42, tab_id: 7, set: true, allowed_hosts: HOSTS, copilot: true };
const ENTRY = { applicationId: 42, reads: false, allowedHosts: HOSTS, copilot: true }; // LOCK, as the worker keeps it
const PDF = new Uint8Array([37, 80, 68, 70]); // "%PDF"

// A page's controls, as showsSend and turnPage query them: a button, its Workday id given; a click
// on one is counted, and on Workday's next control turns the page state.onClick says.
const control = (text, id = null, onClick = () => {}) =>
  ({ tagName: "BUTTON", textContent: text, getAttribute: (name) => (name === "data-automation-id" ? id : null), click: onClick });
const pageOf = (controls) => ({
  querySelectorAll: () => controls,
  querySelector: (selector) => controls.find((c) => selector === `[data-automation-id="${c.getAttribute("data-automation-id")}"]`) ?? null,
});
// A page as googleSignIn reads it: Workday's « Sign in with Google » (its clicks counted) and
// « Sign in with email », or only its controls labelled; gone: the Google control is no more.
const labelled = (text, attributes = {}) =>
  ({ tagName: "BUTTON", textContent: text, clicks: 0, getAttribute: (name) => attributes[name] ?? null, click() { this.clicks += 1; } });
function signInPage(google = labelled("Sign in with Google"), workday = true) {
  const page = { google, gone: false, querySelectorAll: () => [labelled("Sign in with email"), ...(page.gone ? [] : [google])] };
  page.querySelector = (selector) =>
    (workday && !page.gone && selector === 'button[data-automation-id="GoogleSignInButton"]' ? google : null);
  return page;
}
const NO_SIGN_IN = { querySelector: () => null, querySelectorAll: () => [] };
const GOOGLE = { answer: "google", actions: [] }, SIGN_IN = { answer: "sign_in", actions: [] };

// applAI answers each read in turn (a Promise: once it settles) and is unreachable while down;
// Chrome has tab 7 on the form, whose fields show values; fillFields types only what differs.
// Given pages ({fields, controls: [[text, id]]}), the tab shows state.at's, and a click turns it.
// applAI lists the applications in asked until their tab is posted (#1045), answered state.tabStatus
// (0: unreachable); Chrome opens tabs 100, 101... and has the « ApplAI » group.
// links: the page's links, as applyHref reads them; tabs.update moves tab 7 to its URL.
function env({ answers, locks = [LOCK], outcomes = {}, known = { tabs: null }, asked = [], url = FORM, pages = null, signIn = NO_SIGN_IN, links = [] } = {}) {
  const calls = [], typed = [], values = {}, tab = { id: 7, url, windowId: 4, status: "complete", open: true };
  const state = { down: false, google: 204, onWait: () => {}, onFill: () => {}, onLock: () => {}, tabStatus: 202, at: 0 };
  state.onClick = () => { state.at += 1; }; // Workday turns the page
  const shown = () => pages?.[state.at] ?? { fields: FIELDS, controls: [["Soumettre"]] };
  const page = (lock = null) => pageOf(shown().controls.map(([text, id]) => control(text, id, () => {
    calls.push(["click", text, lock]); // with lock.js's answer as it is clicked
    if (id) state.onClick();
  })));
  const opened = new Map(), groups = [{ id: 5, title: "ApplAI" }];
  const fetch = async (url, options = {}) => {
    if (state.down) throw new TypeError("Failed to fetch");
    const path = url.replace(APPLAI, "");
    calls.push(options.body ? [path, JSON.parse(options.body)] : [path]);
    if (path === "/api/browser/locks") return Response.json(locks);
    if (path === "/api/browser/code-fills/42/google") return new Response(null, { status: state.google });
    if (path === "/api/browser/code-fills") return Response.json(asked);
    const tabOf = Number(path.match(/^\/api\/browser\/code-fills\/(\d+)\/tab$/)?.[1]);
    if (!state.tabStatus && tabOf) throw new TypeError("Failed to fetch"); // applAI stopped once it listed
    if (state.tabStatus === 202 && tabOf) asked = asked.filter(({ application_id }) => application_id !== tabOf);
    if (tabOf) return Response.json({}, { status: state.tabStatus });
    if (/^\/api\/browser\/code-fills\/\d+$/.test(path)) return Response.json(await answers.shift());
    if (path === "/api/applications/42/files/cv") {
      if (state.unserved) return new Response(null, { status: 404 });
      return new Response(PDF, { headers: { "Content-Type": "application/pdf", "Content-Disposition": 'inline; filename="Camille_Martin_CV.pdf"' } });
    }
    if (path === "/api/applications/42/files/cover_letter") return new Response(null, { status: 404 }); // applAI cannot serve it
    return new Response(null, { status: 204 });
  };
  const stored = {}, session = {};
  const chrome = {
    runtime: { getManifest: () => manifest },
    tabs: {
      get: async (id) => {
        const found = id === tab.id ? tab : opened.get(id);
        return found?.open ? { ...found } : Promise.reject(new Error(`No tab with id: ${id}.`));
      },
      create: async ({ url, active }) => {
        const made = { id: 100 + opened.size, url, active, windowId: 4, status: "complete", groupId: -1, open: true };
        return (opened.set(made.id, made), { ...made });
      },
      remove: async (id) => { calls.push(["remove", id]); opened.get(id).open = false; },
      update: async (id, properties) => {
        if (properties.active) return calls.push(["active", id]);
        calls.push(["update", id, properties]);
        [tab.url, tab.status] = [properties.url, "loading"];
      },
      group: async ({ groupId, tabIds }) => { for (const id of tabIds) opened.get(id).groupId = groupId; return groupId; },
    },
    tabGroups: { query: async ({ title }) => groups.filter((g) => g.title === title), update: async () => {} },
    windows: { update: async (id) => { calls.push(["focused", id]); } },
    notifications: { clear: async () => {} },
    storage: {
      local: { get: async (key) => (key in stored ? { [key]: stored[key] } : {}), set: async (items) => { Object.assign(stored, items); }, remove: async () => {} },
      session: { get: async () => ({ ...session }), set: async (items) => { Object.assign(session, items); }, remove: async (key) => { delete session[key]; } },
    },
    scripting: {
      executeScript: async ({ target, func, files, args }) => {
        if (files) return (calls.push([files[0], target]), state.onLock(), [{}]);
        if (func === readForm) return calls.push(["read", args]) && [{ result: shown().fields }];
        if (func === showsSend) return [{ result: func(page()) }];
        if (func === turnPage) return [{ result: func(page(await lockAnswer(target.tabId, chrome, known))) }];
        if (func === googleSignIn) return calls.push(["google", args[1]]) && [{ result: googleSignIn(signIn, args[1]) }];
        if (func === applyHref) return [{ result: applyHref({ querySelectorAll: () => links }) }];
        if (func !== fillFields) return [{}];
        if (state.left) return [{ result: null }]; // the candidate turned the page: fill.js stops
        const [, actions, given] = args;
        calls.push(["fill", actions.map(({ field }) => field), given, await lockAnswer(target.tabId, chrome, known)]);
        state.onFill();
        return [{ result: actions.map(({ field, value }) => {
          if (values[field] !== value) [values[field]] = [value, typed.push(field)];
          return { field, result: outcomes[field] ?? "held" };
        }) }];
      },
    },
  };
  const wait = async (ms) => { calls.push(["wait", ms]); state.onWait(); };
  const of = (kind) => calls.filter(([k]) => k === kind);
  return {
    calls, typed, tab, state, known, fetch, chrome, wait, of, answers, signIn, opened,
    run: () => codeFill(42, 7, fetch, chrome, wait, known),
    filled: () => of("/api/browser/code-fills/42/filled").map(([, body]) => body),
    open: () => openAskedTabs(fetch, chrome, wait, known),
    load: (id) => resumeCodeFills(id, fetch, chrome, wait, known),
    shown: () => calls.filter(([kind]) => ["active", "focused"].includes(kind)), // the tabs and windows brought to the front
    // [path, tab_id] of each tab posted, then of each read a loop posted
    tabsPosted: () => calls.filter(([path]) => /\/code-fills\/\d+\/tab$/.test(path)).map(([path, { tab_id }]) => [path, tab_id]),
    readsPosted: () => calls.filter(([path]) => /\/code-fills\/\d+$/.test(path)).map(([path, { tab_id }]) => [path, tab_id]).sort(),
  };
}

// A fictional Workday form, Northwind's: its pages, each read with its next control, up to « Review ».
const WORKDAY = "https://northwind.wd3.myworkdayjobs.com/fr-FR/Northwind_Careers/job/Lyon/Data-Engineer_R-1042/apply";
const WORKDAY_HOSTS = ["northwind.wd3.myworkdayjobs.com"];
const TURN = { answer: "turn", actions: [] };
const NEXT = ["Enregistrer et continuer", "pageFooterNextButton"];
const WHY = { field: 0, label: "Pourquoi Northwind ?", kind: "fill", value: "Les pipelines de données de Northwind." };
const PAGES = [
  { fields: [FIELDS[0]], controls: [NEXT] },
  { fields: [{ label: WHY.label, type: "textarea", required: true, options: [] }], controls: [["Suivant", "bottom-navigation-next-button"]] },
  { fields: [], controls: [["Soumettre", "pageFooterNextButton"]] }, // « Review »
];
const onWorkday = (answers, pages = PAGES, locks = [{ ...LOCK, allowed_hosts: WORKDAY_HOSTS }]) =>
  env({ answers, url: WORKDAY, pages, locks });
const readsOf = (fake) => fake.of("/api/browser/code-fills/42").map(([, { fields, send }]) => [fields, send]);

test("Workday: fill, turn, fill, turn, done: 2 pages filled, the next control clicked twice, then it stops", async () => {
  const fake = onWorkday([FILL(FIRST), TURN, FILL(WHY), TURN, DONE]);
  await fake.run();

  const [one, two, review] = PAGES.map(({ fields }) => fields);
  assert.deepEqual(readsOf(fake), [[one, false], [one, false], [two, false], [two, false], [review, true]]);
  assert.deepEqual(fake.of("click").map(([, text]) => text), ["Enregistrer et continuer", "Suivant"]);
  assert.deepEqual(fake.of("fill").map(([, fields]) => fields), [[0], [0]]);
  assert.deepEqual(fake.filled(), [FIRST, WHY].map(({ label }) => ({ tab_id: 7, actions: [{ field: 0, label, outcome: "held" }] })));
  assert.deepEqual(fake.of("wait"), [["wait", 2000], ["wait", 2000]]); // the next page, after each click
});

test("Workday: wait and agent click nothing", async () => {
  const fake = onWorkday([WAIT, AGENT]);
  await fake.run();
  assert.deepEqual([fake.of("click"), readsOf(fake).length], [[], 2]);
});

test("Workday: turn on a page with « Submit » and no next control clicks nothing; what it filled there goes to the form_filler", async () => {
  for (const controls of [[["Submit"]], [["Submit", "pageFooterNextButton"]], []]) {
    const fake = onWorkday([TURN], [{ fields: [FIELDS[0]], controls }]);
    await fake.run();
    assert.deepEqual([fake.of("click"), fake.filled()], [[], [{ tab_id: 7, actions: [{ field: 0, outcome: "not_held" }] }]]); // after a restart too
  }
  const missing = onWorkday([FILL(FIRST), TURN, FILL(EMAIL)], [{ fields: [FIELDS[0]], controls: [["Submit"]] }]);
  await missing.run();
  assert.deepEqual([missing.of("click"), missing.filled().map(({ actions }) => actions)], [[], [
    [{ field: 0, label: "Prénom", outcome: "held" }], [{ field: 0, outcome: "not_held" }], // the page never saved: its values are not held
  ]]);
  const sends = onWorkday([FILL(FIRST), TURN, FILL(EMAIL)], [{ fields: [FIELDS[0]], controls: [["Submit", "pageFooterNextButton"]] }]);
  await sends.run();
  assert.deepEqual([sends.of("click"), sends.filled().length, readsOf(sends).length], [[], 2, 2]);
});

test("Workday: the same page read three times in a row stops the loop: its third read is not posted, its fields go to the form_filler", async () => {
  const fake = onWorkday([TURN, FILL(FIRST), TURN, FILL(EMAIL)]);
  fake.state.onClick = () => {}; // Workday refuses the page: an error shown, the page stays
  await fake.run();

  assert.equal(fake.of("click").length, 2);
  assert.deepEqual([fake.of("read").length, readsOf(fake).length], [12, 3]); // each refusal read after 4 waits for the page
  assert.deepEqual(fake.filled(), [ // what was still empty, once; then the form_filler takes over
    { tab_id: 7, actions: [{ field: 0, label: "Prénom", outcome: "held" }] }, { tab_id: 7, actions: [{ field: 0, outcome: "not_held" }] },
  ]);
  assert.deepEqual(fake.answers, [FILL(EMAIL)]);
});

test("Workday: a page slow to load is waited for: no second click before it is read and filled", async () => {
  const fake = onWorkday([FILL(FIRST), TURN, FILL(WHY), DONE]);
  let late = 0;
  fake.state.onClick = () => { late = 3; }; // the next page shows 3 waits after the click
  fake.state.onWait = () => { if (late && !--late) fake.state.at += 1; };
  await fake.run();
  assert.deepEqual([fake.of("click").length, fake.of("fill").length], [1, 2]);
  const [one, two] = PAGES.map(({ fields }) => fields);
  assert.deepEqual(readsOf(fake).map(([fields]) => fields), [one, one, two, two]); // FILL(WHY) answers page two's read
});

test("Workday: the lock cancels every send in the tab as the loop turns it; unlocked, nothing is clicked", async () => {
  const fake = onWorkday([FILL(FIRST), TURN, TURN, DONE]);
  await fake.run();
  const order = fake.calls.map(([kind]) => kind);
  assert.ok(order.indexOf("lock.js") < order.indexOf("fill"));
  assert.deepEqual(fake.of("click").map(([, , lock]) => lock), Array(2).fill({ locked: true, hosts: WORKDAY_HOSTS, copilot: true }));

  const lock = { ...LOCK, allowed_hosts: WORKDAY_HOSTS };
  for (const locks of [[{ ...lock, send: "candidate" }], [], [{ ...lock, copilot: undefined }], [{ ...lock, working: true }]]) {
    const unlocked = onWorkday([TURN, DONE], PAGES, locks);
    await unlocked.run();
    assert.deepEqual(unlocked.of("click"), []);
  }
});

test("Workday: a tab closed after a turn is reported as a lock failure, one gone off Workday, still open, is not; nothing is posted as filled", async () => {
  const failure = ["/api/browser/locks/42/failure", { tab_id: 7 }];
  const cases = [[(tab) => { tab.open = false; }, [failure]], [(tab) => { tab.url = "https://www.example.org/connexion"; }, []]];
  for (const [leave, reported] of cases) {
    const fake = onWorkday([TURN, FILL(WHY)]);
    fake.state.onClick = () => leave(fake.tab);
    await fake.run();
    assert.deepEqual([fake.of(failure[0]), fake.of("click").length, fake.of("fill"), fake.filled()], [reported, 1, [], []]);
  }
});

const settle = () => new Promise((resolve) => setTimeout(resolve, 50));
const ASKED = [{ application_id: 42, url: FORM }, { application_id: 43, url: "https://jobs.lever.co/northwind/51-analyst/apply" }];

test("fill, wait, fill, done: two fills run in the tab, each reported to /filled with what it read back", async () => {
  const fake = env({ answers: [FILL(FIRST, EMAIL), WAIT, FILL(CV), DONE], outcomes: { 1: "not_held" } });
  await fake.run();

  assert.deepEqual(fake.of("/api/browser/code-fills/42")[0][1], { tab_id: 7, url: FORM, fields: FIELDS, send: true, google_sign_in: false });
  assert.deepEqual(fake.of("read"), Array(4).fill(["read", [null, true, false]])); // its options opened
  assert.deepEqual(fake.of("fill").map(([, fields, files]) => [fields, files]), [
    [[0, 1], {}],
    [[2], { [CV.value]: { name: "Camille_Martin_CV.pdf", type: "application/pdf", base64: "JVBERg==" } }],
  ]);
  assert.deepEqual(fake.filled(), [
    { tab_id: 7, actions: [{ field: 0, label: "Prénom", outcome: "held" }, { field: 1, label: "E-mail", outcome: "not_held" }] },
    { tab_id: 7, actions: [{ field: 2, label: "CV", outcome: "held" }] },
  ]);
  assert.deepEqual(fake.of("wait"), [["wait", 2000]]);
});

test("a read with a field that has no name yet says so in its post, not in the field", async () => {
  const fake = env({ answers: [WAIT, DONE], pages: [{ fields: [FIELDS[0], { ...FIELDS[1], unnamed: true }], controls: [] }] });
  await fake.run();

  const posted = fake.of("/api/browser/code-fills/42")[0][1];
  assert.deepEqual([posted.unnamed, posted.fields], [true, FIELDS.slice(0, 2)]);
});

test("a file applAI cannot serve: nothing is typed nor posted as filled; the next start fills the form with it", async () => {
  const fake = env({ answers: [FILL(FIRST, CV), FILL(FIRST, CV), DONE] });
  fake.state.unserved = true;
  await fake.run();
  assert.deepEqual([fake.typed, fake.of("fill"), fake.filled()], [[], [], []]);

  fake.state.unserved = false;
  await fake.run();
  assert.deepEqual(fake.typed, [0, 2]);
  assert.deepEqual(fake.of("fill").map(([, , files]) => Object.keys(files)), [[CV.value]]);
  assert.deepEqual(fake.filled(), [
    { tab_id: 7, actions: [{ field: 0, label: "Prénom", outcome: "held" }, { field: 2, label: "CV", outcome: "held" }] },
  ]);
});

test("agent stops the loop: nothing is typed, nothing is posted as filled", async () => {
  const fake = env({ answers: [AGENT, FILL(FIRST)] });
  await fake.run();

  assert.equal(fake.of("read").length, 1);
  assert.deepEqual([fake.of("fill"), fake.typed, fake.filled()], [[], [], []]);
});

// A link of the page, as applyHref reads it, in a form or not; the offer's page, whose form is a step away.
const words = (data) => ({ nodeType: 3, data });
const element = (localName, ...childNodes) => ({ nodeType: 1, localName, childNodes });
const link = (text, href, inForm = false) => ({ ...element("a", words(text)), href, getAttribute: () => null, closest: () => (inForm ? {} : null) });
const OFFER = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer";
const FOLLOW = (url) => ({ answer: "follow", actions: [], url });

test("follow: the tab goes to the step's URL, nothing is clicked, and the form read there is filled", async () => {
  const fake = env({ answers: [FOLLOW(FORM), FILL(FIRST), DONE], url: OFFER, links: [link("Postuler", FORM)] });
  let waits = 0; // the form's page loads over two waits
  fake.state.onWait = () => { if (fake.tab.status === "loading" && ++waits === 2) fake.tab.status = "complete"; };
  await fake.run();

  assert.deepEqual(fake.of("/api/browser/code-fills/42")[0][1].apply_href, FORM);
  assert.deepEqual(fake.of("/api/browser/code-fills/42").map(([, { url }]) => url), [OFFER, FORM, FORM]);
  assert.deepEqual(fake.of("update"), [["update", 7, { url: FORM }]]);
  assert.deepEqual(fake.of("wait"), [["wait", 2000], ["wait", 500]]); // read once the page loaded
  assert.deepEqual([fake.of("click"), fake.of("google").filter(([, click]) => click)], [[], []]);
  assert.deepEqual(fake.filled(), [{ tab_id: 7, actions: [{ field: 0, label: "Prénom", outcome: "held" }] }]);
});

test("follow after a wait: the tab locked meanwhile is moved, its locks read again first", async () => {
  const locks = []; // the first read finds the tab not locked yet: applAI locks it when it answers follow
  const fake = env({ answers: [WAIT, FOLLOW(FORM), FILL(FIRST), DONE], locks, url: OFFER, links: [link("Postuler", FORM)] });
  fake.state.onWait = () => { if (!locks.length) locks.push(LOCK); if (fake.tab.status === "loading") fake.tab.status = "complete"; };
  await fake.run();

  assert.deepEqual(fake.of("update"), [["update", 7, { url: FORM }]]);
  assert.deepEqual(fake.filled(), [{ tab_id: 7, actions: [{ field: 0, label: "Prénom", outcome: "held" }] }]);
});

test("fill after waits: the tab applAI locked meanwhile is filled, its locks read again before anything is typed", async () => {
  const locks = []; // the first wait is for the form's URL, the tab not locked; the second for the fields, the tab locked
  const fake = env({ answers: [WAIT, WAIT, FILL(FIRST), DONE], locks });
  fake.state.onWait = () => { if (!locks.length) locks.push(LOCK); };
  await fake.run();

  assert.deepEqual(fake.of("fill").map(([, fields, , lock]) => [fields, lock.locked]), [[[0], true]]);
  assert.deepEqual(fake.filled(), [{ tab_id: 7, actions: [{ field: 0, label: "Prénom", outcome: "held" }] }]);
});

test("applAI unreachable while the page draws its fields: the loop stops; the next alarm resumes the locked tab and fills it", async () => {
  const fake = env({ answers: [WAIT] });
  fake.state.onWait = () => { fake.state.down = true; };
  await fake.run();
  assert.deepEqual(fake.of("fill"), []);

  [fake.state.down, fake.state.onWait] = [false, () => {}];
  fake.answers.push(FILL(FIRST), DONE);
  await resumeCodeFills(null, fake.fetch, fake.chrome, fake.wait, fake.known); // the minute's alarm
  assert.deepEqual(fake.typed, [0]);
});

test("follow off the lock's hosts, in a tab not locked for code, or that Chrome cannot move: it stops, nothing else runs", async () => {
  const away = FOLLOW("https://www.example.org/postuler");
  const cases = [[away, [LOCK]], [FOLLOW(FORM), []], [FOLLOW(FORM), [{ ...LOCK, send: "candidate" }]], [FOLLOW(FORM), [LOCK], true]];
  for (const [answer, locks, refused] of cases) {
    const fake = env({ answers: [answer, FILL(FIRST)], locks, url: OFFER });
    if (refused) fake.chrome.tabs.update = async () => { throw new Error("Cannot access contents of the page"); };
    await fake.run();
    assert.deepEqual([fake.of("update"), fake.of("read").length, fake.of("fill"), fake.tab.url], [[], 1, [], OFFER]);
  }
});

test("a page's « Postuler » is its first web link outside any form labelled to apply or saying « intéressé(e) »", () => {
  const page = (...links) => ({ querySelectorAll: () => links });
  const step = `${OFFER}#declareStep1`;
  assert.equal(applyHref(page(link("Postuler", FORM, true), link("Je suis intéressé(e)", step))), step);
  assert.equal(applyHref(page(link("Apply now", "javascript:void(0)"), link("Candidater", FORM))), FORM);
  assert.equal(applyHref(page(link("Nos offres", FORM))), null);
});

// The link applyHref gives on a page of these links.
const followed = (...links) => applyHref({ querySelectorAll: () => links });
const ariaLink = (label, href) => ({ ...link("", href), getAttribute: (name) => (name === "aria-label" ? label : null) });

test("a link whose whole label is « I'm interested » or « I am interested », in its text or aria-label, is followed", () => {
  for (const label of ["I'm interested", "I’m interested", "I'M INTERESTED", "\n  I'm\n interested  ", "I am interested"]) {
    assert.equal(followed(link(label, FORM)), FORM, label);
    assert.equal(followed(ariaLink(label, FORM)), FORM, label);
  }
});

test("a sentence with « interested » in it is not followed", () => {
  for (const label of ["You may also be interested in", "Interested in similar jobs?", "Not interested", "I'm not interested",
    "I'm interested in other offers", "I am interested in other offers"]) {
    assert.equal(followed(link(label, FORM)), null, label);
    assert.equal(followed(ariaLink(label, FORM)), null, label);
  }
});

test("« intéressé(e) » is followed, « intéresser », « intéressantes » and « intéressement » are not", () => {
  for (const label of ["Je suis intéressé(e)", "Je suis intéressé·e", "Je suis intéressée", "Intéressé", "Intéressés ?", "Vous êtes intéressées ?",
    "Intéressé·e·s"]) {
    assert.equal(followed(link(label, FORM)), FORM, label);
  }
  for (const label of ["Ces offres peuvent vous intéresser", "Offres intéressantes", "Intéressement et participation"]) {
    assert.equal(followed(link(label, FORM)), null, label);
  }
});

test("a link's label is its shown text: its <style> and SVG title are not read, slotted text in a shadow root is", () => {
  const icon = element("svg", element("title", words("arrow")), element("style", words("path { fill: red }")));
  const slot = { ...element("slot"), tagName: "SLOT", assignedNodes: () => [words("I'm interested")] };
  const button = { ...element("x-button"), shadowRoot: { childNodes: [element("style", words(":host { display: block }")), slot] } };
  for (const childNodes of [[element("style", words("a { color: red }")), words("I'm interested"), icon], [button, icon]]) {
    assert.equal(followed({ ...link("", FORM), childNodes }), FORM);
  }
  assert.equal(followed({ ...link("", FORM), childNodes: [element("style", words(".apply {}")), words("Nos offres")] }), null);
});

test("« I'm interested » inside a form or off the web is left alone; after « You may also be interested in » it is followed", () => {
  const dead = [link("I'm interested", OFFER, true), link("I'm interested", "javascript:void(0)"), link("I'm interested", "mailto:jobs@example.org")];
  assert.equal(followed(...dead), null);
  assert.equal(followed(...dead, link("You may also be interested in", `${OFFER}#similar`), link("I'm interested", FORM)), FORM);
});

test("an offer page whose only way to the form is « I'm interested »: the form is read after one step, nothing clicked", async () => {
  const fake = env({ answers: [FOLLOW(FORM), FILL(FIRST), DONE], url: OFFER, links: [link("I’m interested", FORM)] });
  fake.state.onWait = () => { fake.tab.status = "complete"; };
  await fake.run();

  const posted = fake.of("/api/browser/code-fills/42").map(([, read]) => [read.url, read.apply_href]);
  assert.deepEqual(posted.slice(0, 2), [[OFFER, FORM], [FORM, FORM]]);
  assert.deepEqual(fake.of("update"), [["update", 7, { url: FORM }]]);
  assert.deepEqual([fake.of("click"), fake.of("google").filter(([, click]) => click)], [[], []]);
});

test("two starts on one tab, the click then the tab's load: one loop runs", async () => {
  let answered;
  const known = { tabs: { 7: ENTRY } }; // the tab is locked: its load starts the loop
  const fake = env({ answers: [new Promise((resolve) => { answered = resolve; }), DONE], known });
  const click = startCodeFill(42, 7, fake.fetch, fake.chrome, fake.wait, known);
  await new Promise((resolve) => setTimeout(resolve, 10)); // the click's loop posted its read
  const load = resumeCodeFills(7, fake.fetch, fake.chrome, fake.wait, known);
  answered(WAIT);
  await Promise.all([click, load]);

  assert.equal(fake.of("read").length, 2); // the click's loop, read again after the wait
  assert.equal(fake.of("/api/browser/code-fills/42").length, 2);
});

test("applAI unreachable mid-loop: it stops, posts nothing as filled; the next alarm resumes it and types nothing twice", async () => {
  const fake = env({ answers: [FILL(FIRST, EMAIL)] });
  fake.state.onFill = () => { fake.state.down = true; }; // applAI stops while the tab fills
  await fake.run();
  assert.deepEqual([fake.filled(), fake.typed], [[], [0, 1]]);

  fake.state.down = false;
  fake.state.onFill = () => {};
  fake.answers.push(FILL(FIRST, EMAIL), DONE);
  await resumeCodeFills(null, fake.fetch, fake.chrome, fake.wait, fake.known); // the minute's alarm
  assert.deepEqual(fake.of("fill").map(([, fields]) => fields), [[0, 1], [0, 1]]);
  assert.deepEqual(fake.typed, [0, 1]); // the fields already held their values
  assert.deepEqual(fake.filled(), [{ tab_id: 7, actions: [{ field: 0, label: "Prénom", outcome: "held" }, { field: 1, label: "E-mail", outcome: "held" }] }]);
});

test("the candidate turns the page while the tab fills: nothing is posted as filled, and the next page load reads again", async () => {
  const fake = env({ answers: [FILL(FIRST, EMAIL)] });
  fake.state.left = true;
  await fake.run();
  assert.deepEqual([fake.filled(), fake.of("read").length], [[], 1]);
  fake.state.left = false;
  fake.answers.push(DONE);
  await resumeCodeFills(7, fake.fetch, fake.chrome, fake.wait, fake.known);
  assert.deepEqual([fake.filled(), fake.of("read").length], [[], 2]);
});

test("a tab closed mid-loop is reported as a lock failure, one gone off the hosts, still open, is not; nothing is posted as filled", async () => {
  const failure = ["/api/browser/locks/42/failure", { tab_id: 7 }];
  const cases = [[(tab) => { tab.open = false; }, [failure]], [(tab) => { tab.url = "https://www.example.org/actualites"; }, []]];
  for (const [leave, reported] of cases) {
    const waiting = env({ answers: [WAIT, FILL(FIRST)] });
    waiting.state.onWait = () => leave(waiting.tab);
    await waiting.run();
    assert.deepEqual([waiting.of(failure[0]), waiting.of("read").length], [reported, 1]);

    const filling = env({ answers: [FILL(FIRST)] });
    filling.state.onLock = () => leave(filling.tab); // once applAI answered fill, as the lock is set
    await filling.run();
    assert.deepEqual([filling.of(failure[0]), filling.of("fill"), filling.filled()], [reported, [], []]);
  }
});

test("the lock cancels every send in a tab the loop fills, set before anything is typed; unlocked, nothing is typed", async () => {
  const fake = env({ answers: [FILL(FIRST), DONE] });
  await fake.run();
  const order = fake.calls.map(([kind]) => kind);
  assert.ok(order.indexOf("lock.js") < order.indexOf("fill"));
  assert.deepEqual(fake.of("lock.js"), [["lock.js", { tabId: 7, allFrames: true }]]);
  assert.deepEqual(fake.of("fill")[0][3], { locked: true, hosts: HOSTS, copilot: true }); // lock.js's answer while it fills
  // An agent's tab, or one an agent works in: no sign-in form submits there.
  for (const entry of [{ ...ENTRY, copilot: undefined }, { ...ENTRY, working: true }]) {
    assert.deepEqual(await lockAnswer(7, fake.chrome, { tabs: { 7: entry } }), { locked: true, hosts: HOSTS });
  }

  const ready = { ...LOCK, send: "candidate" }; // the candidate's to send: lock.js lets sends through
  for (const locks of [[ready], [], [{ ...LOCK, copilot: undefined }], [{ ...LOCK, working: true }]]) {
    const unlocked = env({ answers: [FILL(FIRST), DONE], locks });
    await unlocked.run();
    assert.deepEqual([unlocked.of("fill"), unlocked.typed, unlocked.filled()], [[], [], []]);
  }
});

test("the worker starts a loop on its window's message after the click, never on a tab's or another extension's", async () => {
  const fake = env({ answers: [DONE] }), listeners = {}, real = { chrome: globalThis.chrome, fetch: globalThis.fetch };
  const on = (name) => ({ addListener: (listener) => { listeners[name] = listener; } });
  const runtime = { ...fake.chrome.runtime, id: "applai", getURL: (path) => `chrome-extension://applai/${path}`, onMessage: on("message") };
  [globalThis.chrome, globalThis.fetch] = [{ ...fake.chrome, runtime, alarms: { onAlarm: on("alarm") }, tabs: { ...fake.chrome.tabs, onUpdated: on("updated") } }, fake.fetch];
  const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
  try {
    await import("./code_fill.js?worker");
    const start = { type: "applai-code-fill", applicationId: 42, tabId: 7 }, popup = { id: "applai", url: runtime.getURL("popup.html") };
    for (const sender of [{ ...popup, tab: { id: 7 } }, { ...popup, url: runtime.getURL("other.html") }, { ...popup, id: "other" }]) {
      listeners.message(start, sender);
    }
    await settle();
    assert.equal(fake.of("read").length, 0);
    listeners.message(start, popup);
    await settle();
    assert.deepEqual(fake.of("/api/browser/code-fills/42").map(([, { tab_id }]) => tab_id), [7]);
  } finally { [globalThis.chrome, globalThis.fetch] = [real.chrome, real.fetch]; }
});

test("the side panel wakes the loop after a rewrite, as the window does after the click", async () => {
  const fake = env({ answers: [DONE] }), listeners = {}, real = { chrome: globalThis.chrome, fetch: globalThis.fetch };
  const on = (name) => ({ addListener: (listener) => { listeners[name] = listener; } });
  const runtime = { ...fake.chrome.runtime, id: "applai", getURL: (path) => `chrome-extension://applai/${path}`, onMessage: on("message") };
  [globalThis.chrome, globalThis.fetch] = [{ ...fake.chrome, runtime, alarms: { onAlarm: on("alarm") }, tabs: { ...fake.chrome.tabs, onUpdated: on("updated") } }, fake.fetch];
  try {
    await import("./code_fill.js?panel");
    listeners.message({ type: "applai-code-fill", applicationId: 42, tabId: 7 }, { id: "applai", url: runtime.getURL("panel.html") });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.deepEqual(fake.of("/api/browser/code-fills/42").map(([, { tab_id }]) => tab_id), [7]);
  } finally { [globalThis.chrome, globalThis.fetch] = [real.chrome, real.fetch]; }
});

test("a page shows a send control when a control's own label holds one of lock.js's send words", () => {
  const control = (text, attributes = {}) => ({ tagName: "BUTTON", textContent: text, getAttribute: (name) => attributes[name] ?? null });
  const page = (...controls) => ({ querySelectorAll: () => controls });

  assert.equal(showsSend(page(control("Suivant"), control("", { "aria-label": "Soumettre ma candidature" }))), true);
  assert.equal(showsSend(page(control("Suivant"), control("Enregistrer"))), false);
});

test("a Workday-like sign-in page: google clicks its control once, sign_in clicks nothing, and the tab's next load fills the form", async () => {
  const known = { tabs: null };
  const fake = env({ answers: [GOOGLE, SIGN_IN, FILL(FIRST), DONE], signIn: signInPage(), known });
  await fake.run();
  assert.equal(fake.of("/api/browser/code-fills/42")[0][1].google_sign_in, true);
  assert.deepEqual([fake.signIn.google.clicks, fake.of("/api/browser/code-fills/42/google")], [1, [["/api/browser/code-fills/42/google", { tab_id: 7 }]]]);

  await resumeCodeFills(7, fake.fetch, fake.chrome, fake.wait, known); // back from Google, still on the sign-in page
  assert.deepEqual([fake.signIn.google.clicks, fake.of("fill")], [1, []]);

  fake.signIn.gone = true; // signed in: the form shows
  await resumeCodeFills(7, fake.fetch, fake.chrome, fake.wait, known);
  assert.equal(fake.of("/api/browser/code-fills/42").at(-2)[1].google_sign_in, false);
  assert.deepEqual([fake.signIn.google.clicks, fake.filled()], [1, [{ tab_id: 7, actions: [{ field: 0, label: "Prénom", outcome: "held" }] }]]);
});

test("a tab on accounts.google.com: the loop runs no script in it", async () => {
  const known = { tabs: { 7: { ...ENTRY, allowedHosts: undefined } } }; // even with no hosts to hold it
  const fake = env({ answers: [FILL(FIRST)], signIn: signInPage(), known });
  fake.tab.url = "https://accounts.google.com/v3/signin/identifier?flowName=GlifWebSignIn";
  await fake.run();
  await resumeCodeFills(7, fake.fetch, fake.chrome, fake.wait, known);
  assert.deepEqual([fake.of("read"), fake.of("google"), fake.of("fill"), fake.calls.length], [[], [], [], 0]);
});

test("a Google control gone before the click: nothing is clicked nor posted, and the next read decides again", async () => {
  const fake = env({ answers: [GOOGLE, DONE], signIn: signInPage() });
  fake.state.onLock = () => { fake.signIn.gone = true; }; // as the lock is set, after applAI answered
  await fake.run();
  assert.deepEqual([fake.signIn.google.clicks, fake.of("/api/browser/code-fills/42/google")], [0, []]);
  assert.deepEqual(fake.of("/api/browser/code-fills/42").map(([, read]) => read.google_sign_in), [true, false]);
});

test("a click applAI refuses, or cannot keep, is never made", async () => {
  for (const refuse of [(fake) => { fake.state.google = 409; }, (fake) => { fake.state.onLock = () => { fake.state.down = true; }; }]) {
    const fake = env({ answers: [GOOGLE, GOOGLE], signIn: signInPage() });
    refuse(fake);
    await fake.run();
    assert.deepEqual([fake.signIn.google.clicks, fake.of("/api/browser/code-fills/42").length], [0, 1]);
  }
});

test("a Google control is Workday's, else a button or link labelled to sign in or continue with Google", () => {
  for (const label of ["Sign in with Google", "Continue with Google", "Se connecter avec Google", "Continuer avec Google"]) {
    const page = signInPage(labelled(label), false);
    assert.equal(googleSignIn(page, true), true, label);
    assert.equal(page.google.clicks, 1, label);
  }
  const aria = signInPage(labelled("", { "aria-label": "Continuer avec Google" }), false);
  assert.equal(googleSignIn(aria, false), true);
  assert.equal(aria.google.clicks, 0); // read only
  assert.equal(googleSignIn(signInPage(labelled("Google Workspace"), false), true), false);
});

test("two applications ask for a tab: each opens, not active, in the ApplAI group, is posted, and its loop starts", async () => {
  const fake = env({ answers: [DONE, DONE], locks: [], asked: ASKED });
  await fake.open();
  await settle();

  const tabs = [...fake.opened.values()].map(({ url, active, groupId, open }) => ({ url, active, groupId, open }));
  assert.deepEqual(tabs, ASKED.map(({ url }) => ({ url, active: false, groupId: 5, open: true })));
  assert.deepEqual(fake.tabsPosted(), [["/api/browser/code-fills/42/tab", 100], ["/api/browser/code-fills/43/tab", 101]]);
  assert.deepEqual(fake.readsPosted(), [["/api/browser/code-fills/42", 100], ["/api/browser/code-fills/43", 101]]);
});

test("a tab post answered 409, or lost as applAI stops: the tab just opened is closed, no loop starts; the next round opens one", async () => {
  for (const status of [409, 0]) {
    const fake = env({ answers: [DONE], locks: [], asked: [ASKED[0]] });
    fake.state.tabStatus = status;
    await fake.open();
    await settle();
    assert.deepEqual([fake.of("remove"), fake.opened.get(100).open, fake.readsPosted()], [[["remove", 100]], false, []]);

    fake.state.tabStatus = 202; // applAI still lists it: the next round opens one tab, posted once
    await fake.open();
    await settle();
    assert.deepEqual([fake.tabsPosted().at(-1), [...fake.opened.values()].filter((tab) => tab.open).length], [["/api/browser/code-fills/42/tab", 101], 1]);
    assert.deepEqual(fake.readsPosted(), [["/api/browser/code-fills/42", 101]]);
  }
});

test("applAI unreachable: no tab opens", async () => {
  const fake = env({ answers: [], locks: [], asked: ASKED });
  fake.state.down = true;
  await fake.open();
  assert.equal(fake.opened.size, 0);
});

const RESUMED = (tab_id) => [{ application_id: 42, url: FORM, front: true, tab_id }];

test("resumed on a sign-in page, in its own tab or a new one: it comes to the front, Google is clicked once, and once signed in the fill goes on there", async () => {
  for (const [tab, own] of [[7, 7], [100, null]]) {
    const locks = [{ ...LOCK, tab_id: tab }], known = { tabs: own ? { 7: ENTRY } : {} };
    const fake = env({ answers: [GOOGLE, FILL(FIRST), DONE], locks, known, asked: RESUMED(own), signIn: signInPage() });
    await fake.open();
    await settle();
    assert.deepEqual([fake.tabsPosted(), fake.opened.size], [[["/api/browser/code-fills/42/tab", tab]], own ? 0 : 1]);
    assert.deepEqual([fake.shown(), fake.signIn.google.clicks, fake.typed], [[["active", tab], ["focused", 4]], 1, []]);

    await fake.load(tab); // signed in: the tab loads the form
    assert.deepEqual([fake.signIn.google.clicks, fake.typed, fake.filled().map(({ tab_id }) => tab_id)], [1, [0], [tab]]);
  }
});

test("resumed on a sign-in page with no Google: nothing is clicked, and once the candidate signed in the fill goes on there", async () => {
  const fake = env({ answers: [SIGN_IN, FILL(FIRST), DONE], known: { tabs: { 7: ENTRY } }, asked: RESUMED(7) });
  await fake.open();
  await settle();
  assert.deepEqual([fake.shown(), fake.typed, fake.of("click")], [[["active", 7], ["focused", 4]], [], []]);
  await fake.load(7);
  assert.deepEqual([fake.typed, fake.opened.size], [[0], 0]);
});

test("resumed, its form filled in its tab, an agent at work there, or gone to another site: shown, nothing read, typed nor posted but the tab", async () => {
  const cases = [[{ send: "candidate" }, FORM], [{ working: true }, FORM], [{ copilot: undefined }, FORM], [{}, "https://www.example.org/"]];
  for (const [lock, url] of cases) {
    const fake = env({ answers: [], locks: [{ ...LOCK, ...lock }], known: { tabs: { 7: ENTRY } }, asked: RESUMED(7), url });
    await fake.open();
    await settle();
    assert.deepEqual([fake.shown(), fake.tabsPosted().length], [[["active", 7], ["focused", 4]], 1]);
    assert.deepEqual([fake.readsPosted(), fake.typed, fake.of("read"), fake.opened.size, fake.tab.url], [[], [], [], 0, url]);
  }
});

test("the minute's alarm and a wake from applAI's page at once: one tab per application; a wake from another page opens none", async () => {
  const fake = env({ answers: [DONE, DONE], locks: [], asked: ASKED }), listeners = {}, real = { chrome: globalThis.chrome, fetch: globalThis.fetch };
  const on = (name) => ({ addListener: (listener) => { listeners[name] = listener; } });
  const runtime = { ...fake.chrome.runtime, id: "applai", getURL: (path) => `chrome-extension://applai/${path}`, onMessage: on("message") };
  [globalThis.chrome, globalThis.fetch] = [{ ...fake.chrome, runtime, alarms: { onAlarm: on("alarm") }, tabs: { ...fake.chrome.tabs, onUpdated: on("updated") } }, fake.fetch];
  try {
    await import("./code_fill.js?wake");
    listeners.message({ type: "applai-wake" }, { id: "applai", url: "https://www.example.org/" });
    await settle();
    assert.equal(fake.opened.size, 0);

    listeners.alarm({ name: READ });
    listeners.message({ type: "applai-wake" }, { id: "applai", url: `${APPLAI}/review` });
    await settle();
    assert.deepEqual(fake.tabsPosted(), [["/api/browser/code-fills/42/tab", 100], ["/api/browser/code-fills/43/tab", 101]]);
    assert.equal(fake.opened.size, 2);
  } finally { [globalThis.chrome, globalThis.fetch] = [real.chrome, real.fetch]; }
});

// The panel's « Joindre ici » (#1093): the page's file slot (field 2, « CV ") gets applAI's file by its name.
const HELD = { ...ENTRY, reads: true }; // lock.js lets reads through: the candidate's turn
const attach = (fake, slot = "cv", entry = ENTRY, tab = 7) => {
  fake.known.tabs = { 7: entry };
  return attachFile(42, tab, slot, 2, "CV", fake.fetch, fake.chrome, fake.known);
};

test("« Joindre ici »: the file is fetched and attached to the slot read, in a tab in reads mode; nothing clicked or posted", async () => {
  const fake = env({ answers: [] });
  assert.equal(await attach(fake, "cv", HELD), "attached");

  const [, fields, files] = fake.of("fill")[0];
  assert.deepEqual(fields, [2]);
  assert.equal(files[CV.value].name, "Camille_Martin_CV.pdf");
  assert.deepEqual(fake.calls.filter(([kind]) => ["click", "wait"].includes(kind) || /code-fills|filled|sent/.test(kind)), []);
});

test("« Joindre ici » while a loop runs in the tab, in another application's tab, with an agent working, lifted or off its hosts: refused, nothing typed", async () => {
  let release = () => {};
  const busy = env({ answers: [new Promise((resolve) => { release = () => resolve(DONE); })] }); // applAI has not answered the loop's read
  busy.known.tabs = { 7: ENTRY };
  const loop = startCodeFill(42, 7, busy.fetch, busy.chrome, busy.wait, busy.known);
  await settle();
  assert.equal(await attach(busy), "refused");
  release();
  await loop;
  assert.equal(await attach(busy), "attached"); // the loop over, the same click goes through

  const other = env({ answers: [] });
  for (const entry of [{ ...ENTRY, applicationId: 43 }, { ...ENTRY, working: true }, { ...ENTRY, lifted: true }, { ...ENTRY, copilot: false }, null]) {
    assert.equal(await attach(other, "cv", entry), "refused");
  }
  other.tab.url = "https://www.example.org/elsewhere";
  assert.equal(await attach(other), "refused");
  assert.equal(await attach(other, "cv", ENTRY, 8), "refused"); // a tab closed
  assert.deepEqual([busy.of("fill").length, other.of("fill")], [1, []]);
});

test("« Joindre ici » while a loop or an agent starts during the file's fetch: refused, nothing typed; the next click attaches", async () => {
  for (const start of [(fake) => startCodeFill(42, 7, fake.fetch, fake.chrome, fake.wait, fake.known), (fake) => { fake.known.tabs = { 7: { ...ENTRY, working: true } }; }]) {
    const fake = env({ answers: [DONE] }), fetched = fake.fetch;
    let started, once = false;
    fake.fetch = async (url, options) => {
      if (url.endsWith("/files/cv") && !once) [once, started] = [true, start(fake)];
      return fetched(url, options);
    };
    assert.equal(await attach(fake), "refused");
    assert.equal(fake.of("fill").length, 0);
    await started;
    fake.known.tabs = { 7: ENTRY };
    assert.equal(await attach(fake), "attached");
  }
});

test("« Joindre ici » on a file applAI cannot serve: file_not_served, nothing typed; the same click later, once served, attaches", async () => {
  const fake = env({ answers: [] });
  assert.equal(await attach(fake, "cover_letter"), "file_not_served");
  assert.equal(fake.of("fill").length, 0);
  assert.equal(await attach(fake, "cv"), "attached");
});

test("« Joindre ici » on a slot the page no longer has at that place: not_held", async () => {
  const fake = env({ answers: [], outcomes: { 2: "not_held" } });
  assert.equal(await attach(fake), "not_held");
});

test("« Joindre ici »'s message is answered for the side panel only: a tab's script, the popup or another extension get no answer", async () => {
  const fake = env({ answers: [] }), listeners = {}, real = { chrome: globalThis.chrome, fetch: globalThis.fetch };
  const on = (name) => ({ addListener: (listener) => { listeners[name] = listener; } });
  const runtime = { ...fake.chrome.runtime, id: "applai", getURL: (path) => `chrome-extension://applai/${path}`, onMessage: on("message") };
  [globalThis.chrome, globalThis.fetch] = [{ ...fake.chrome, runtime, alarms: { onAlarm: on("alarm") }, tabs: { ...fake.chrome.tabs, onUpdated: on("updated") } }, fake.fetch];
  lastLocks.tabs = { 7: ENTRY };
  const message = { type: "applai-attach", applicationId: 42, tabId: 7, slot: "cv", index: 2, label: "CV" };
  const answer = (sender, body = message) => new Promise((resolve) => { if (listeners.message(body, sender, resolve) !== true) resolve(undefined); });
  try {
    await import("./code_fill.js?attach");
    const panel = { id: "applai", url: "chrome-extension://applai/panel.html" };
    for (const sender of [{ ...panel, tab: { id: 7 } }, { ...panel, url: "chrome-extension://applai/popup.html" }, { ...panel, id: "other" }]) {
      assert.equal(await answer(sender), undefined);
    }
    assert.equal(await answer(panel, { ...message, index: "2" }), undefined);
    assert.equal(fake.of("fill").length, 0);
    assert.equal(await answer(panel), "attached");
    assert.equal(fake.of("fill").length, 1);
  } finally { [globalThis.chrome, globalThis.fetch, lastLocks.tabs] = [real.chrome, real.fetch, null]; }
});
