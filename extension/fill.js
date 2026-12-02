// The form filler the extension runs in a form's tab (chrome.scripting.executeScript): applies
// ApplAI's fill plan, attaches files, blocks every submission in code (ADR 0003), and reads back
// each field's actual state. A dropdown button or a search-select, a select to readForm, is opened
// as readForm opens it, and the option chosen clicked in the list it controls; code clicks nothing
// else, never an element whose own label holds a send word, and only while every submit is
// blocked; with an add button, the add-another blocks the page lacks of those captured, labels
// and their sections (addBlocks). Chrome injects this function alone, so every helper lives
// inside it.
export async function fillForm(actions, files = {}, root = document, labels = null, sections = null) {
  root ??= document; // Chrome passes null for a root it cannot send
  const TYPES = { email: "email", tel: "phone", file: "file", radio: "radio", checkbox: "checkbox" };
  const SKIPPED = ["hidden", "submit", "button", "reset", "image"];
  const MARK = /\s*[*✱]\s*$/, MAX_LABEL = 1000, MAX_TEXT = 20000;
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/; // as turnPage's (pages.js)
  const LISTBOX = 'button[aria-haspopup="listbox"]', COMBOBOX = '[role="combobox"]';
  const LOADED_WITHIN_MS = 5000; // options a list draws after it opens
  // A captcha's response field is skipped as readForm skips it (forms.js).
  const CAPTCHA = 'iframe[src*="captcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha';
  const RESPONSES = ["g-recaptcha-response", "h-captcha-response", "cf-turnstile-response"];
  const captcha = (c) => RESPONSES.includes(c.name) || RESPONSES.includes(c.id) || Boolean(c.closest(CAPTCHA));
  const win = root.defaultView ?? globalThis;
  const words = (n) => (n?.textContent ?? "").replace(/\s+/g, " ").trim();
  const ownWords = (label) => {
    const copy = label.cloneNode(true);
    copy.querySelectorAll("input, select, textarea").forEach((c) => c.remove());
    return words(copy);
  };
  const named = (n) => {
    const ids = n?.getAttribute("aria-labelledby")?.split(/\s+/) ?? [];
    return n?.getAttribute("aria-label")?.trim() || ids.map((id) => words(root.getElementById(id))).join(" ").trim();
  };
  const labelOf = (c) =>
    named(c) || [...(c.labels ?? [])].map(ownWords).join(" ").trim() ||
    c.getAttribute("placeholder")?.trim() || c.name || c.type;
  const groupLabelOf = (c) =>
    words(c.closest("fieldset")?.querySelector("legend")) ||
    named(c.closest('[role="radiogroup"], [role="group"]')) || c.name;
  const isButton = (c) =>
    !c || c.tagName === "BUTTON" || c.getAttribute?.("role") === "button" || SKIPPED.includes(c.type);
  // Workday's month/year pair is one "month" field at its month input, as readForm lists it.
  const yearOf = (c) => c.getAttribute("data-automation-id") === "dateSectionMonth-input"
    ? c.closest('[data-automation-id="dateInputWrapper"]')?.querySelector('input[data-automation-id="dateSectionYear-input"]') ?? null
    : null;
  const monthLabelOf = (c) => [...(c.labels ?? [])].map(ownWords).join(" ").trim() ||
    words(c.closest("fieldset")?.querySelector("legend")) || labelOf(c);
  // Dropdown buttons and search-selects, found and opened as readForm does (forms.js).
  const fold = (text) =>
    (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const shown = (el) =>
    !el.hidden && !el.closest('[hidden], [aria-hidden="true"]') && el.checkVisibility?.() !== false;
  const shownControl = (c) => shown(c) || [...(c.labels ?? [])].some(shown);
  const widgetOf = (node) => {
    if (!node.matches(`${LISTBOX}, ${COMBOBOX}`) || node.parentElement?.closest(`${LISTBOX}, ${COMBOBOX}`)) return null;
    const input = node.matches(LISTBOX) ? null : node.matches("input") ? node : node.querySelector("input");
    if ((!input && !node.matches(LISTBOX)) || !shown(node) || node.disabled || input?.disabled) return null;
    return { node, input };
  };
  const widgetLabelOf = ({ node, input }) =>
    [...((input ?? node).labels ?? [])].map(ownWords).join(" ").trim() || named(node) ||
    (input ? named(input) || input.getAttribute("placeholder")?.trim() || input.name : words(node));
  const listOf = ({ node, input }) =>
    root.getElementById(node.getAttribute("aria-controls") || input?.getAttribute("aria-controls") || "");
  const press = (el, key) => el.dispatchEvent(new (win.KeyboardEvent ?? KeyboardEvent)("keydown", { key, bubbles: true }));
  // Only called while every submit is blocked below, which includes turnPage's cancel (ADR 0003).
  const click = (el) => {
    if (!shown(el) || [el.textContent, el.getAttribute("aria-label"), el.getAttribute("title")].some((l) => SEND.test(fold(l)))) {
      return false;
    }
    el.click();
    return true;
  };
  // The option labeled label, clicked in the widget's list: null, else why it is not chosen.
  const pick = async (widget, label) => {
    if (widget.input) {
      widget.input.focus();
      press(widget.input, "ArrowDown");
    } else if (!click(widget.node)) return "not_clicked";
    let options = [];
    for (let waited = 0; !options.length && waited <= LOADED_WITHIN_MS; waited += 100) {
      if (waited) await new Promise((resolve) => setTimeout(resolve, 100));
      const list = listOf(widget);
      options = list && shown(list) ? [...list.querySelectorAll('[role="option"]')].filter(shown) : [];
    }
    const option = options.find((o) => words(o) === label);
    const picked = Boolean(option) && click(option);
    if (!picked || (listOf(widget) && shown(listOf(widget)))) press(widget.input ?? widget.node, "Escape");
    return picked ? null : option ? "not_clicked" : "option_missing";
  };
  const clean = (label, c) => (label.replace(MARK, "").trim() || c.name || c.type).slice(0, MAX_LABEL);
  const collect = () => { // the page's fields, as readForm lists them
    const found = [...root.querySelectorAll(`input, select, textarea, ${LISTBOX}, ${COMBOBOX}`)]
      .filter((c) => !captcha(c));
    const widgets = new Map(found.map((node) => [node, widgetOf(node)]).filter(([, widget]) => widget));
    const kindOf = (c) => widgets.has(c) ? "select"
      : c.tagName === "INPUT" ? (yearOf(c) ? "month" : TYPES[c.type] ?? "text") : c.tagName.toLowerCase();
    const keyOf = (c) => `${kindOf(c)} ${c.name}`;
    const usable = found.filter((c) => widgets.has(c) ||
      (c.matches("input, select, textarea") && !c.closest(COMBOBOX) && !c.disabled && !isButton(c) && shownControl(c)));
    const years = new Set(usable.map(yearOf));
    const formOf = (c) => c.form ?? c.closest("form");
    const visible = usable.filter((c) => !years.has(c));
    const forms = new Set(visible.map(formOf).filter(Boolean));
    const withFile = [...forms].filter((f) => visible.some((c) => formOf(c) === f && c.tagName === "INPUT" && c.type === "file"));
    const controls = forms.size > 1 && withFile.length === 1 ? visible.filter((c) => formOf(c) === withFile[0]) : visible;
    const sharing = new Map();
    for (const c of controls) sharing.set(keyOf(c), (sharing.get(keyOf(c)) ?? 0) + 1);
    const entries = [], groups = new Map();
    for (const c of controls) {
      const type = kindOf(c), grouped = ["radio", "checkbox"].includes(type) && c.name && sharing.get(keyOf(c)) > 1;
      const widget = widgets.get(c);
      const label = clean(widget ? widgetLabelOf(widget)
        : grouped ? groupLabelOf(c) : type === "month" ? monthLabelOf(c) : labelOf(c), c);
      if (!grouped) { entries.push({ label, type, grouped: false, node: c, year: yearOf(c), options: [], widget }); continue; }
      if (!groups.has(keyOf(c))) {
        const g = { label, type, grouped: true, node: null, options: [] };
        groups.set(keyOf(c), g);
        entries.push(g);
      }
      groups.get(keyOf(c)).options.push({ label: clean(labelOf(c), c), node: c });
    }
    return entries;
  };

  // Add buttons as readForm's: a visible one whose every label is an add label, in a section. One
  // is clicked only while the page shows fewer fields than were captured (labels): where the first
  // field differs, the first add there whose section has the missing field's captured section
  // name (sections), named as readForm names it. Nothing adds more: a click that adds nothing,
  // or not that field, stops it; a missing field captured outside a section adds nothing.
  const ADD = ["ajouter", "ajouter un autre", "add", "add another"];
  const SECTION = 'fieldset, section, [role="group"], [role="region"]';
  const labelsOf = (el) =>
    [el.tagName === "INPUT" ? el.value : el.textContent, el.getAttribute("aria-label"), el.getAttribute("title")]
      .map(fold).filter(Boolean);
  const adds = () => [...root.querySelectorAll('button, input[type="button"], [role="button"]')].filter((b) =>
    shown(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true" && b.closest(SECTION) &&
    labelsOf(b).length && labelsOf(b).every((label) => ADD.includes(label)));
  const nameOf = (section) => (words(section.querySelector(":scope > legend")) || named(section) ||
    words(section.querySelector("h1, h2, h3, h4, h5, h6"))).slice(0, MAX_LABEL) || null;
  const nodeOf = (entry) => entry.node ?? entry.options[0].node;
  const follows = (a, b) => Boolean(a.compareDocumentPosition(b) & 4); // DOCUMENT_POSITION_FOLLOWING
  const addBlocks = async (wanted) => {
    let entries = collect();
    while (entries.length < wanted.length) {
      const differs = entries.findIndex((entry, i) => entry.label !== wanted[i]);
      const at = differs < 0 ? entries.length : differs;
      const between = adds().filter((b) =>
        !(at && !follows(nodeOf(entries[at - 1]), b)) && !(entries[at] && !follows(b, nodeOf(entries[at]))));
      const add = sections?.[at] ? between.find((b) => nameOf(b.closest(SECTION)) === sections[at]) : null;
      const count = entries.length;
      if (!add || !click(add)) break;
      for (let waited = 0; (entries = collect()).length <= count && waited < LOADED_WITHIN_MS; waited += 100) {
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      if (entries.length <= count || entries[at].label !== wanted[at]) break;
    }
    return entries;
  };

  const notify = (el) => {
    const Ev = win.Event ?? Event;
    el.dispatchEvent(new Ev("input", { bubbles: true }));
    el.dispatchEvent(new Ev("change", { bubbles: true }));
  };
  const setProp = (el, prop, value) => {
    const set = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), prop)?.set;
    if (set) set.call(el, value); else el[prop] = value;
    notify(el);
  };
  const attach = (el, payload) => {
    const raw = atob(payload.base64), bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    const file = new (win.File ?? File)([bytes], payload.name, { type: payload.type || "application/pdf" });
    const DT = win.DataTransfer ?? globalThis.DataTransfer;
    if (typeof DT === "function") { const dt = new DT(); dt.items.add(file); el.files = dt.files; }
    else Object.defineProperty(el, "files", { value: [file], configurable: true });
    notify(el);
  };

  // Hard submit blocking enforced in code while filling runs (ADR 0003).
  const block = (event) => { event.preventDefault(); event.stopImmediatePropagation(); };
  const FormProto = (win.HTMLFormElement ?? HTMLFormElement).prototype;
  const origSubmit = FormProto.submit, origRequest = FormProto.requestSubmit;
  win.addEventListener("submit", block, true);
  root.addEventListener("submit", block, true);
  FormProto.submit = () => {};
  FormProto.requestSubmit = () => {};

  // Keyed by the index of the page's entry: why it is unfilled, the option a widget shows (it
  // shows no value to read), the captured field it filled; `changed` holds the captured fields
  // of the actions that found no field.
  const unfilled = new Map(), chosen = new Map(), captured = new Map(), changed = [];
  let entries = [];
  try {
    entries = await addBlocks(labels ?? []);
    // An action fills the field at its index when that one has its label; else, when the fields
    // moved, the only field of the page with its label and a type its kind fills, if no other
    // action has it. An index past the page's last field is not a move: its blocks did not load.
    const KINDS = {
      attach: ["file"], fill: ["text", "email", "phone", "textarea", "month"], choose: ["select", "radio", "checkbox"],
    };
    const placed = new Map(), taken = new Set(); // action -> its entry's index; those indexes
    for (const action of actions ?? []) {
      if (entries[action.field]?.label === action.label && !taken.has(action.field)) {
        placed.set(action, action.field);
        taken.add(action.field);
      }
    }
    for (const action of actions ?? []) {
      if (placed.has(action) || !entries[action.field]) continue; // none there: a block did not load
      const found = entries.flatMap((e, i) => e.label === action.label && KINDS[action.kind]?.includes(e.type) ? [i] : []);
      if (found.length === 1 && !taken.has(found[0])) {
        placed.set(action, found[0]);
        taken.add(found[0]);
      }
    }
    for (const action of actions ?? []) {
      const at = placed.get(action), entry = entries[at];
      if (!entry) { changed.push(action.field); continue; }
      captured.set(at, action.field);
      if (action.kind === "fill" && ["text", "email", "phone", "textarea"].includes(entry.type)) {
        if (!isButton(entry.node)) setProp(entry.node, "value", String(action.value ?? ""));
      } else if (action.kind === "fill" && entry.type === "month") {
        const date = /^(0[1-9]|1[0-2])\/(\d{4})$/.exec(String(action.value ?? ""));
        if (!date) unfilled.set(at, "bad_value");
        else { setProp(entry.node, "value", date[1]); setProp(entry.year, "value", date[2]); }
      } else if (action.kind === "choose") {
        const wanted = Array.isArray(action.value) ? action.value : [String(action.value ?? "")];
        if (entry.widget) {
          const why = await pick(entry.widget, wanted[0]);
          if (why) unfilled.set(at, why); else chosen.set(at, wanted[0]);
        } else if (entry.type === "select") {
          const opt = [...entry.node.options].find((o) => o.value && words(o) === wanted[0]);
          if (opt) setProp(entry.node, "value", opt.value); else unfilled.set(at, "option_missing");
        } else if (entry.grouped) {
          if (wanted.length && !entry.options.some((o) => wanted.includes(o.label))) unfilled.set(at, "option_missing");
          else for (const o of entry.options) if (!isButton(o.node)) setProp(o.node, "checked", wanted.includes(o.label));
        } else if (entry.type === "checkbox") {
          if (!isButton(entry.node)) setProp(entry.node, "checked", wanted.length > 0);
        } else unfilled.set(at, "wrong_type");
      } else if (action.kind === "attach" && entry.type === "file") {
        const payload = files?.[String(action.value)];
        if (!payload?.base64) unfilled.set(at, "no_file");
        else if (!isButton(entry.node)) attach(entry.node, payload);
      } else unfilled.set(at, "wrong_type");
    }
  } finally {
    win.removeEventListener("submit", block, true);
    root.removeEventListener("submit", block, true);
    FormProto.submit = origSubmit;
    FormProto.requestSubmit = origRequest;
  }

  // The first control it filled that has a box, scrolled to the middle of the window, and kept
  // for filledInView: the screenshot of the tab shows the filled form, not the top of the page.
  const sized = (node) => { const box = node.getBoundingClientRect(); return box.width > 0 && box.height > 0; };
  const first = [...captured.keys()].filter((at) => !unfilled.has(at)).sort((a, b) => a - b)
    .map((at) => nodeOf(entries[at])).find((node) => node && sized(node)) ?? null;
  first?.scrollIntoView?.({ block: "center", inline: "nearest", behavior: "instant" });
  win.applaiFirstFilled = first;

  const report = (entry, index, field) => {
    if (unfilled.has(index)) return { field, unfilled: unfilled.get(index) };
    if (entry.widget) return { field, value: chosen.get(index)?.slice(0, MAX_TEXT) ?? null };
    if (entry.type === "file") return { field, file: entry.node.files?.[0]?.name?.slice(0, MAX_LABEL) ?? null };
    if (entry.type === "select") {
      const opt = entry.node.selectedOptions?.[0] ?? entry.node.options?.[entry.node.selectedIndex];
      return { field, value: opt?.value ? words(opt).slice(0, MAX_TEXT) : null };
    }
    if (entry.grouped) {
      const checked = entry.options.filter((o) => o.node.checked).map((o) => o.label.slice(0, MAX_TEXT));
      return { field, value: entry.type === "radio" ? (checked[0] ?? null) : checked };
    }
    if (entry.type === "checkbox") return { field, value: entry.node.checked ? entry.label.slice(0, MAX_TEXT) : null };
    if (entry.type === "month") {
      const [month, year] = [String(entry.node.value ?? ""), String(entry.year.value ?? "")];
      return { field, value: month || year ? `${month}/${year}`.slice(0, MAX_TEXT) : "" };
    }
    return { field, value: String(entry.node.value ?? "").slice(0, MAX_TEXT) };
  };
  // An entry is reported under the captured field it filled, else under its own index, unless an
  // action of that field holds it: it filled another entry, or found none (changed).
  const claimed = new Set([...captured.values(), ...changed]);
  return [
    ...entries.flatMap((entry, at) =>
      captured.has(at) ? [report(entry, at, captured.get(at))] : claimed.has(at) ? [] : [report(entry, at, at)]),
    ...changed.map((field) => ({ field, unfilled: "changed" })),
  ].sort((a, b) => a.field - b.field);
}

// Run in the same page after fillForm: whether the first control it filled is in the window, so
// a screenshot of the tab shows a filled field. Its own injected function; Chrome keeps the
// page's isolated world between the two.
export function filledInView() {
  const node = globalThis.applaiFirstFilled;
  if (!node?.isConnected) return false;
  const box = node.getBoundingClientRect();
  return box.width > 0 && box.height > 0 && box.bottom > 0 && box.right > 0 &&
    box.top < globalThis.innerHeight && box.left < globalThis.innerWidth;
}
