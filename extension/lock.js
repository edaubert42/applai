// The send lock of a filling agent's tab (ADR 0011): a content script in every page and frame, at
// document_start (manifest.json). Until the candidate's final validation, it cancels, in the
// capture phase on window, before the site's own handlers, every submit event, and every click,
// press or Enter on a control whose own label holds a send word, as turnPage's SEND (pages.js).
// It is on at once, while the tab's lock is unknown, and goes off only when the service worker
// answers that the tab is not locked (background.js); a page that never gets an answer stays
// locked. Run again by the service worker on a tab it locks, it asks again; unlockPage turns it
// off when final validation lifts the lock. One exception: on LinkedIn, a control in no form
// whose only send words are « Postuler » or « Apply » opens Easy Apply's dialog, and passes.
// Classic script, no import: Chrome runs it in the extension's own world, out of the page's reach.
(() => {
  const lock = (globalThis.applaiSendLock ??= { state: "unknown", asks: 0, installed: false });
  const ask = () => {
    const asked = ++lock.asks;
    lock.state = "unknown";
    try {
      chrome.runtime.sendMessage({ type: "applai-lock" }).then((answer) => {
        if (lock.asks === asked) lock.state = answer?.locked === false ? "free" : "locked";
      }, () => { /* no service worker: it stays on */ });
    } catch { /* orphaned by an extension reload: it stays on until the page reloads */ }
  };
  if (lock.installed) {
    if (lock.state !== "locked") ask();
    return;
  }
  lock.installed = true;
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/g;
  const OPENS = ["postuler", "apply"];
  const CONTROL = 'button, input[type="submit"], input[type="button"], input[type="image"], a, [role="button"]';
  const fold = (text) =>
    (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const labels = (el) =>
    [el.tagName === "INPUT" ? el.value : el.textContent, el.getAttribute("aria-label"), el.getAttribute("title")]
      .map(fold).filter(Boolean);
  const onLinkedIn = () => location.hostname === "linkedin.com" || location.hostname.endsWith(".linkedin.com");
  const sends = (event) => {
    const target = event.composedPath?.()[0] ?? event.target; // inside an open shadow root too
    const control = typeof target?.closest === "function" ? target.closest(CONTROL) : null;
    if (!control) return false;
    const words = labels(control).flatMap((label) => label.match(SEND) ?? []);
    if (!words.length) return false;
    return !(onLinkedIn() && !control.closest("form") && words.every((word) => OPENS.includes(word)));
  };
  const guard = (event) => {
    if (lock.state === "free") return;
    if (event.type.startsWith("key") && event.key !== "Enter") return;
    if (event.type === "submit" || sends(event)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  };
  const EVENTS = ["submit", "click", "dblclick", "auxclick", "mousedown", "mouseup", "pointerdown", "pointerup",
    "touchstart", "touchend", "keydown", "keypress", "keyup"];
  for (const type of EVENTS) window.addEventListener(type, guard, { capture: true, passive: false });
  ask();
})();
