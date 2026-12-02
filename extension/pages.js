// The page turner the extension runs in a form's tab (chrome.scripting.executeScript) on a form
// spread over pages at one URL. Code alone decides what it clicks, never an agent (ADR 0003):
// a page with a button whose label holds a send word, or a review page, is the final page and
// nothing is clicked there ("final"). Else the first enabled button whose every label is on
// the allowlist is the next page's ("next"), clicked when click is true, with every submit it
// starts cancelled; none is a page that cannot be turned ("none"). Chrome injects this function
// alone, so everything it uses is inside it. Tested on fictional pages: frontend/src/extension-pages.test.ts.
export function turnPage(click = false, root = document) {
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/;
  const REVIEW = /\b(relecture|review)\b/;
  const ALLOWED = ["suivant", "continuer", "enregistrer et continuer", "next", "continue", "save and continue"];
  const fold = (text) =>
    (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const shown = (el) => !el.hidden && el.getAttribute("aria-hidden") !== "true" && el.checkVisibility?.() !== false;
  const labels = (el) =>
    [el.tagName === "INPUT" ? el.value : el.textContent, el.getAttribute("aria-label"), el.getAttribute("title")]
      .map(fold).filter(Boolean);
  const buttons = [...root.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]')].filter(shown);
  const headings = [...root.querySelectorAll('h1, h2, h3, [role="heading"]')].filter(shown);
  if (buttons.some((b) => labels(b).some((label) => SEND.test(label))) || headings.some((h) => REVIEW.test(fold(h.textContent)))) {
    return "final";
  }
  const next = buttons.find((b) => !b.disabled && b.getAttribute("aria-disabled") !== "true" &&
    labels(b).length && labels(b).every((label) => ALLOWED.includes(label)));
  if (!next) return "none";
  if (!click) return "next";
  // The site's own handlers still run; a submit the click starts never leaves the page (ADR 0003).
  const win = root.defaultView ?? globalThis;
  const FormProto = (win.HTMLFormElement ?? HTMLFormElement).prototype;
  const cancel = (event) => event.preventDefault();
  const submit = FormProto.submit;
  win.addEventListener("submit", cancel, true);
  FormProto.submit = () => {};
  try {
    next.click();
  } finally {
    win.removeEventListener("submit", cancel, true);
    FormProto.submit = submit;
  }
  return "next";
}

// The « Postuler » click the extension runs once on an offer page that holds no form URL
// (background.js), to see where it lands. Code alone decides what it clicks (ADR 0003): the first
// shown, enabled link or button labeled Postuler, Candidater or Apply, never a type=submit one,
// never one inside a <form>, never one whose label holds a send word. A control that shows a
// block of the page (a link to #id, or aria-controls) is followed by a click on the first such
// control inside that block: 2 clicks at most. Any submit a click starts is cancelled. It fills
// nothing. "clicked", or "none" when nothing was clicked. Chrome injects it alone. Tested on
// fictional pages: frontend/src/extension-pages.test.ts.
export function clickApply(root = document) {
  const APPLY = /\b(postuler|candidater|apply)\b/;
  const SEND = /\b(send|envoyer|soumettre|submit|confirmer|confirm|valider|validate)\b/;
  const fold = (text) =>
    (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const shown = (el) => !el.hidden && el.getAttribute("aria-hidden") !== "true" && el.checkVisibility?.() !== false;
  const labels = (el) =>
    [el.tagName === "INPUT" ? el.value : el.textContent, el.getAttribute("aria-label"), el.getAttribute("title")]
      .map(fold).filter(Boolean);
  const allowed = (el) =>
    shown(el) && !el.disabled && el.getAttribute("aria-disabled") !== "true" && !el.closest("form") &&
    (el.getAttribute("type") ?? "").toLowerCase() !== "submit" &&
    labels(el).some((label) => APPLY.test(label)) && !labels(el).some((label) => SEND.test(label));
  const first = (within) =>
    [...within.querySelectorAll('a, button, input[type="button"], [role="button"]')].find(allowed) ?? null;
  // The block a control shows: its link's #id on this page, else its aria-controls.
  const block = (el) => {
    let id = el.getAttribute("aria-controls");
    try {
      const to = new URL(el.getAttribute("href") ?? "", root.URL);
      const here = new URL(root.URL);
      if (to.hash && to.origin + to.pathname + to.search === here.origin + here.pathname + here.search) {
        id = decodeURIComponent(to.hash.slice(1));
      }
    } catch { /* not a URL: no block */ }
    return id ? root.getElementById(id) : null;
  };
  const win = root.defaultView ?? globalThis;
  const FormProto = (win.HTMLFormElement ?? HTMLFormElement).prototype;
  const click = (el) => {
    // The site's own handlers still run; a submit the click starts never leaves the page.
    const cancel = (event) => event.preventDefault();
    const submit = FormProto.submit;
    win.addEventListener("submit", cancel, true);
    FormProto.submit = () => {};
    try {
      el.click();
    } finally {
      win.removeEventListener("submit", cancel, true);
      FormProto.submit = submit;
    }
  };
  const control = first(root);
  if (!control) return "none";
  const shows = block(control);
  click(control);
  const inside = shows && first(shows);
  if (inside && inside !== control) click(inside);
  return "clicked";
}

// Whether a page, on any site, asks to sign in or create an account: a visible password field, or a
// button or heading named « Créer un compte », « Connexion », « Se connecter », Sign In, Log In or
// Create Account. ApplAI
// never types a password nor creates an account: the candidate signs in (background.js). It
// only reads, and Chrome injects it alone. Tested on fictional pages: frontend/src/extension-pages.test.ts.
export function signInShown(root = document) {
  const SIGN_IN = ["creer un compte", "connexion", "se connecter", "sign in", "log in", "create account"];
  const fold = (text) =>
    (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const shown = (el) => !el.hidden && el.getAttribute("aria-hidden") !== "true" && el.checkVisibility?.() !== false;
  if ([...root.querySelectorAll('input[type="password"]')].some(shown)) return true;
  const named = [...root.querySelectorAll('button, [role="button"], h1, h2, h3, [role="heading"]')].filter(shown);
  return named.some((el) => [el.textContent, el.getAttribute("aria-label")].some((label) => SIGN_IN.includes(fold(label))));
}

// The step a Workday form shows: its progress bar's current one, counted from 1; null without a
// bar. ApplAI's page n is Workday's step n (background.js). It only reads, and runs alone.
export function workdayStep(root = document) {
  const steps = [...(root.querySelector('[data-automation-id="progressBar"]')?.querySelectorAll("li") ?? [])];
  const current = steps.findIndex((step) =>
    step.getAttribute("data-automation-id") === "progressBarActiveStep" || step.getAttribute("aria-current") === "step");
  return current < 0 ? null : current + 1;
}
