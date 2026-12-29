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
  // Any lock kept may be this tab's, which only the worker can tell: one lifted, or the candidate's, aside.
  const unanswered = (asked) => {
    try {
      chrome.storage.local.get("send-locks").then((kept) => { // LOCKS_KEY (background/send_lock.js)
        const theirs = Object.values(kept["send-locks"] ?? {}).every((entry) => entry?.lifted || entry?.reads);
        if (theirs && lock.asks === asked && lock.state === "unknown") lock.state = "free";
      }).catch(() => {}); // unreadable: it stays locked
    } catch { /* the extension was reloaded: it stays locked */ }
  };
  const ask = () => {
    const asked = ++lock.asks;
    const silent = () => {
      if (lock.asks !== asked) return;
      lock.state = "unknown";
      unanswered(asked);
    };
    if (lock.state === "free") lock.state = "unknown";
    lock.hosts = []; // until answered: no link passes, no sign-in submits
    lock.copilot = false;
    try {
      chrome.runtime.sendMessage({ type: "applai-lock" }).then((answer) => {
        if (lock.asks !== asked) return;
        if (typeof answer?.locked !== "boolean") return silent(); // another page of the extension's took the question
        lock.state = answer?.locked === false ? "free" : answer?.reads ? "reads" : "locked";
        lock.hosts = Array.isArray(answer?.hosts) ? answer.hosts.filter((host) => typeof host === "string") : [];
        lock.copilot = answer?.copilot === true;
        if (lock.state === "reads") loadForms();
        if (lock.late && lock.state !== "locked") window.dispatchEvent(new Event(LIFTED));
      }, silent);
      setTimeout(unanswered, ANSWER_MS, asked);
    } catch { if (lock.asks === asked) lock.state = "locked"; }
  };
  if (lock.installed) { ask(); return; }
  lock.installed = true;
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/g;
  const NEXT = /\b(suivant|next|continuer|continue)\b/;
  const OPENS = ["postuler", "apply"];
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
  const controlNexts = (control) =>
    Boolean(control) && !controlSends(control) && labels(control).some((label) => NEXT.test(label));
  const pick = ({ label, value, file }) => ({
    label, ...(value !== undefined ? { value } : {}), ...(file !== undefined ? { file } : {}),
  });
  const readFields = () => {
    if (typeof lock.readForm !== "function") return Promise.reject(new Error("forms_not_loaded"));
    try {
      return Promise.resolve(lock.readForm(document, false, true)).then((raw) => {
        if (!Array.isArray(raw)) throw new Error("invalid_fields");
        return raw.map(pick);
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
  const emitSend = () => {
    const now = Date.now();
    if (now - lastSendAt < 500) return;
    lastSendAt = now;
    const url = location.href, beforeText = (document.body?.innerText ?? "").replace(/\s+/g, " ");
    readFields().then(
      (fields) => notify({ type: "applai-copilot-send", fields, readError: false, url, beforeText }),
      () => notify({ type: "applai-copilot-send", fields: null, readError: true, url, beforeText }),
    );
  };
  const guard = (event) => {
    if (lock.state === "free") return;
    if (lock.state !== "reads") {
      if (event.type.startsWith("key") && event.key !== "Enter") return;
      const control = event.type === "submit" ? null : controlOf(event);
      if (signsIn(event.type === "submit" ? event.target : control?.closest("form"))) return;
      if (event.type === "submit" || (controlSends(control) && !opensForm(control))) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
      return;
    }
    if (event.type === "submit") {
      if (controlNexts(event.submitter)) emitNext();
      else if (controlSends(event.submitter) && Date.now() - lastNextAt >= 500) emitSend();
      return;
    }
    if (event.type !== "click" && !(event.type === "keydown" && event.key === "Enter")) return;
    const control = controlOf(event);
    if (controlSends(control)) emitSend();
    else if (controlNexts(control)) emitNext();
  };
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
