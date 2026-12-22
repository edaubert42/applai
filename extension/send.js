// Submits an already-open form tab after per-application send authorization (ADR 0003 & ADR 0005).
// Chrome injects each function alone via executeScript, so every helper stays inside it.
// Only the filled form's own submit is clicked: its fields are found on the page, with nothing kept
// from the fill. Fields in several forms, the form with the
// file input when only one has it; fields in no form, the page's only submit. A form with no submit,
// its only plain button named as sending the application; a form with several, disabled or hidden
// ones too, the one so named.
// Anything else, or a form with not exactly one of them, clicks nothing; a bookmark or alert control
// is never clicked.
// At another address than formUrl, the page may be another offer's form of the same site: it clicks
// only when the page shows each of formLabels, one at least, checked in the same run as the click (#1334).
// url is the page's at the click: the confirmation is judged from it (isConfirmed).
export function submitForm(formUrl = "", formLabels = [], root = document) {
  const win = root.defaultView ?? globalThis;
  const url = win.location.href;
  const page = (href) => {
    const { origin, pathname, search } = new URL(href);
    return `${origin}${pathname.replace(/\/$/, "")}${search}`;
  };
  // The text as shown, through slots and open shadow roots; a slot has no box of its own.
  const textOf = (node, visible = true) => {
    if (node.nodeType === Node.TEXT_NODE) return visible ? node.data : "";
    if (node.nodeType !== Node.ELEMENT_NODE) return "";
    const style = win.getComputedStyle(node);
    if (style.display === "none") return "";
    const slotted = node.localName === "slot" ? node.assignedNodes() : [];
    const inside = slotted.length ? slotted : (node.shadowRoot ?? node).childNodes;
    return [...inside].map((child) => textOf(child, style.visibility === "visible")).join(" ");
  };
  // Whole words, in any alphabet: « Nom » is not in « Prénom ».
  const spaced = (text) =>
    ` ${text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim()} `;
  const showsLabels = () => {
    const shownText = spaced(textOf(root.body));
    return formLabels.length > 0 && formLabels.map(spaced).every((label) => label.trim() && shownText.includes(label));
  };
  if (formUrl && page(url) !== page(formUrl) && (new URL(url).origin !== new URL(formUrl).origin || !showsLabels())) {
    return { ok: false, reason: "no_tab" };
  }
  const CAPTCHA = 'iframe[src*="captcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha';
  if (root.querySelector(CAPTCHA)) return { ok: false, reason: "captcha" };
  const SUBMIT = 'button[type="submit"], input[type="submit"], form button:not([type="button"]):not([type="reset"])';
  const SKIPPED = ["hidden", "submit", "button", "reset", "image"];
  const BOOKMARK = /\b(favoris?|bookmarks?|save jobs?|alertes?|alerts?)\b/;
  const fold = (text) =>
    (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const shown = (el) =>
    !el.hidden && !el.closest('[hidden], [aria-hidden="true"]') && el.checkVisibility?.() !== false;
  const labels = (el) => [el.tagName === "INPUT" ? el.value : el.textContent, el.getAttribute("aria-label"), el.getAttribute("title")];
  const marks = (el) => labels(el).some((l) => BOOKMARK.test(fold(l)));
  const visible = (el) => !el.disabled && shown(el) && !marks(el);
  const formOf = (c) => c.form ?? c.closest("form");
  const fields = [...root.querySelectorAll("input, select, textarea")].filter((c) =>
    !c.disabled && !SKIPPED.includes(c.type) && (shown(c) || [...(c.labels ?? [])].some(shown)));
  const forms = new Set(fields.map(formOf).filter(Boolean));
  const withFile = [...forms].filter((f) => fields.some((c) => formOf(c) === f && c.type === "file"));
  const filled = forms.size > 1 && withFile.length === 1 ? fields.filter((c) => formOf(c) === withFile[0]) : fields;
  const holding = new Set(filled.map(formOf));
  const [form] = holding;
  const buttons = holding.size !== 1 ? []
    : form ? [...root.querySelectorAll("button, input")].filter((b) => b.type === "submit" && b.form === form)
    : [...root.querySelectorAll(SUBMIT)];
  // A form with no submit at all: its own plain button that names the application it sends (React sites).
  const SENDS = /^(envoyer|soumettre|submit|send) ((ma|votre|la|my|your|the) )?(candidature|application)$/;
  const sends = (el) => {
    const said = labels(el).map(fold).filter(Boolean);
    return said.length > 0 && said.every((l) => SENDS.test(l));
  };
  const image = [...root.querySelectorAll('input[type="image"]')].some((i) => i.form === form); // a submit too
  const plain = form && holding.size === 1 && !buttons.length && !image ? [...form.querySelectorAll('button[type="button"]')] : [];
  // Several submits, one that clears the CV attached: only the one that names the application counts,
  // though none but the other can be clicked yet.
  const own = buttons.filter((b) => !marks(b));
  const several = form && own.length > 1;
  const shownButtons = (several || plain.length ? [...own, ...plain].filter(sends) : own).filter(visible);
  if (shownButtons.length !== 1) return { ok: false, reason: "no_button" };
  const beforeText = (root.body?.innerText ?? root.body?.textContent ?? "").replace(/\s+/g, " ");
  shownButtons[0].click();
  return { ok: true, beforeText, url };
}

export function isConfirmed(initialUrl = "", beforeText = "", root = document) {
  const norm = (u) => {
    try { const p = new URL(u); return `${p.origin}${p.pathname.replace(/\/$/, "")}${p.search}`; }
    catch { return u; }
  };
  const href = String((root.defaultView ?? globalThis).location?.href ?? "");
  if (initialUrl && href && norm(href) !== norm(initialUrl)) return true;
  const CONFIRMED = /\b(merci|thank\s+you|candidature\s+(?:a\s+(?:bien\s+)?[ée]t[ée]\s+)?envoy[ée]e|application\s+(?:has\s+been\s+)?(?:submitted|received))\b/i;
  // As shown: textContent glues a block's text to the next one's, and no phrase is found in it.
  const afterText = (root.body?.innerText ?? root.body?.textContent ?? "").replace(/\s+/g, " ");
  return CONFIRMED.test(afterText) && !CONFIRMED.test(beforeText);
}
