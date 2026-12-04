// The form reader the extension runs in a form's tab (chrome.scripting.executeScript): it lists
// the form's controls, each with its label, type, whether it is required, and its options. It
// types nothing and submits nothing. A dropdown button (button[aria-haspopup="listbox"]) or a
// search-select (role="combobox") is a select whose options the page draws once opened: when open
// is true, the button is clicked, the search-select's input focused and given ArrowDown, its
// list (aria-controls) read as it loads (a search-select ArrowDown did not open within a second is
// pressed and clicked, as Greenhouse's open on the mouse), then closed with Escape; a file input
// alone in its fieldset or group is named by it, not by its button; never a button whose own label
// holds a send word, and any submit the click starts is cancelled, as turnPage does (ADR 0003).
// A section's add button is clicked as these are, once, to read one add-another block's fields.
// With values, each field also gives what it shows, as fillForm reports it (fill.js): its value,
// a file input its file name; read before a send (background.js), with open false: no click.
// Chrome sends its source alone into the page, so everything it uses is inside it. Tested on
// fictional forms: frontend/src/extension-forms.test.ts, extension-lists.test.ts, extension-blocks.test.ts.
export async function readForm(root, open = true, values = false) {
  root ??= document; // Chrome passes null for a root it cannot send
  const TYPES = { email: "email", tel: "phone", file: "file", radio: "radio", checkbox: "checkbox", password: "password" };
  const SKIPPED = ["hidden", "submit", "button", "reset", "image"];
  const MARK = /\s*[*✱]\s*$/; // a required field's mark at the end of its label
  const MAX_LABEL = 1000, MAX_OPTIONS = 500; // what ApplAI accepts (applai.browser.FormField)
  const MAX_TEXT = 20000; // of a value (applai.browser.FieldShown)
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/; // as turnPage's (pages.js)
  const LISTBOX = 'button[aria-haspopup="listbox"]', COMBOBOX = '[role="combobox"]';
  const LOADED_WITHIN_MS = 5000; // options a list draws after it opens
  const KEY_WITHIN_MS = 1000; // a search-select's wait for ArrowDown before it is clicked
  // A captcha's response field is the captcha's, never a question: named or with the id of one
  // of its responses, or inside an element send.js's CAPTCHA selector matches (fill.js: the same).
  const CAPTCHA = 'iframe[src*="captcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha';
  const RESPONSES = ["g-recaptcha-response", "h-captcha-response", "cf-turnstile-response"];
  const captcha = (c) => RESPONSES.includes(c.name) || RESPONSES.includes(c.id) || Boolean(c.closest(CAPTCHA));
  const win = root.defaultView ?? globalThis;
  const words = (node) => (node?.textContent ?? "").replace(/\s+/g, " ").trim();
  const ownWords = (label) => {
    const copy = label.cloneNode(true); // detached: the page sees nothing
    copy.querySelectorAll("input, select, textarea").forEach((control) => control.remove());
    return words(copy);
  };
  const named = (node) => {
    const ids = node?.getAttribute("aria-labelledby")?.split(/\s+/) ?? [];
    const by = ids.map((id) => words(root.getElementById(id))).join(" ").trim();
    return node?.getAttribute("aria-label")?.trim() || by;
  };
  const labelOf = (control) =>
    named(control) || [...(control.labels ?? [])].map(ownWords).join(" ").trim() ||
    control.getAttribute("placeholder")?.trim() || control.name || control.type;
  const groupLabelOf = (control) =>
    words(control.closest("fieldset")?.querySelector("legend")) ||
    named(control.closest('[role="radiogroup"], [role="group"]')) || control.name;

  // A file input alone in its fieldset or group is named by that group (its legend, name or first
  // heading): its own label is often the attach button's text (Greenhouse's « Joindre »).
  const fileLabelOf = (control) => {
    const group = control.closest('fieldset, [role="group"]');
    const alone = group && group.querySelectorAll('input[type="file"]').length === 1;
    return (alone && (words(group.querySelector("legend")) || named(group) ||
      words(group.querySelector("h1, h2, h3, h4, h5, h6")))) || labelOf(control);
  };

  // Workday's month/year pair is one "month" field, at its month input; its year input is none.
  const yearOf = (control) =>
    control.getAttribute("data-automation-id") === "dateSectionMonth-input"
      ? control.closest('[data-automation-id="dateInputWrapper"]')
        ?.querySelector('input[data-automation-id="dateSectionYear-input"]') ?? null
      : null;
  const monthLabelOf = (control) =>
    [...(control.labels ?? [])].map(ownWords).join(" ").trim() ||
    words(control.closest("fieldset")?.querySelector("legend")) || labelOf(control);

  // A visible dropdown button, or search-select with its input; a widget in another is part of it.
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
  // A click as turnPage's: never on an element whose own label holds a send word, and any submit
  // it starts cancelled (ADR 0003).
  const click = (el, pressed = false) => {
    if (!shown(el) || [el.textContent, el.getAttribute("aria-label"), el.getAttribute("title")].some((l) => SEND.test(fold(l)))) {
      return false;
    }
    const FormProto = (win.HTMLFormElement ?? HTMLFormElement).prototype;
    const cancel = (event) => event.preventDefault();
    const submit = FormProto.submit;
    win.addEventListener("submit", cancel, true);
    FormProto.submit = () => {};
    try {
      // Some selects (react-select, Greenhouse's) open on the mouse press, not on the click.
      if (pressed) el.dispatchEvent(new (win.MouseEvent ?? MouseEvent)("mousedown", { bubbles: true, cancelable: true, button: 0 }));
      el.click();
    } finally {
      win.removeEventListener("submit", cancel, true);
      FormProto.submit = submit;
    }
    return true;
  };
  const optionsRead = async (widget) => {
    if (widget.input) {
      widget.input.focus();
      press(widget.input, "ArrowDown");
    } else if (!click(widget.node)) return [];
    let options = [];
    // Real time, not steps: an inactive tab's timers fire once a second at most.
    const until = Date.now() + LOADED_WITHIN_MS;
    // A search-select the key did not open within a second is pressed and clicked, once, in the
    // same time (a keyboard-deaf combobox loads its options on a click).
    let pressAt = widget.input ? Date.now() + KEY_WITHIN_MS : Infinity;
    while (true) {
      const list = listOf(widget);
      options = list && shown(list) ? [...list.querySelectorAll('[role="option"]')].filter(shown) : [];
      if (options.length || Date.now() >= until) break;
      if (Date.now() >= pressAt) {
        pressAt = Infinity;
        click(widget.input, true);
      }
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    const read = options.map(words).filter(Boolean);
    press(widget.input ?? widget.node, "Escape");
    return read;
  };

  // A section's add button, a visible one whose every label is an add label, is clicked once when
  // its section (closest fieldset, section or group) shows no field yet, so one block's fields
  // are read; then up to 5 s are given for them to show. Never when open is false (a page turn).
  const ADD = ["ajouter", "ajouter un autre", "add", "add another"];
  const SECTION = 'fieldset, section, [role="group"], [role="region"]';
  const labelsOf = (el) =>
    [el.tagName === "INPUT" ? el.value : el.textContent, el.getAttribute("aria-label"), el.getAttribute("title")]
      .map(fold).filter(Boolean);
  const adds = () => [...root.querySelectorAll('button, input[type="button"], [role="button"]')].filter((b) =>
    shown(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true" && b.closest(SECTION) &&
    labelsOf(b).length && labelsOf(b).every((label) => ADD.includes(label)));
  const hasField = (section) => [...section.querySelectorAll(`input, select, textarea, ${LISTBOX}, ${COMBOBOX}`)]
    .some((c) => c.matches(LISTBOX) || !SKIPPED.includes(c.type));
  const added = new Set();
  for (const add of open ? adds() : []) {
    const section = add.closest(SECTION);
    if (added.has(section) || hasField(section)) continue;
    added.add(section);
    if (!click(add)) continue;
    for (const until = Date.now() + LOADED_WITHIN_MS; !hasField(section) && Date.now() < until;) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }
  // A field's section: the closest section around it that is an add button's, named by its
  // legend, aria-label or labelledby, else its first heading, as fill.js names it; else null.
  const holders = new Set(adds().map((b) => b.closest(SECTION)));
  const nameOf = (section) => (words(section.querySelector(":scope > legend")) || named(section) ||
    words(section.querySelector("h1, h2, h3, h4, h5, h6"))).slice(0, MAX_LABEL) || null;
  const sectionOf = (control) => {
    let section = control.closest(SECTION);
    while (section && !holders.has(section)) section = section.parentElement?.closest(SECTION) ?? null;
    return section ? nameOf(section) : null;
  };

  const found = [...root.querySelectorAll(`input, select, textarea, ${LISTBOX}, ${COMBOBOX}`)]
    .filter((control) => !captcha(control));
  const widgets = new Map(found.map((node) => [node, widgetOf(node)]).filter(([, widget]) => widget));
  const usable = found.filter((control) => widgets.has(control) || (control.matches("input, select, textarea") &&
    !control.closest(COMBOBOX) && !control.disabled && !SKIPPED.includes(control.type) && shownControl(control)));
  const years = new Set(usable.map(yearOf));
  const formOf = (control) => control.form ?? control.closest("form");
  const visible = usable.filter((control) => !years.has(control));
  const forms = new Set(visible.map(formOf).filter(Boolean));
  const withFile = [...forms].filter((f) => visible.some((c) => formOf(c) === f && c.tagName === "INPUT" && c.type === "file"));
  const controls = forms.size > 1 && withFile.length === 1 ? visible.filter((c) => formOf(c) === withFile[0]) : visible;
  const kindOf = (control) => widgets.has(control) ? "select"
    : control.tagName === "INPUT" ? (yearOf(control) ? "month" : TYPES[control.type] ?? "text") : control.tagName.toLowerCase();
  const keyOf = (control) => `${kindOf(control)} ${control.name}`;
  const sharing = new Map(); // how many radios or checkboxes share each name
  for (const control of controls) sharing.set(keyOf(control), (sharing.get(keyOf(control)) ?? 0) + 1);

  const clean = (label, control) =>
    (label.replace(MARK, "").trim() || control.name || control.type).slice(0, MAX_LABEL);
  // What a control shows, as fill.js's report reads it: it only reads properties.
  const shownValue = (control, widget, type, label) => {
    const text = (value) => ({ value: value === null ? null : String(value ?? "").slice(0, MAX_TEXT) });
    if (widget) return text(widget.input ? widget.input.value : words(widget.node));
    if (type === "file") return { file: control.files?.[0]?.name?.slice(0, MAX_LABEL) ?? null };
    if (type === "select") {
      const option = control.selectedOptions?.[0] ?? control.options?.[control.selectedIndex];
      return text(option?.value ? words(option) : null);
    }
    if (type === "checkbox") return text(control.checked ? label : null);
    if (type === "month") {
      const [month, year] = [String(control.value ?? ""), String(yearOf(control).value ?? "")];
      return text(month || year ? `${month}/${year}` : "");
    }
    return text(control.value);
  };
  const fields = [];
  const groups = new Map(), checked = new Map(); // a group's options checked, by group
  for (const control of controls) {
    const type = kindOf(control);
    const grouped = ["radio", "checkbox"].includes(type) && control.name && sharing.get(keyOf(control)) > 1;
    const widget = widgets.get(control);
    const label = widget ? widgetLabelOf(widget)
      : grouped ? groupLabelOf(control) : type === "month" ? monthLabelOf(control)
      : type === "file" ? fileLabelOf(control) : labelOf(control);
    const required = [control, widget?.input].some((c) => c?.required || c?.getAttribute("aria-required") === "true") ||
      MARK.test(label);
    if (!grouped) {
      const options = widget ? (open ? await optionsRead(widget) : [])
        : type === "select" ? [...control.options].filter((o) => o.value).map(words) : [];
      fields.push({ label: clean(label, control), type, required, options: options.slice(0, MAX_OPTIONS),
        section: sectionOf(control), ...(values ? shownValue(control, widget, type, clean(label, control)) : {}) });
      continue;
    }
    if (!groups.has(keyOf(control))) {
      groups.set(keyOf(control),
        { label: clean(label, control), type, required: false, options: [], section: sectionOf(control) });
      fields.push(groups.get(keyOf(control)));
      checked.set(groups.get(keyOf(control)), []);
    }
    const group = groups.get(keyOf(control));
    if (group.options.length < MAX_OPTIONS) group.options.push(clean(labelOf(control), control));
    if (control.checked) checked.get(group).push(clean(labelOf(control), control).slice(0, MAX_TEXT));
    group.required ||= required;
  }
  for (const [group, on] of values ? checked : []) group.value = group.type === "radio" ? (on[0] ?? null) : on;
  return fields;
}

// The visible text of a form's page, sent when readForm finds no control (a custom widget, a
// shadow DOM) so ApplAI's form_capture agent reads the fields in it. It only reads: no click, no
// event. Chrome sends it alone too. Tested on a fictional page: frontend/src/extension-forms.test.ts.
export function readText(root = document) {
  const MAX_TEXT = 20000; // what ApplAI accepts (applai.browser.MAX_TEXT)
  const SKIPPED = ["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"];
  const parts = [];
  let size = 0;
  const add = (words) => {
    const text = (words ?? "").replace(/\s+/g, " ").trim();
    if (text) parts.push(text);
    size += text.length + 1;
  };
  const read = (node) => {
    for (const child of node.childNodes) {
      if (size > MAX_TEXT) return;
      if (child.nodeType === 3) add(child.data); // text
      if (child.nodeType !== 1) continue; // not an element
      const hidden = child.hidden || child.getAttribute("aria-hidden") === "true" ||
        child.checkVisibility?.() === false; // jsdom has no checkVisibility
      if (hidden || SKIPPED.includes(child.tagName.toUpperCase())) continue;
      add(child.getAttribute("aria-label")); // a custom widget's name is often only there
      add(child.getAttribute("placeholder"));
      if (child.shadowRoot) read(child.shadowRoot); // an open one; a closed one is not readable
      read(child);
    }
  };
  read(root.body ?? root);
  const text = parts.join(" ").slice(0, MAX_TEXT);
  return /[\ud800-\udbff]$/.test(text) ? text.slice(0, -1) : text; // no half of a character
}

// A page's HTML as its scripts drew it: Google draws its jobs with JavaScript, so a fetch of its
// page never shows them (background.js reads Google's pages in a tab with this).
export function readHtml(root = document) {
  return root.documentElement.outerHTML;
}
