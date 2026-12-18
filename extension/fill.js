// The code fill the extension runs in a form's tab (chrome.scripting.executeScript, ADR 0019): it
// carries out applAI's fill actions ({field, label, kind, value}, applai.form.filling.FillAction)
// by field index in readForm's order (forms.js, with open false), and gives for each action held,
// option_missing (a choose whose option the field lacks: the field is left as it was) or not_held
// (read back, the field does not show the value). A field already showing its value is left
// untouched, so a second run types nothing; a field at the index without the action's label is the
// page changed, and nothing is typed there. Text, e-mail, phone, textarea and Workday's month and
// year: the native value setter, then input, change and blur; a select: the option's value, so;
// a dropdown button: clicked, then its option; radios and checkboxes: clicked; a file input: a
// DataTransfer of the files its attach actions name (files[slot]: {name, type, base64}). It never
// clicks a control whose label holds a send or next word (lock.js's): the caller turns pages.
// While it runs, a click on such a control and every submit are cancelled (ADR 0003, 0011).
// Chrome sends its source alone into the page, so everything it uses is inside it. Tested on a
// fictional form: frontend/src/extension-fill.test.ts.
export async function fillFields(root, actions, files = {}) {
  root ??= document; // Chrome passes null for a root it cannot send
  actions ??= [];
  files ??= {};
  // What readForm lists, in its order: its constants and helpers, as forms.js has them.
  const TYPES = { email: "email", tel: "phone", file: "file", radio: "radio", checkbox: "checkbox", password: "password" };
  const SKIPPED = ["hidden", "submit", "button", "reset", "image"];
  const MARK = /\s*[*✱]\s*$/, MAX_LABEL = 1000;
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/, NEXT = /\b(suivant|next|continuer|continue)\b/;
  const CONTROL = 'button, input[type="submit"], input[type="button"], input[type="image"], a, [role="button"]';
  const LISTBOX = 'button[aria-haspopup="listbox"]', COMBOBOX = '[role="combobox"]';
  const LOADED_WITHIN_MS = 5000; // options a list draws after it opens
  const CAPTCHA = 'iframe[src*="captcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha';
  const RESPONSES = ["g-recaptcha-response", "h-captcha-response", "cf-turnstile-response"];
  const captcha = (c) => RESPONSES.includes(c.name) || RESPONSES.includes(c.id) || Boolean(c.closest(CAPTCHA));
  const win = root.defaultView ?? globalThis;
  const words = (node) => (node?.textContent ?? "").replace(/\s+/g, " ").trim();
  const ownWords = (label) => {
    const copy = label.cloneNode(true);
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
  const fileLabelOf = (control) => {
    const group = control.closest('fieldset, [role="group"]');
    const alone = group && group.querySelectorAll('input[type="file"]').length === 1;
    return (alone && (words(group.querySelector("legend")) || named(group) ||
      words(group.querySelector("h1, h2, h3, h4, h5, h6")))) || labelOf(control);
  };
  const yearOf = (control) =>
    control.getAttribute("data-automation-id") === "dateSectionMonth-input"
      ? control.closest('[data-automation-id="dateInputWrapper"]')
        ?.querySelector('input[data-automation-id="dateSectionYear-input"]') ?? null
      : null;
  const monthLabelOf = (control) =>
    [...(control.labels ?? [])].map(ownWords).join(" ").trim() ||
    words(control.closest("fieldset")?.querySelector("legend")) || labelOf(control);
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
  const clean = (label, control) => (label.replace(MARK, "").trim() || control.name || control.type).slice(0, MAX_LABEL);

  const found = [...root.querySelectorAll(`input, select, textarea, ${LISTBOX}, ${COMBOBOX}`)].filter((c) => !captcha(c));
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
  const sharing = new Map();
  for (const control of controls) sharing.set(keyOf(control), (sharing.get(keyOf(control)) ?? 0) + 1);
  const entries = [], groups = new Map(); // readForm's fields: {label, type, node, widget, options}
  for (const control of controls) {
    const type = kindOf(control), widget = widgets.get(control);
    if (!(["radio", "checkbox"].includes(type) && control.name && sharing.get(keyOf(control)) > 1)) {
      const label = widget ? widgetLabelOf(widget)
        : type === "month" ? monthLabelOf(control) : type === "file" ? fileLabelOf(control) : labelOf(control);
      entries.push({ label: clean(label, control), type, node: control, widget, options: null });
      continue;
    }
    if (!groups.has(keyOf(control))) {
      groups.set(keyOf(control), { label: clean(groupLabelOf(control), control), type, options: [] });
      entries.push(groups.get(keyOf(control)));
    }
    groups.get(keyOf(control)).options.push({ label: clean(labelOf(control), control), node: control });
  }

  // What a field shows, and what an action wants it to show, in one form: equal, it holds.
  const shownOf = (entry) => {
    const { node, widget, options, type } = entry;
    if (widget) return words(widget.node);
    if (options) return options.filter((o) => o.node.checked).map((o) => o.label).sort();
    if (type === "file") return [...(node.files ?? [])].map((f) => f.name).join(", ");
    if (type === "select") return node.selectedOptions?.[0]?.value ? words(node.selectedOptions[0]) : null;
    if (type === "checkbox") return node.checked;
    if (type === "month") return `${node.value}/${yearOf(node).value}`;
    return node.value;
  };
  const attached = (field) => actions.filter((a) => a.field === field && a.kind === "attach").map((a) => files[String(a.value)]);
  const wantOf = (entry, { field, kind, value }) => {
    const list = Array.isArray(value) ? value.map(String) : [String(value)];
    if (kind === "attach") return attached(field).every((f) => f?.name) ? attached(field).map((f) => f.name).join(", ") : undefined;
    if (kind === "fill") return typeof value !== "string" || (entry.type === "month" && !/^(0[1-9]|1[0-2])\/\d{4}$/.test(value)) ? undefined : value;
    if (entry.options) return [...list].sort();
    return entry.type === "checkbox" ? list.length > 0 : (list[0] ?? null);
  };
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

  const Ev = win.Event ?? Event;
  const typeIn = (el, text) => {
    const set = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value")?.set;
    if (set) set.call(el, text); else el.value = text;
    for (const type of ["input", "change", "blur"]) el.dispatchEvent(new Ev(type, { bubbles: type !== "blur" }));
  };
  const blocked = (el) => [el.tagName === "INPUT" ? el.value : el.textContent, el.getAttribute("aria-label"),
    el.getAttribute("title")].some((label) => SEND.test(fold(label)) || NEXT.test(fold(label)));
  const click = (el) => {
    if (blocked(el)) return false;
    el.click();
    return true;
  };
  const press = (el, key) => el.dispatchEvent(new (win.KeyboardEvent ?? KeyboardEvent)("keydown", { key, bubbles: true }));
  // A dropdown button's option, clicked in the list it controls: null, else why it is not chosen.
  const pick = async (widget, label) => {
    if (!click(widget.node)) return "not_held";
    let options = [];
    for (const until = Date.now() + LOADED_WITHIN_MS; ;) { // real time: an inactive tab's timers are slow
      const list = listOf(widget);
      options = list && shown(list) ? [...list.querySelectorAll('[role="option"]')].filter(shown) : [];
      if (options.length || Date.now() >= until) break;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    const option = options.find((o) => words(o) === label);
    const picked = Boolean(option) && click(option);
    if (listOf(widget) && shown(listOf(widget))) press(widget.node, "Escape");
    return picked ? null : option || !options.length ? "not_held" : "option_missing";
  };
  const attach = (el, payloads) => {
    const made = payloads.map(({ name, type, base64 }) => {
      const raw = atob(base64 ?? ""), bytes = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
      return new (win.File ?? File)([bytes], name, { type: type || "application/pdf" });
    });
    const DT = win.DataTransfer ?? globalThis.DataTransfer;
    if (typeof DT === "function") {
      const transfer = new DT();
      made.forEach((file) => transfer.items.add(file));
      el.files = transfer.files;
    } else Object.defineProperty(el, "files", { value: made, configurable: true }); // jsdom has none
    for (const type of ["input", "change"]) el.dispatchEvent(new Ev(type, { bubbles: true }));
  };
  // The action carried out: null, else why it is not (option_missing, not_held).
  const act = async (entry, action, wanted) => {
    const { node, widget, options, type } = entry;
    if (widget) return pick(widget, wanted);
    if (action.kind === "attach") attach(node, attached(action.field));
    else if (type === "month") {
      typeIn(node, wanted.slice(0, 2));
      typeIn(yearOf(node), wanted.slice(3));
    } else if (action.kind === "fill") typeIn(node, wanted);
    else if (type === "select") {
      const option = [...node.options].find((o) => o.value && words(o) === wanted);
      if (!option) return "option_missing";
      typeIn(node, option.value);
    } else if (!options) click(node); // a lone checkbox: it shows the other state
    else if (wanted.some((label) => !options.some((o) => o.label === label))) return "option_missing";
    else {
      // A checkbox clicked to its wanted state; a radio only to check it (a click unchecks none).
      const toClick = options.filter((o) => o.node.checked !== wanted.includes(o.label) && !(type === "radio" && o.node.checked));
      toClick.forEach((o) => click(o.node));
    }
    return null;
  };
  const KINDS = { fill: ["text", "email", "phone", "textarea", "month"], choose: ["select", "radio", "checkbox"], attach: ["file"] };
  const carry = async (action) => {
    const entry = entries[action.field];
    if (!entry || entry.label !== action.label || !KINDS[action.kind]?.includes(entry.type) || entry.widget?.input) return "not_held";
    const wanted = wantOf(entry, action);
    if (wanted === undefined) return "not_held";
    if (same(shownOf(entry), wanted)) return "held";
    return (await act(entry, action, wanted)) ?? (same(shownOf(entry), wanted) ? "held" : "not_held");
  };

  // While it runs, every submit and any click on a send or next control is cancelled, before the
  // page's own handlers (ADR 0003): a page's script reacting to a fill clicks none.
  const cancel = (event) => {
    const control = event.type === "submit" ? null : event.target?.closest?.(CONTROL);
    if (event.type === "submit" || (control && blocked(control))) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  };
  const FormProto = (win.HTMLFormElement ?? HTMLFormElement).prototype;
  const submit = FormProto.submit;
  for (const type of ["submit", "click"]) win.addEventListener(type, cancel, true);
  FormProto.submit = () => {};
  try {
    const results = [];
    for (const action of actions) results.push({ field: action.field, result: await carry(action) });
    return results;
  } finally {
    for (const type of ["submit", "click"]) win.removeEventListener(type, cancel, true);
    FormProto.submit = submit;
  }
}
