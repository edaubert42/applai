// What the side panel (panel.js) runs in the page through chrome.scripting: each function is sent
// alone, so it reads nothing outside itself.

// Run in the page, alone: the field readForm names label (forms.js's labelOf, its mark dropped, or
// its fieldset's legend), outlined and scrolled to when mark is true, the one outlined before put
// back; what it shows (a file input: null), else null when no field has that label.
export function markField(root, label, mark) {
  root ??= document; // Chrome passes null for a root it cannot send
  const MARK = /\s*[*✱]\s*$/, KEY = "applaiOutline";
  const words = (node) => (node?.textContent ?? "").replace(/\s+/g, " ").trim();
  const ownWords = (node) => {
    const copy = node.cloneNode(true); // detached: the page sees nothing
    copy.querySelectorAll("input, select, textarea").forEach((control) => control.remove());
    return words(copy);
  };
  const named = (c) => c.getAttribute("aria-label")?.trim() ||
    (c.getAttribute("aria-labelledby")?.split(/\s+/) ?? []).map((id) => words(root.getElementById(id))).join(" ").trim();
  const labelOf = (c) => named(c) || [...(c.labels ?? [])].map(ownWords).join(" ").trim() ||
    c.getAttribute("placeholder")?.trim() || c.name || c.type;
  const field = [...root.querySelectorAll('textarea, input:not([type="hidden"])')].find((c) =>
    [labelOf(c), words(c.closest("fieldset")?.querySelector("legend"))].some((l) => l.replace(MARK, "").trim() === label));
  if (mark) {
    for (const old of root.querySelectorAll("[data-applai-outline]")) {
      old.style.outline = old.dataset[KEY];
      delete old.dataset[KEY];
    }
    if (field) {
      field.dataset[KEY] = field.style.outline;
      field.style.outline = "3px solid #1a73e8";
      field.scrollIntoView?.({ behavior: "smooth", block: "center" });
    }
  }
  return field ? { value: field.type === "file" ? null : field.value } : null;
}

// Run in the page, alone: the file input readForm lists at index (its order, forms.js's constants and
// helpers as fill.js has them), outlined and scrolled to when mark is true, the one outlined before put
// back; whether the field at that index is a file input (any field when any is true). With index
// null, the field is the one the page has focused (the box a right click took): its index is given,
// else null when readForm does not list it.
export function markSlot(root, index, mark, any = false) {
  root ??= document;
  const SKIPPED = ["hidden", "submit", "button", "reset", "image"], KEY = "applaiOutline";
  const LISTBOX = 'button[aria-haspopup="listbox"]', COMBOBOX = '[role="combobox"], input[data-uxi-widget-type="selectinput"]';
  const CAPTCHA = 'iframe[src*="captcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha';
  const RESPONSES = ["g-recaptcha-response", "h-captcha-response", "cf-turnstile-response"];
  const shown = (el) => !el.hidden && !el.closest('[hidden], [aria-hidden="true"]') && el.checkVisibility?.() !== false;
  const widgetOf = (node) => {
    if (!node.matches(`${LISTBOX}, ${COMBOBOX}`) || node.parentElement?.closest(`${LISTBOX}, ${COMBOBOX}`)) return false;
    const input = node.matches(LISTBOX) ? null : node.matches("input") ? node : node.querySelector("input");
    return (input || node.matches(LISTBOX)) && shown(node) && !node.disabled && !input?.disabled;
  };
  const yearOf = (c) => c.getAttribute("data-automation-id") === "dateSectionMonth-input"
    ? c.closest('[data-automation-id="dateInputWrapper"]')?.querySelector('input[data-automation-id="dateSectionYear-input"]') ?? null : null;
  const found = [...root.querySelectorAll(`input, select, textarea, ${LISTBOX}, ${COMBOBOX}`)]
    .filter((c) => !(RESPONSES.includes(c.name) || RESPONSES.includes(c.id) || c.closest(CAPTCHA) ||
      c.closest('[data-automation-id="activeListContainer"]')));
  const widgets = new Set(found.filter(widgetOf));
  const usable = found.filter((c) => widgets.has(c) || (c.matches("input, select, textarea") && !c.closest(COMBOBOX) && !c.disabled &&
    !SKIPPED.includes(c.type) && (shown(c) || [...(c.labels ?? [])].some(shown))));
  const years = new Set(usable.map(yearOf)), visible = usable.filter((c) => !years.has(c));
  const formOf = (c) => c.form ?? c.closest("form");
  const forms = new Set(visible.map(formOf).filter(Boolean));
  const withFile = [...forms].filter((f) => visible.some((c) => formOf(c) === f && c.tagName === "INPUT" && c.type === "file"));
  const controls = forms.size > 1 && withFile.length === 1 ? visible.filter((c) => formOf(c) === withFile[0]) : visible;
  const BOX = 'fieldset, [role="radiogroup"], [role="group"], [data-automation-id^="formField-"]', boxes = new Map();
  const boxOf = (c) => boxes.get(c.closest(BOX)) ?? boxes.set(c.closest(BOX), boxes.size).get(c.closest(BOX));
  const keyOf = (c) => `${widgets.has(c) ? "select" : c.tagName === "INPUT" ? (yearOf(c) ? "month" : c.type) : c.tagName} ${c.name} ${boxOf(c)}`;
  const sharing = new Map(), seen = new Set();
  for (const c of controls) sharing.set(keyOf(c), (sharing.get(keyOf(c)) ?? 0) + 1);
  const entries = controls.filter((c) => { // a group of radios or checkboxes sharing a name is one field
    if (!(["radio", "checkbox"].includes(c.type) && !widgets.has(c) && c.name && sharing.get(keyOf(c)) > 1)) return true;
    return !seen.has(keyOf(c)) && Boolean(seen.add(keyOf(c)));
  });
  const at = index ?? entries.indexOf(root.activeElement);
  const slot = any || entries[at]?.matches('input[type="file"]') ? entries[at] ?? null : null;
  if (mark) {
    for (const old of root.querySelectorAll("[data-applai-outline]")) {
      old.style.outline = old.dataset[KEY];
      delete old.dataset[KEY];
    }
    if (slot) {
      slot.dataset[KEY] = slot.style.outline;
      slot.style.outline = "3px solid #1a73e8";
      slot.scrollIntoView?.({ behavior: "smooth", block: "center" });
    }
  }
  if (index === null) return slot ? at : null;
  return Boolean(slot);
}
