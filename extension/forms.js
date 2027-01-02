// The form reader the extension runs in a form's tab (chrome.scripting.executeScript): it lists
// the form's controls, each with its label, type, whether it is required, and its options. It
// types nothing and submits nothing. A dropdown button (button[aria-haspopup="listbox"]) or a
// search-select (role="combobox") is a select whose options the page draws once opened: when open
// is true, the button is clicked, the search-select's input focused and given ArrowDown, its
// list (aria-controls) read as it loads (a search-select ArrowDown did not open within a second is
// pressed and clicked, as Greenhouse's open on the mouse), then closed with Escape; a file input
// alone in its fieldset or group is named by it, not by its button, one sharing its label with another
// by its block's heading; never a button whose own label holds a send word, and any submit the click
// starts is cancelled, as the lock does (ADR 0003, 0011).
// A section's add button is clicked as these are, once, to read one add-another block's fields.
// A file input taking several files is multiple; a text box's maxlength is its max_chars.
// With values, each field also gives what it shows: its value, a file input its files' names; read before a send (background.js), with open false: no click.
// Without values, a field whose label is only its control's type, not drawn yet or never, is unnamed.
// Open shadow roots are read as shown; no script reads a closed one.
// Chrome sends its source alone into the page, so everything it uses is inside it. Tested on fictional
// forms: frontend/src/extension-forms.test.ts, extension-lists.test.ts, extension-blocks.test.ts, extension-shadow.test.ts.
export async function readForm(root, open = true, values = false) {
  root ??= document; // Chrome passes null for a root it cannot send
  const TYPES = { email: "email", tel: "phone", file: "file", radio: "radio", checkbox: "checkbox", password: "password" };
  const SKIPPED = ["hidden", "submit", "button", "reset", "image"], HEADINGS = "h1, h2, h3, h4, h5, h6";
  const MARK = /\s*[*✱]\s*$/; // a required field's mark at the end of its label
  const MAX_LABEL = 1000, MAX_OPTIONS = 500; // what applAI accepts (applai.browser.FormField)
  const MAX_TEXT = 20000; // of a value (applai.browser.FieldShown)
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/; // as lock.js's
  const LISTBOX = 'button[aria-haspopup="listbox"]', SEARCH = 'input[data-uxi-widget-type="selectinput"]';
  const COMBOBOX = `[role="combobox"], ${SEARCH}`; // Workday's search list has no role
  const LOADED_WITHIN_MS = 5000; // options a list draws after it opens
  const KEY_WITHIN_MS = 1000; // a search-select's wait for ArrowDown before it is clicked
  // A captcha's response field is the captcha's, never a question: named or with the id of one
  // of its responses, or inside an element send.js's CAPTCHA selector matches.
  const CAPTCHA = 'iframe[src*="captcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha';
  const RESPONSES = ["g-recaptcha-response", "h-captcha-response", "cf-turnstile-response"];
  const ROWS = '[data-automation-id="activeListContainer"]'; // a list's rows, their checkboxes none of the form's
  const win = root.defaultView ?? globalThis;
  // The page as the candidate sees it, through open shadow roots: a root's nodes at its host's place,
  // those a slot shows at the slot's, each once. fill.js and panel/page.js have the same lines.
  const slotted = (node) => (node.localName === "slot" ? node.assignedNodes() : []);
  const inside = (node) => [...(slotted(node).length ? slotted(node) : (node.shadowRoot ?? node).childNodes)];
  const all = (node, selector, found = []) => {
    for (const el of node ? inside(node).filter(({ nodeType }) => nodeType === 1) : []) {
      if (el.matches(selector)) found.push(el);
      all(el, selector, found);
    }
    return found;
  };
  const one = (node, selector) => all(node, selector)[0];
  const up = (node) => node.assignedSlot ?? node.parentElement ?? node.getRootNode().host ?? null;
  // closest, through slots and hosts; then an id in the node's own root, else in those around it.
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
  // What names a control its own root does not: its nearest host with a name, or the labels wrapping
  // that host or for its id (for the control's, when slotted in it). None once a host holds another
  // field shown, or any other for a hidden control: the name may be that one's.
  const hostLabels = (control, at = up(control)) => {
    const others = at?.shadowRoot ? all(at, "input, select, textarea").filter((c) => c !== control && !SKIPPED.includes(c.type)) : [];
    if (!at || others.some((c) => shown(c) || !shown(control))) return [];
    const labels = !at.shadowRoot ? [] : named(at) ? [at] : [[at.shadowRoot, control.id], [at.getRootNode(), at.id]].flatMap(([tree, id]) =>
      [...tree.querySelectorAll("label")].filter((l) => (l.htmlFor ? l.htmlFor === id : l === around(control, "label"))));
    return labels.length ? labels : hostLabels(control, up(at));
  };
  const hostLabelOf = (control) => hostLabels(control).map((l) => (l.shadowRoot ? named(l) : ownWords(l))).join(" ").trim();
  const captcha = (c) => RESPONSES.includes(c.name) || RESPONSES.includes(c.id) || Boolean(around(c, CAPTCHA));
  const labelOf = (control) =>
    named(control) || [...(control.labels ?? [])].map(ownWords).join(" ").trim() || hostLabelOf(control) ||
    control.getAttribute("placeholder")?.trim() || control.name;
  const groupLabelOf = (control) => words(one(around(control, "fieldset"), "legend")) ||
    named(around(control, '[role="radiogroup"], [role="group"]')) || control.name;

  // A file input alone in its fieldset or group is named by that group (its legend, name or first
  // heading): its own label is often the attach button's text (Greenhouse's « Joindre »).
  const fileLabelOf = (control) => {
    const group = around(control, 'fieldset, [role="group"]');
    const alone = group && all(group, 'input[type="file"]').length === 1;
    return (alone && (words(one(group, "legend")) || named(group) || words(one(group, HEADINGS)))) || labelOf(control);
  };

  // Workday's month/year pair is one "month" field, at its month input; its year input is none.
  const yearOf = (control) =>
    control.getAttribute("data-automation-id") === "dateSectionMonth-input"
      ? control.closest('[data-automation-id="dateInputWrapper"]')
        ?.querySelector('input[data-automation-id="dateSectionYear-input"]') ?? null
      : null;
  const monthLabelOf = (control) =>
    [...(control.labels ?? [])].map(ownWords).join(" ").trim() ||
    words(one(around(control, "fieldset"), "legend")) || labelOf(control);

  // A visible dropdown button, or search-select with its input; a widget in another is part of it.
  const fold = (text) =>
    (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  // Hidden behind a box, a button or a dropzone, a control is shown by its label; around its host, only these types.
  const shownControl = (c) => shown(c) || [...(c.labels ?? [])].some(shown) ||
    (["file", "radio", "checkbox"].includes(c.type) && hostLabels(c).some(shown));
  const widgetOf = (node) => {
    if (!node.matches(`${LISTBOX}, ${COMBOBOX}`) || around(up(node), `${LISTBOX}, ${COMBOBOX}`)) return null;
    const input = node.matches(LISTBOX) ? null : node.matches("input") ? node : one(node, "input");
    if ((!input && !node.matches(LISTBOX)) || !shown(node) || node.disabled || input?.disabled) return null;
    return { node, input };
  };
  const widgetLabelOf = ({ node, input }) =>
    [...((input ?? node).labels ?? [])].map(ownWords).join(" ").trim() || named(node) || named(input) ||
    hostLabelOf(input ?? node) || (input ? input.getAttribute("placeholder")?.trim() || input.name : words(node));
  const listOf = ({ node, input }) =>
    byId(input ?? node, node.getAttribute("aria-controls") || input?.getAttribute("aria-controls") || "");
  const press = (el, key) =>
    el.dispatchEvent(new (win.KeyboardEvent ?? KeyboardEvent)("keydown", { key, bubbles: true, composed: true }));
  // A click is never on an element whose own label holds a send word, and any submit
  // it starts cancelled (ADR 0003): a submit in a shadow root is heard there only.
  const click = (el, pressed = false) => {
    if (!shown(el) || [words(el), el.getAttribute("aria-label"), el.getAttribute("title")].some((l) => SEND.test(fold(l)))) {
      return false;
    }
    const FormProto = (win.HTMLFormElement ?? HTMLFormElement).prototype;
    const cancel = (event) => event.preventDefault();
    const submit = FormProto.submit;
    const trees = [win, ...all(root, "*").map(({ shadowRoot }) => shadowRoot).filter(Boolean)];
    for (const tree of trees) tree.addEventListener("submit", cancel, true);
    FormProto.submit = () => {};
    try {
      // Some selects (react-select, Greenhouse's) open on the mouse press, not on the click.
      if (pressed) el.dispatchEvent(new (win.MouseEvent ?? MouseEvent)("mousedown", { bubbles: true, composed: true, cancelable: true, button: 0 }));
      el.click();
    } finally {
      for (const tree of trees) tree.removeEventListener("submit", cancel, true);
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
      options = list && shown(list) ? all(list, '[role="option"]').filter(shown) : [];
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
    [el.tagName === "INPUT" ? el.value : words(el), el.getAttribute("aria-label"), el.getAttribute("title")]
      .map(fold).filter(Boolean);
  const adds = () => all(root, 'button, input[type="button"], [role="button"]').filter((b) =>
    shown(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true" && around(b, SECTION) &&
    labelsOf(b).length && labelsOf(b).every((label) => ADD.includes(label)));
  const hasField = (section) => all(section, `input, select, textarea, ${LISTBOX}, ${COMBOBOX}`)
    .some((c) => c.matches(LISTBOX) || !SKIPPED.includes(c.type));
  const added = new Set();
  for (const add of open ? adds() : []) {
    const section = around(add, SECTION);
    if (added.has(section) || hasField(section)) continue;
    added.add(section);
    if (!click(add)) continue;
    for (const until = Date.now() + LOADED_WITHIN_MS; !hasField(section) && Date.now() < until;) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }
  // A field's section: the closest section around it that is an add button's, named by its
  // legend, aria-label or labelledby, else its first heading; else null.
  const holders = new Set(adds().map((b) => around(b, SECTION)));
  const nameOf = (section) => (words(section.querySelector(":scope > legend")) || named(section) ||
    words(one(section, HEADINGS))).slice(0, MAX_LABEL) || null;
  const sectionOf = (control) => {
    let section = around(control, SECTION);
    while (section && !holders.has(section)) section = around(up(section), SECTION);
    return section ? nameOf(section) : null;
  };

  const found = all(root, `input, select, textarea, ${LISTBOX}, ${COMBOBOX}`)
    .filter((control) => !captcha(control) && !around(control, ROWS));
  const widgets = new Map(found.map((node) => [node, widgetOf(node)]).filter(([, widget]) => widget));
  const usable = found.filter((control) => widgets.has(control) || (control.matches("input, select, textarea") &&
    !around(control, COMBOBOX) && !control.disabled && !SKIPPED.includes(control.type) && shownControl(control)));
  const years = new Set(usable.map(yearOf));
  const formOf = (control) => control.form ?? around(control, "form");
  const visible = usable.filter((control) => !years.has(control));
  const forms = new Set(visible.map(formOf).filter(Boolean));
  const withFile = [...forms].filter((f) => visible.some((c) => formOf(c) === f && c.tagName === "INPUT" && c.type === "file"));
  const controls = forms.size > 1 && withFile.length === 1 ? visible.filter((c) => formOf(c) === withFile[0]) : visible;
  const kindOf = (control) => widgets.has(control) ? "select"
    : control.tagName === "INPUT" ? (yearOf(control) ? "month" : TYPES[control.type] ?? "text") : control.tagName.toLowerCase();
  // Workday names a checkbox alike in every block: a group is its name in its closest box.
  const BOX = 'fieldset, [role="radiogroup"], [role="group"], [data-automation-id^="formField-"]', boxes = new Map();
  const numbered = (node) => boxes.get(node) ?? boxes.set(node, boxes.size).get(node);
  // A radio or checkbox group is also its shadow root's: the first, going up the hosts, with two of its name.
  const treeOf = (c, tree = c.getRootNode()) => tree.host &&
    all(tree, `input[type="${c.type}"]`).filter((o) => o.name === c.name).length < 2 ? treeOf(c, tree.host.getRootNode()) : tree;
  const keyOf = (c) => `${kindOf(c)} ${c.name} ${numbered(around(c, BOX))} ${numbered(treeOf(c))}`;
  const sharing = new Map(); // how many radios or checkboxes share each name
  for (const control of controls) sharing.set(keyOf(control), (sharing.get(keyOf(control)) ?? 0) + 1);

  const nameOfField = (label, control) => label.replace(MARK, "").trim() || control.name; // "": no name yet
  const clean = (label, control) => (nameOfField(label, control) || control.type).slice(0, MAX_LABEL);
  // File inputs shown under one label (a dropzone's text) are told apart by their block's heading, each
  // by the one of its nearest ancestor holding any, if that holds no other heading nor file input shown.
  const filesIn = (node) => all(node, 'input[type="file"]').filter(shownControl);
  const headingOf = (at, heads = at ? all(at, HEADINGS).filter((h) => shown(h) && words(h)) : []) => at && !heads.length
    ? headingOf(up(at)) : heads.length === 1 && filesIn(at).length === 1 ? words(heads[0]) : "";
  const fileNameOf = (control, own = (c) => clean(fileLabelOf(c), c)) =>
    (filesIn(root).filter((c) => own(c) === own(control)).length > 1 && headingOf(up(control))) || fileLabelOf(control);
  // What a control shows: it only reads properties.
  const shownValue = (control, widget, type, label) => {
    const text = (value) => ({ value: value === null ? null : String(value ?? "").slice(0, MAX_TEXT) });
    if (widget) return text(widget.input ? widget.input.value : words(widget.node));
    if (type === "file") return { file: [...(control.files ?? [])].map((f) => f.name).join(", ").slice(0, MAX_LABEL) || null };
    if (type === "select") {
      const option = control.selectedOptions?.[0] ?? control.options?.[control.selectedIndex];
      return text(option?.value ? words(option) : null);
    }
    if (type === "checkbox") return text(control.checked ? label : null);
    if (type === "month") {
      const [month, year] = [String(control.value ?? ""), String(yearOf(control).value ?? "")];
      return text(month || year ? `${month.padStart(2, "0")}/${year}` : ""); // Workday shows 3 for 03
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
      : type === "file" ? fileNameOf(control) : labelOf(control);
    const required = [control, widget?.input].some((c) => c?.required || c?.getAttribute("aria-required") === "true") ||
      MARK.test(label) || (type === "file" && MARK.test(fileLabelOf(control)));
    if (!grouped) {
      const options = widget ? (open && !widget.input?.matches(SEARCH) ? await optionsRead(widget) : [])
        : type === "select" ? [...control.options].filter((o) => o.value).map(words) : [];
      fields.push({ label: clean(label, control), type, required, options: options.slice(0, MAX_OPTIONS),
        section: sectionOf(control), ...(type === "file" && control.multiple ? { multiple: true } : {}),
        ...(["text", "textarea"].includes(type) && control.maxLength > 0 ? { max_chars: control.maxLength } : {}),
        ...(values ? shownValue(control, widget, type, clean(label, control))
          : nameOfField(label, control) ? {} : { unnamed: true }) });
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

// Run in the page, alone: whether it asks for a file (a CV) outside the form of its password field: an
// application form beside a sign-in, no sign-in page (ADR 0020), though its file inputs are hidden. That
// is a button, or a file input's label, shown, whose own words start by choosing, adding or uploading a
// file or a CV. In doubt, false: a password in no form, a CV template, a question, an account named.
export function asksFile(root) {
  root ??= document;
  const win = root.defaultView ?? globalThis;
  // The page as the candidate sees it, as readForm's lines.
  const slotted = (node) => (node.localName === "slot" ? node.assignedNodes() : []);
  const inside = (node) => [...(slotted(node).length ? slotted(node) : (node.shadowRoot ?? node).childNodes)];
  const all = (node, selector, found = []) => {
    for (const el of inside(node).filter(({ nodeType }) => nodeType === 1)) {
      if (el.matches(selector)) found.push(el);
      all(el, selector, found);
    }
    return found;
  };
  const up = (node) => node.assignedSlot ?? node.parentElement ?? node.getRootNode().host ?? null;
  const around = (node, selector) => (!node || node.matches(selector) ? node ?? null : around(up(node), selector));
  const seen = (el) => !around(el, '[hidden], [aria-hidden="true"]') && el.checkVisibility?.({ checkOpacity: true, checkVisibilityCSS: true }) !== false;
  const textOf = (node) => node.nodeType === 3 ? node.data : node.nodeType !== 1 || node.matches("style, script") ||
    win.getComputedStyle(node).display === "none" ? "" : inside(node).map(textOf).join(" ");
  const formOf = (control) => control.form ?? around(control, "form");

  const passwords = all(root, 'input[type="password"]'), forms = passwords.map(formOf);
  if (!passwords.some(seen) || passwords.some((p, i) => seen(p) && !forms[i])) return false;
  const CV = "(c ?v|curriculum|resume)", TEMPLATE = "(?! (vitae )?(types?|vierges?|modeles?|exemples?|templates?|samples?|examples?|builder)\\b)";
  // « Télécharger » is also to download: « un » file or the candidate's. A « résumé » is a CV in English only.
  const MINE = "(un|votre|vos|mon|mes|ton|tes) ", FILE = `(fichiers?|files?|(c ?v|curriculum)${TEMPLATE})\\b`;
  const VERB = "(choisi(r|s|ssez)|selectionne[rz]?|ajoute[rz]?|joindre|joignez|televerse[rz]?|importe[rz]?|depose[rz]?|charge[rz]?) ";
  const FR = new RegExp(`^(${CV} )?(${VERB}(${MINE}|(le|les|des) )?|telecharge[rz]? ${MINE})(nouveau |autre )?${FILE}`);
  const EN = new RegExp(`^(${CV} )?(choose|select|add|upload|attach|import) ((an?|the|your|my) )?(new |another )?(${FILE}|resume${TEMPLATE}\\b)`);
  const DOUBT = /\b(connect\w*|connexion|compte|account|login|(sign|log)(ed|ged|ing|ging)? in|plus tard|later)\b/;
  const fold = (text) => text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const asks = (el) => {
    const text = [el.tagName === "INPUT" ? el.value : textOf(el), el.getAttribute("aria-label") ?? ""].find(fold) ?? "";
    return [FR, EN].some((says) => says.test(fold(text))) && !DOUBT.test(fold(text)) && !text.includes("?");
  };
  return all(root, 'button, input[type="button"], [role="button"], label').some((el) => {
    const input = el.localName === "label" ? el.control : el;
    return input && (input === el || input.type === "file") && !input.matches(':disabled, [aria-disabled="true"]') &&
      ![formOf(input), formOf(el)].some((form) => form && forms.includes(form)) && seen(el) && asks(el);
  });
}

// A page's HTML as its scripts drew it: Google draws its jobs with JavaScript, so a fetch of its
// page never shows them (background.js reads Google's pages in a tab with this).
export function readHtml(root = document) {
  return root.documentElement.outerHTML;
}

// Whether Welcome to the Jungle's matches page shows a card, or the signed-out landing instead
// (applai.watch.wttj reads the same two); its script draws them after the page loads.
export function matchesDrawn(root = document) {
  return !!root.querySelector('[data-testid^="job-card-"]') || root.body.innerText.includes("Parlez-nous de vous");
}
