// The send lock of a filling agent's tab (ADR 0011): a content script in every page and frame, at
// document_start (manifest.json). Until the candidate's final validation, it cancels, in the
// capture phase on window, before the site's own handlers, every submit event, and every click,
// press or Enter on a control whose own label holds a send word.
// It is on at once, while the tab's lock is unknown, and goes off only when the service worker
// answers that the tab is not locked (background.js). A worker that crashed never answers: past
// ANSWER_MS, or when Chrome cannot reach it, the locks it stored decide (ADR 0025): with no tab an agent
// may be in, sends pass; else, or unread, the page stays locked. A late answer still decides.
// Run again by the service worker on a tab it locks, it asks again; unlockPage turns it
// off when final validation lifts the lock. Two exceptions, both open the form and never send: on
// LinkedIn, a control in no form whose only send words are « Postuler » or « Apply » opens Easy
// Apply's dialog; a plain link (a[href], no role) in no form, to another page, on the hosts the
// worker's answer gives (the application's allowed hosts), from a page on them, navigates.
// In a copilot tab code fills ({locked: true, copilot: true}), a form with a password field and
// no file field, a sign-in, submits; it sends no application (ADR 0020). An agent's tab is unchanged.
// No agent works there, so a trusted event is the candidate's (ADR 0024): never cancelled, nor the
// submit or click it causes (byCandidate), and it is reported as on a tab ready for them. A script's
// own stays cancelled. While an agent works, the answer has no copilot: every send is cancelled. Once a
// page, a trusted click or Enter cancelled, or the submit it caused, is told to the worker, which says
// why in the page (send_lock.js's sayCancelled, ADR 0026); a script's never is.
// On a copilot tab ready for the candidate (ADR 0014, {locked: true, reads: true}), it never
// cancels events, preloads forms.js, and reads fields on next-page controls, sends and pagehide.
// Classic script, no import: Chrome runs it in the extension's own world, out of the page's reach.
(() => {
  const lock = (globalThis.applaiSendLock ??= { state: "unknown", asks: 0, late: document.readyState !== "loading", installed: false, readForm: null, loading: false, hosts: [] });
  const LIFTED = "applai-lock-lifted";
  const loadForms = () => {
    if (lock.readForm || lock.loading) return;
    lock.loading = true;
    try {
      const url = chrome?.runtime?.getURL?.("forms.js");
      if (url) import(url).then((mod) => { lock.readForm = mod.readForm ?? null; }, () => {});
    } catch { /* forms.js unavailable */ }
  };
  const ANSWER_MS = 2_000; // Chrome starts a stopped worker in less
  // Whether no lock the worker stored may be this tab's, which only it can tell: each is lifted, or the candidate's.
  const noneStored = async () => {
    try {
      const kept = await chrome.storage.local.get("send-locks"); // LOCKS_KEY (background/send_lock.js)
      return Object.values(kept["send-locks"] ?? {}).every((entry) => entry?.lifted || entry?.reads);
    } catch { return false; } // unreadable, or the extension was reloaded
  };
  const ask = () => {
    const asked = ++lock.asks;
    let answered = false;
    const silent = async () => {
      const free = await noneStored();
      if (answered || lock.asks !== asked || lock.state === "free") return; // freed: a second read changes nothing
      lock.state = free ? "free" : "locked";
      if (free && lock.late) window.dispatchEvent(new Event(LIFTED));
    };
    if (lock.state === "free") lock.state = "unknown";
    lock.hosts = []; // until answered: no link passes, no sign-in submits
    lock.copilot = false;
    try {
      chrome.runtime.sendMessage({ type: "applai-lock" }).then((answer) => {
        if (lock.asks !== asked) return;
        if (typeof answer?.locked !== "boolean") return void silent(); // another page of the extension's took the question
        answered = true;
        lock.state = answer?.locked === false ? "free" : answer?.reads ? "reads" : "locked";
        lock.hosts = Array.isArray(answer?.hosts) ? answer.hosts.filter((host) => typeof host === "string") : [];
        lock.copilot = answer?.copilot === true;
        if (lock.state === "reads" || lock.copilot) { loadForms(); lock.guardTrees?.(document); }
        if (lock.late && lock.state !== "locked") window.dispatchEvent(new Event(LIFTED));
      }, silent);
      setTimeout(silent, ANSWER_MS);
    } catch { if (lock.asks === asked) lock.state = "locked"; }
  };
  if (lock.installed) { ask(); return; }
  lock.installed = true;
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/g;
  const NEXT = /\b(suivant|next|continuer|continue)\b/;
  const OPENS = ["postuler", "apply"];
  const UNTYPED = ["hidden", "submit", "button", "reset", "image"];
  const CONTROL = 'button, input[type="submit"], input[type="button"], input[type="image"], a, [role="button"]';
  const fold = (text) =>
    (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  // The text as shown: a web component's button holds a slot, its label outside the shadow root.
  const textOf = (node) => {
    if (node.nodeType === Node.TEXT_NODE) return node.data;
    if (["style", "script"].includes(node.localName)) return ""; // a component's own, never shown
    const slotted = node.tagName === "SLOT" ? node.assignedNodes() : [];
    return [...(slotted.length ? slotted : (node.shadowRoot ?? node).childNodes)].map(textOf).join("");
  };
  const labels = (el) =>
    [el.tagName === "INPUT" ? el.value : textOf(el), el.getAttribute("aria-label"), el.getAttribute("title")]
      .map(fold).filter(Boolean);
  const onLinkedIn = () => location.hostname === "linkedin.com" || location.hostname.endsWith(".linkedin.com");
  const controlOf = (event) => {
    const path = event.composedPath?.() ?? [event.target]; // through every open shadow root
    return path.find((el) => typeof el?.matches === "function" && el.matches(CONTROL)) ?? null;
  };
  const controlSends = (control) => {
    if (!control) return false;
    const words = labels(control).flatMap((label) => label.match(SEND) ?? []);
    if (!words.length) return false;
    return !(onLinkedIn() && !control.closest("form") && words.every((word) => OPENS.includes(word)));
  };
  // A plain link in no form, to another page on the answer's hosts, from a page on them: it opens the form.
  const opensForm = (control) => {
    if (!control?.matches("a[href]:not([role])") || control.closest("form") || typeof control.href !== "string") return false;
    try {
      const to = new URL(control.href), here = new URL(location.href);
      const page = (url) => url.origin + url.pathname + url.search;
      return /^https?:$/.test(to.protocol) && [to.hostname, here.hostname].every((host) => lock.hosts.includes(host))
        && page(to) !== page(here);
    } catch { return false; }
  };
  // A sign-in form in a copilot tab: a password field and no file field, its own or associated.
  const signsIn = (form) => {
    const types = lock.copilot && form?.elements ? [...form.elements].map((el) => el.type) : [];
    return types.includes("password") && !types.includes("file");
  };
  // The form a control or an event's target is in, its own or out of any shadow root; else null.
  const formOf = (el) => {
    for (let at = el; at; at = at.assignedSlot ?? at.parentElement ?? at.getRootNode?.().host) {
      if (at.localName === "form") return at;
      if (at.form) return at.form;
    }
    return null;
  };
  // What the candidate's event causes: all its own handlers do (acting), then, for a site that checks
  // or uploads first, a submit or a click in the same form as the button they pressed (cause). A
  // field clicked, another form's button or one in no form causes nothing later. A submit proves nothing by its
  // own isTrusted: a script's is trusted too.
  const SENDING_MS = 60_000, OTHER_MS = 5_000; // a CV may take a minute to go; another button's work, less
  let acting = false, cause = null;
  const byCandidate = (event, control) => {
    const submits = event.type === "submit", names = controlSends(control) || controlNexts(control);
    if (event.isTrusted && !submits) {
      if (!acting) setTimeout(() => { acting = false; });
      acting = true;
      const field = event.composedPath().find((el) => el.matches?.("input, select, textarea, button"));
      const enters = event.type === "keydown" && field?.localName === "input"; // Enter submits its form
      if (control || enters) {
        const long = enters || names || control.type === "submit" || control.type === "image";
        cause = { form: formOf(control ?? field), until: Date.now() + (long ? SENDING_MS : OTHER_MS) };
      }
      return true;
    }
    if (acting) return true;
    if (!cause || Date.now() > cause.until) return false;
    return Boolean(cause.form) && cause.form === formOf(submits ? event.target : control);
  };
  const controlNexts = (control) =>
    Boolean(control) && !controlSends(control) && labels(control).some((label) => NEXT.test(label));
  const pick = ({ label, value, file }) => ({
    label, ...(value !== undefined ? { value } : {}), ...(file !== undefined ? { file } : {}),
  });
  const readFields = (kept = pick) => {
    if (typeof lock.readForm !== "function") return Promise.reject(new Error("forms_not_loaded"));
    try {
      return Promise.resolve(lock.readForm(document, false, true)).then((raw) => {
        if (!Array.isArray(raw)) throw new Error("invalid_fields");
        return raw.map(kept);
      });
    } catch (error) { return Promise.reject(error); }
  };
  const notify = (message) => {
    try { chrome.runtime.sendMessage(message)?.catch?.(() => {}); } catch { /* orphaned */ }
  };
  let lastSendAt = 0, lastNextAt = 0;
  const emitNext = () => {
    const now = Date.now();
    if (now - lastNextAt < 500) return;
    lastNextAt = now;
    readFields().then((fields) => notify({ type: "applai-copilot-fields", fields }), () => {});
  };
  // « Postuler » alone may only open the form: with no field in its form, shadow roots and slots
  // included, it is no send. Nor in no form, on a page that shows no file asked and no address filled out
  // of any form, before a text is typed, with one or a ticked box still there: the rest may be its own.
  const CHOICES = ["checkbox", "radio", "select"], SEARCH = '[type="search"], [role="searchbox"], [role="search"], search, [name="q"]';
  let typed = false; // since the page loaded, outside a search: a redrawn field is still typed
  window.addEventListener("input", (event) => {
    const path = event.composedPath();
    typed ||= path[0].matches?.("input, textarea") && !CHOICES.includes(path[0].type) && !path.some((el) => el.matches?.(SEARCH));
  }, true);
  const inputs = (node) => (node.matches?.("input, select, textarea") && !UNTYPED.includes(node.type) ? [node]
    : [...((node.localName === "slot" && node.assignedElements().length && node.assignedElements()) || (node.shadowRoot ?? node).children || [])].flatMap(inputs));
  const address = (el) => ["email", "tel"].includes(el.type) && el.value && el.checkVisibility?.() !== false && !formOf(el);
  const opensOnly = (control, fields) => {
    if (!labels(control).flatMap((label) => label.match(SEND) ?? []).every((word) => OPENS.includes(word))) return false;
    const form = formOf(control);
    if (form) return ![...form.elements, form].some((node) => inputs(node).length);
    return !inputs(document).some(address)
      && !fields.some(({ type, value }) => type === "file" || (typed && type !== "select" && [value].flat().some(Boolean)));
  };
  const emitSend = (control) => {
    const now = Date.now();
    if (now - lastSendAt < 500) return;
    lastSendAt = now;
    const url = location.href, beforeText = (document.body?.innerText ?? "").replace(/\s+/g, " ");
    readFields((field) => field).then(
      (fields) => (lock.state === "locked" && opensOnly(control, fields)) || notify({ type: "applai-copilot-send", fields: fields.map(pick), readError: false, url, beforeText }),
      () => notify({ type: "applai-copilot-send", fields: null, readError: true, url, beforeText }),
    );
  };
  let pressed = false, told = false; // a trusted event is being handled; the worker was told of a click cancelled
  const guard = (event) => {
    if (lock.state === "free" || (event.type.startsWith("key") && event.key !== "Enter")) return;
    const submits = event.type === "submit", control = submits ? event.submitter : controlOf(event);
    if (event.isTrusted && !submits && !pressed) {
      pressed = true;
      setTimeout(() => { pressed = false; });
    }
    if (lock.copilot) event.composedPath().forEach((node) => node.host && guardTrees(node.host));
    const passes = (lock.copilot || lock.state === "reads") && byCandidate(event, control);
    if (passes) lock.passed = event; // a fill under way lets it through too (fill.js)
    if (lock.state !== "reads") {
      const signs = signsIn(submits ? event.target : control?.closest("form"));
      if (!passes && !signs && (submits || (controlSends(control) && !opensForm(control)))) {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (pressed && !told && lock.state === "locked" && ["submit", "click", "keydown"].includes(event.type)) {
          told = true;
          notify({ type: "applai-lock-cancelled" });
        }
      }
      if (!passes || signs || opensForm(control)) return;
    }
    if (!submits && event.type !== "click" && event.type !== "keydown") return;
    const sends = controlSends(control), nexts = controlNexts(control);
    if (passes && (sends || nexts)) lock.left = (lock.left ?? 0) + 1; // the fill of this page stops (fill.js)
    if (nexts) emitNext();
    else if (sends && !(submits && Date.now() - lastNextAt < 500)) emitSend(control);
  };
  // A submit in a shadow root is heard there only: each is guarded, one drawn later once the page
  // changes, where the candidate's own clicks pass and only a script's submit is left to cancel.
  const trees = new WeakSet(), watch = new MutationObserver((changes) =>
    changes.forEach(({ addedNodes }) => addedNodes.forEach(guardTrees)));
  const guardTrees = (node) => {
    if (node.nodeType === Node.DOCUMENT_NODE) watch.observe(node, { childList: true, subtree: true });
    for (const { shadowRoot: tree } of [node, ...(node.querySelectorAll?.("*") ?? [])]) {
      if (!tree || trees.has(tree)) continue;
      trees.add(tree);
      tree.addEventListener("submit", guard, true);
      watch.observe(tree, { childList: true, subtree: true });
      guardTrees(tree);
    }
  };
  lock.guardTrees = guardTrees; // run again, this script only asks (above)
  // shortcut: a component defined after the page loaded changes no tree: heard from the first event in it.
  window.addEventListener("load", () => { if (lock.copilot) guardTrees(document); });
  // The page is left: what the candidate typed is saved, never delaying the navigation.
  window.addEventListener("pagehide", () => {
    if (lock.state === "reads") readFields().then((fields) => notify({ type: "applai-copilot-saved", fields }), () => {});
  });
  const EVENTS = ["submit", "click", "dblclick", "auxclick", "mousedown", "mouseup", "pointerdown", "pointerup",
    "touchstart", "touchend", "keydown", "keypress", "keyup"];
  for (const type of EVENTS) window.addEventListener(type, guard, { capture: true, passive: false });
  // Reloading the extension leaves the lock of the one before in the page, cut off from any worker:
  // it would cancel the authorized send for ever. It goes off when the new extension says the tab is
  // no longer locked (LIFTED, or unlockPage), and not before: it runs ahead of the page's own
  // handlers, the new lock after them. Only a lock put on a page already loaded says so (late).
  window.addEventListener(LIFTED, () => {
    if (!chrome.runtime?.id) [lock.asks, lock.state] = [lock.asks + 1, "free"];
  });
  ask();
})();
