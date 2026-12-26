// What the side panel (panel.js) runs in the page through chrome.scripting: each function is sent
// alone, so it reads nothing outside itself.

// Run in the page, alone: the field readForm names label (forms.js's labelOf, its mark dropped, or
// its fieldset's legend), outlined and scrolled to when mark is true, the one outlined before put
// back; what it shows (a file input: null), else null when no field has that label.
export function markField(root, label, mark) {
  root ??= document; // Chrome passes null for a root it cannot send
  const MARK = /\s*[*✱]\s*$/, KEY = "applaiOutline";
  const SKIPPED = ["hidden", "submit", "button", "reset", "image"];
  // forms.js's readers of the page through open shadow roots.
  const slotted = (node) => (node.localName === "slot" ? node.assignedNodes() : []);
  const inside = (node) => [...(slotted(node).length ? slotted(node) : (node.shadowRoot ?? node).childNodes)];
  const all = (node, selector, found = []) => {
    for (const el of node ? inside(node).filter(({ nodeType }) => nodeType === 1) : []) {
      if (el.matches(selector)) found.push(el);
      all(el, selector, found);
    }
    return found;
  };
  const up = (node) => node.assignedSlot ?? node.parentElement ?? node.getRootNode().host ?? null;
  const around = (node, selector) => (!node || node.matches(selector) ? node ?? null : around(up(node), selector));
  const byId = (node, id) => (node ? node.getRootNode().getElementById?.(id) ?? byId(up(node), id) : root.getElementById(id));
  const textOf = (node, skip) => node.nodeType === 3 ? node.data : node.nodeType !== 1 || node.matches(skip) ? ""
    : inside(node).map((child) => textOf(child, skip)).join("");
  const wordsBut = (node, skip) => (node ? textOf(node, skip) : "").replace(/\s+/g, " ").trim();
  const words = (node) => wordsBut(node, "style, script");
  const ownWords = (label) => wordsBut(label, "style, script, input, select, textarea");
  const named = (node) => node?.getAttribute("aria-label")?.trim() ||
    (node?.getAttribute("aria-labelledby")?.split(/\s+/) ?? []).map((id) => words(byId(node, id))).join(" ").trim();
  const shown = (el) => !el.hidden && !around(el, '[hidden], [aria-hidden="true"]') && el.checkVisibility?.() !== false;
  const hostLabels = (control, at = up(control)) => {
    const others = at?.shadowRoot ? all(at, "input, select, textarea").filter((c) => c !== control && !SKIPPED.includes(c.type)) : [];
    if (!at || others.some((c) => shown(c) || !shown(control))) return [];
    const labels = !at.shadowRoot ? [] : named(at) ? [at] : [[at.shadowRoot, control.id], [at.getRootNode(), at.id]].flatMap(([tree, id]) =>
      [...tree.querySelectorAll("label")].filter((l) => (l.htmlFor ? l.htmlFor === id : l === around(control, "label"))));
    return labels.length ? labels : hostLabels(control, up(at));
  };
  const hostLabelOf = (control) => hostLabels(control).map((l) => (l.shadowRoot ? named(l) : ownWords(l))).join(" ").trim();
  const labelOf = (c) => named(c) || [...(c.labels ?? [])].map(ownWords).join(" ").trim() || hostLabelOf(c) ||
    c.getAttribute("placeholder")?.trim() || c.name || c.type;
  const field = all(root, 'textarea, input:not([type="hidden"])').find((c) =>
    [labelOf(c), words(all(around(c, "fieldset"), "legend")[0])].some((l) => l.replace(MARK, "").trim() === label));
  if (mark) {
    for (const old of all(root, "[data-applai-outline]")) {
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
  // forms.js's readers of the page through open shadow roots.
  const slotted = (node) => (node.localName === "slot" ? node.assignedNodes() : []);
  const inside = (node) => [...(slotted(node).length ? slotted(node) : (node.shadowRoot ?? node).childNodes)];
  const all = (node, selector, found = []) => {
    for (const el of node ? inside(node).filter(({ nodeType }) => nodeType === 1) : []) {
      if (el.matches(selector)) found.push(el);
      all(el, selector, found);
    }
    return found;
  };
  const up = (node) => node.assignedSlot ?? node.parentElement ?? node.getRootNode().host ?? null;
  const around = (node, selector) => (!node || node.matches(selector) ? node ?? null : around(up(node), selector));
  const byId = (node, id) => (node ? node.getRootNode().getElementById?.(id) ?? byId(up(node), id) : root.getElementById(id));
  const textOf = (node, skip) => node.nodeType === 3 ? node.data : node.nodeType !== 1 || node.matches(skip) ? ""
    : inside(node).map((child) => textOf(child, skip)).join("");
  const words = (node) => (node ? textOf(node, "style, script") : "").replace(/\s+/g, " ").trim();
  const named = (node) => node?.getAttribute("aria-label")?.trim() ||
    (node?.getAttribute("aria-labelledby")?.split(/\s+/) ?? []).map((id) => words(byId(node, id))).join(" ").trim();
  const shown = (el) => !el.hidden && !around(el, '[hidden], [aria-hidden="true"]') && el.checkVisibility?.() !== false;
  const hostLabels = (control, at = up(control)) => {
    const others = at?.shadowRoot ? all(at, "input, select, textarea").filter((c) => c !== control && !SKIPPED.includes(c.type)) : [];
    if (!at || others.some((c) => shown(c) || !shown(control))) return [];
    const labels = !at.shadowRoot ? [] : named(at) ? [at] : [[at.shadowRoot, control.id], [at.getRootNode(), at.id]].flatMap(([tree, id]) =>
      [...tree.querySelectorAll("label")].filter((l) => (l.htmlFor ? l.htmlFor === id : l === around(control, "label"))));
    return labels.length ? labels : hostLabels(control, up(at));
  };
  const shownControl = (c) => shown(c) || [...(c.labels ?? [])].some(shown) ||
    (["file", "radio", "checkbox"].includes(c.type) && hostLabels(c).some(shown));
  const widgetOf = (node) => {
    if (!node.matches(`${LISTBOX}, ${COMBOBOX}`) || around(up(node), `${LISTBOX}, ${COMBOBOX}`)) return false;
    const input = node.matches(LISTBOX) ? null : node.matches("input") ? node : all(node, "input")[0];
    return (input || node.matches(LISTBOX)) && shown(node) && !node.disabled && !input?.disabled;
  };
  const yearOf = (c) => c.getAttribute("data-automation-id") === "dateSectionMonth-input"
    ? c.closest('[data-automation-id="dateInputWrapper"]')?.querySelector('input[data-automation-id="dateSectionYear-input"]') ?? null : null;
  const found = all(root, `input, select, textarea, ${LISTBOX}, ${COMBOBOX}`)
    .filter((c) => !(RESPONSES.includes(c.name) || RESPONSES.includes(c.id) || around(c, CAPTCHA) ||
      around(c, '[data-automation-id="activeListContainer"]')));
  const widgets = new Set(found.filter(widgetOf));
  const usable = found.filter((c) => widgets.has(c) || (c.matches("input, select, textarea") && !around(c, COMBOBOX) && !c.disabled &&
    !SKIPPED.includes(c.type) && shownControl(c)));
  const years = new Set(usable.map(yearOf)), visible = usable.filter((c) => !years.has(c));
  const formOf = (c) => c.form ?? around(c, "form");
  const forms = new Set(visible.map(formOf).filter(Boolean));
  const withFile = [...forms].filter((f) => visible.some((c) => formOf(c) === f && c.tagName === "INPUT" && c.type === "file"));
  const controls = forms.size > 1 && withFile.length === 1 ? visible.filter((c) => formOf(c) === withFile[0]) : visible;
  const BOX = 'fieldset, [role="radiogroup"], [role="group"], [data-automation-id^="formField-"]', boxes = new Map();
  const numbered = (node) => boxes.get(node) ?? boxes.set(node, boxes.size).get(node);
  // A radio or checkbox group is also its shadow root's: the first, going up the hosts, with two of its name.
  const treeOf = (c, tree = c.getRootNode()) => tree.host &&
    all(tree, `input[type="${c.type}"]`).filter((o) => o.name === c.name).length < 2 ? treeOf(c, tree.host.getRootNode()) : tree;
  const kindOf = (c) => widgets.has(c) ? "select" : c.tagName === "INPUT" ? (yearOf(c) ? "month" : c.type) : c.tagName;
  const keyOf = (c) => `${kindOf(c)} ${c.name} ${numbered(around(c, BOX))} ${numbered(treeOf(c))}`;
  const sharing = new Map(), seen = new Set();
  for (const c of controls) sharing.set(keyOf(c), (sharing.get(keyOf(c)) ?? 0) + 1);
  const entries = controls.filter((c) => { // a group of radios or checkboxes sharing a name is one field
    if (!(["radio", "checkbox"].includes(c.type) && !widgets.has(c) && c.name && sharing.get(keyOf(c)) > 1)) return true;
    return !seen.has(keyOf(c)) && Boolean(seen.add(keyOf(c)));
  });
  let active = root.activeElement;
  while (active?.shadowRoot?.activeElement) active = active.shadowRoot.activeElement; // the document's is the host
  const at = index ?? entries.indexOf(active);
  const slot = any || entries[at]?.matches('input[type="file"]') ? entries[at] ?? null : null;
  if (mark) {
    for (const old of all(root, "[data-applai-outline]")) {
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
