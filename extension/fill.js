// The code fill the extension runs in a form's tab (chrome.scripting.executeScript, ADR 0019): it carries out applAI's fill
// actions (applai.form.code_fields.FillAction) by field index in readForm's order (forms.js, open false), and gives for each
// held, option_missing (the choice lacks the option: left as it was) or not_held (read back, the field does not show the
// value). A field showing its value is left untouched; one at the index without the action's label is the page changed:
// nothing is typed. A country-code select planned by its code (+33) and country is chosen by the option holding the code,
// else the country's name, none: not_held, and the phone (its dial) is typed with the code. Text: native value setter, then
// input, change, blur; select: its option's value; dropdown button: clicked, then its option; radio, checkbox: clicked; file
// input: a DataTransfer of the files (files[value]: {name, type, base64}). Workday's month and year pair is one field, given
// MM/YYYY; its search list (multiselect) gets each value typed, Enter pressed once if no list shows, and the row written as
// the value clicked; not found, each of its alternatives in order, up to the first found. An add-another section the actions
// name more blocks of than it shows gets its « Add » clicked until it holds them. A one-page form's flat experience or
// education block that refuses its values gets the block before it saved first, once: the button between them labelled to
// save or add (« Enregistrer »), never a submit nor one holding « valider »; with none, nothing is clicked and the block is
// not_held. It never clicks a control whose label holds a send or next word (lock.js's); while it runs, such a click and
// every submit are cancelled (ADR 0003, 0011), but the candidate's own: their next or send ends it with null (ADR 0024), and
// a fill started meanwhile waits for it. Chrome sends its source alone, so everything it uses is inside it. Tested:
// extension-{fill,fill-workday,fill-blocks,shadow}.test.ts.
export async function fillFields(root, actions, files) {
  root ??= document; // Chrome passes null for a root it cannot send
  [actions, files] = [actions ?? [], files ?? {}];
  // The fields readForm lists, in its order: its constants and helpers, as forms.js has them.
  const TYPES = { email: "email", tel: "phone", file: "file", radio: "radio", checkbox: "checkbox", password: "password" };
  const SKIPPED = ["hidden", "submit", "button", "reset", "image"], HEADINGS = "h1, h2, h3, h4, h5, h6";
  const MARK = /\s*[*✱]\s*$/, MAX_LABEL = 1000, LOADED_WITHIN_MS = 5000; // options a list draws once open
  const SEND = /\b(envoyer|soumettre|postuler|submit|apply)\b/, NEXT = /\b(suivant|next|continuer|continue)\b/;
  const CONTROL = 'button, input[type="submit"], input[type="button"], input[type="image"], a, [role="button"]';
  const LISTBOX = 'button[aria-haspopup="listbox"]', SEARCH = 'input[data-uxi-widget-type="selectinput"]';
  const COMBOBOX = `[role="combobox"], ${SEARCH}`; // Workday's search list has no role
  const CAPTCHA = 'iframe[src*="captcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha';
  const RESPONSES = ["g-recaptcha-response", "h-captcha-response", "cf-turnstile-response"];
  const win = root.defaultView ?? globalThis;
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
  const captcha = (c) => RESPONSES.includes(c.name) || RESPONSES.includes(c.id) || Boolean(around(c, CAPTCHA));
  const labelOf = (control) => named(control) || [...(control.labels ?? [])].map(ownWords).join(" ").trim() ||
    hostLabelOf(control) || control.getAttribute("placeholder")?.trim() || control.name || control.type;
  const groupLabelOf = (control) => words(one(around(control, "fieldset"), "legend")) ||
    named(around(control, '[role="radiogroup"], [role="group"]')) || control.name;
  const fileLabelOf = (control) => {
    const group = around(control, 'fieldset, [role="group"]');
    const alone = group && all(group, 'input[type="file"]').length === 1;
    return (alone && (words(one(group, "legend")) || named(group) || words(one(group, HEADINGS)))) || labelOf(control);
  };
  const fold = (text) => (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  const shownControl = (c) => shown(c) || [...(c.labels ?? [])].some(shown) ||
    (["file", "radio", "checkbox"].includes(c.type) && hostLabels(c).some(shown));
  const widgetOf = (node) => {
    if (!node.matches(`${LISTBOX}, ${COMBOBOX}`) || around(up(node), `${LISTBOX}, ${COMBOBOX}`)) return null;
    const input = node.matches(LISTBOX) ? null : node.matches("input") ? node : one(node, "input");
    if ((!input && !node.matches(LISTBOX)) || !shown(node) || node.disabled || input?.disabled) return null;
    return { node, input };
  };
  const widgetLabelOf = ({ node, input }) => [...((input ?? node).labels ?? [])].map(ownWords).join(" ").trim() ||
    named(node) || named(input) || hostLabelOf(input ?? node) ||
    (input ? input.getAttribute("placeholder")?.trim() || input.name : words(node));
  // Workday's search list controls none: its rows, no field of the form, are in the last list container shown.
  const ROWS = '[data-automation-id="activeListContainer"]';
  const listOf = ({ node, input }) =>
    byId(input ?? node, node.getAttribute("aria-controls") || input?.getAttribute("aria-controls") || "") ??
    (input?.matches(SEARCH) ? all(root, ROWS).filter(shown).at(-1) ?? null : null);
  const clean = (label, control) => (label.replace(MARK, "").trim() || control.name || control.type).slice(0, MAX_LABEL);
  // File inputs shown under one label are named by their block's heading.
  const filesIn = (node) => all(node, 'input[type="file"]').filter(shownControl);
  const headingOf = (at, heads = at ? all(at, HEADINGS).filter((h) => shown(h) && words(h)) : []) => at && !heads.length
    ? headingOf(up(at)) : heads.length === 1 && filesIn(at).length === 1 ? words(heads[0]) : "";
  const fileNameOf = (control, own = (c) => clean(fileLabelOf(c), c)) =>
    (filesIn(root).filter((c) => own(c) === own(control)).length > 1 && headingOf(up(control))) || fileLabelOf(control);
  // Workday's month/year pair is one "month" field, at its month input; its year input is none.
  const yearOf = (control) => control.getAttribute("data-automation-id") !== "dateSectionMonth-input" ? null
    : control.closest('[data-automation-id="dateInputWrapper"]')?.querySelector('input[data-automation-id="dateSectionYear-input"]') ?? null;
  const monthLabelOf = (c) => [...(c.labels ?? [])].map(ownWords).join(" ").trim() || words(one(around(c, "fieldset"), "legend")) || labelOf(c);
  // Workday's search list: the rows it holds are the selected items of its container.
  const MULTI = '[data-automation-id="multiSelectContainer"]', CHOSEN = '[data-automation-id="selectedItem"]';
  // A section's add button, as readForm finds it: the fields of its closest section are its blocks.
  const ADD = ["ajouter", "ajouter un autre", "add", "add another"];
  const SECTION = 'fieldset, section, [role="group"], [role="region"]', FIELDS = `input, select, textarea, ${LISTBOX}, ${COMBOBOX}`;
  const labelsOf = (el) => [el.tagName === "INPUT" ? el.value : words(el), el.getAttribute("aria-label"), el.getAttribute("title")].map(fold).filter(Boolean);
  const adds = () => all(root, 'button, input[type="button"], [role="button"]').filter((b) =>
    shown(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true" && around(b, SECTION) &&
    labelsOf(b).length && labelsOf(b).every((label) => ADD.includes(label)));

  const read = () => { // readForm's fields: {label, type, node, widget, options, multi}
    const found = all(root, FIELDS).filter((c) => !captcha(c) && !around(c, ROWS));
    const widgets = new Map(found.map((node) => [node, widgetOf(node)]).filter(([, widget]) => widget));
    const usable = found.filter((control) => widgets.has(control) || (control.matches("input, select, textarea") &&
      !around(control, COMBOBOX) && !control.disabled && !SKIPPED.includes(control.type) && shownControl(control)));
    const years = new Set(usable.map(yearOf));
    const visible = usable.filter((control) => !years.has(control));
    const formOf = (control) => control.form ?? around(control, "form");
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
    const sharing = new Map();
    for (const control of controls) sharing.set(keyOf(control), (sharing.get(keyOf(control)) ?? 0) + 1);
    const entries = [], groups = new Map();
    for (const control of controls) {
      const type = kindOf(control), widget = widgets.get(control);
      if (!(["radio", "checkbox"].includes(type) && control.name && sharing.get(keyOf(control)) > 1)) {
        const label = widget ? widgetLabelOf(widget) : type === "month" ? monthLabelOf(control)
          : type === "file" ? fileNameOf(control) : labelOf(control);
        const multi = around(widget?.input, MULTI);
        entries.push({ label: clean(label, control), type, node: control, widget, options: null, multi });
        continue;
      }
      if (!groups.has(keyOf(control))) {
        groups.set(keyOf(control), { label: clean(groupLabelOf(control), control), type, options: [] });
        entries.push(groups.get(keyOf(control)));
      }
      groups.get(keyOf(control)).options.push({ label: clean(labelOf(control), control), node: control });
    }
    return entries;
  };
  // The runs of fields of one add-another section: a block starts at each return of the run's first
  // label (applai.form.sections's). The template is its largest block, of size fields from template.
  const runsOf = (entries) => {
    const holders = new Set(adds().map((b) => around(b, SECTION))), runs = [];
    const holderOf = (node) => {
      let section = around(node, SECTION);
      while (section && !holders.has(section)) section = around(up(section), SECTION);
      return section;
    };
    entries.forEach((entry, i) => {
      const holder = holderOf(entry.node ?? entry.options[0].node), last = runs.at(-1);
      if (holder && last?.holder === holder && last.start + last.length === i) last.length += 1;
      else if (holder) runs.push({ holder, start: i, length: 1 });
    });
    for (const run of runs) {
      const labels = entries.slice(run.start, run.start + run.length).map((entry) => entry.label);
      const starts = labels.flatMap((label, k) => (label === labels[0] ? [k] : []));
      const sizes = starts.map((k, n) => (starts[n + 1] ?? labels.length) - k);
      run.size = Math.max(...sizes);
      run.template = starts[sizes.indexOf(run.size)];
    }
    return runs;
  };
  // How many fields each section holds in the fields to fill: applAI copies its template after
  // its last block for each block more it plans, so the actions past it, each with the label of its
  // place in a block, name one block more; one with another label is a field after the section,
  // and so are actions that each have the label of the field they name on the page as it is.
  const plannedOf = (entries, runs) => {
    const planned = new Map(), top = Math.max(-1, ...actions.map((a) => a.field));
    let shift = 0;
    for (const { holder, start, length, size, template } of runs) {
      let copies = 0;
      for (let c = 0, from = start + shift + length; from <= top; c += 1, from += size) {
        const inBlock = actions.filter((a) => a.field >= from && a.field < from + size);
        if (inBlock.some((a) => a.label !== entries[start + template + a.field - from].label)) break;
        if (inBlock.length && inBlock.every((a) => entries[a.field - shift]?.label === a.label)) break;
        if (inBlock.length) copies = c + 1;
      }
      planned.set(holder, length + copies * size);
      shift += copies * size;
    }
    return planned;
  };
  // An action's field on the page: its index in the fields to fill, less the blocks planned that
  // the page lacks; -1 in such a block.
  const locate = (index, runs, planned) => {
    let shift = 0;
    for (const { holder, start, length } of runs) {
      const begin = start + shift, wanted = planned.get(holder) ?? length;
      if (index < begin) break;
      if (index < begin + wanted) return index - begin < length ? start + index - begin : -1;
      shift += wanted - length;
    }
    return index - shift;
  };

  // What a field shows, and what an action wants it to show, in one form: equal, it holds.
  const shownOf = ({ node, widget, options, type, multi }) => {
    if (multi) return all(multi, CHOSEN).map(words).sort();
    if (widget) return words(widget.node);
    if (type === "month") {
      const [month, year] = [node.value ?? "", yearOf(node)?.value ?? ""];
      return month || year ? `${String(month).padStart(2, "0")}/${year}` : ""; // Workday shows 3 for 03
    }
    if (options) return options.filter((o) => o.node.checked).map((o) => o.label).sort();
    if (type === "file") return [...(node.files ?? [])].map((f) => f.name).join(", ");
    if (type === "select") return node.selectedOptions?.[0]?.value ? words(node.selectedOptions[0]) : null;
    if (type === "checkbox") return node.checked;
    return node.value;
  };
  // A field's files: those of its every attach action, a CV then a letter in one input.
  const attached = (field) => actions.filter((a) => a.field === field && a.kind === "attach").map((a) => files[String(a.value)]);
  // A country-code select the plan read with no options (its value: the code, the country's name):
  // the text of the option holding the code, else the country's name; undefined with none.
  const dialOf = (node, [code, country]) => {
    const texts = [...(node.options ?? [])].filter((o) => o.value).map(words);
    const held = new RegExp(`(?<![0-9])${code.replace("+", "\\+")}(?![0-9])`);
    return texts.find((text) => held.test(text)) ?? (country ? texts.find((text) => fold(text).includes(fold(country))) : undefined);
  };
  const wantOf = ({ node, type, options, multi }, { field, kind, value }) => {
    const list = Array.isArray(value) ? value.map(String) : [String(value)];
    if (kind === "choose" && type === "select" && /^\+[0-9]+$/.test(list[0])) return dialOf(node, list);
    if (kind === "attach") return attached(field).every((f) => f?.name) ? attached(field).map((f) => f.name).join(", ") : undefined;
    if (kind === "fill") return typeof value === "string" ? value : undefined;
    if (options || multi) return [...list].sort();
    return type === "checkbox" ? list.length > 0 : (list[0] ?? null);
  };
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  // A search list's rows, each with its alternatives in order (applai.form.workday.site_rows).
  const triedOf = (action) => [action.value].flat().map(String).map((row, i) => [row, ...(action.alternatives?.[i] ?? [])]);
  // What holds: a search list with alternatives shows one label of each row; any other field, what is wanted.
  const holds = (entry, action, wanted) => entry.multi && action.alternatives
    ? triedOf(action).every((labels) => labels.some((l) => shownOf(entry).includes(l))) : same(shownOf(entry), wanted);

  const Ev = win.Event ?? Event;
  const typeIn = (el, text, events = ["input", "change", "blur"]) => {
    const set = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value")?.set;
    if (set) set.call(el, text); else el.value = text;
    // As Chrome's own: out of a shadow root goes every event but change.
    for (const type of events) el.dispatchEvent(new Ev(type, { bubbles: type !== "blur", composed: type !== "change" }));
  };
  const blocked = (el) => labelsOf(el).some((label) => SEND.test(label) || NEXT.test(label));
  const click = (el) => !blocked(el) && (el.click(), true);
  const press = (el, key) => ["keydown", "keyup"].forEach((type) => // Workday searches on keyup
    el.dispatchEvent(new (win.KeyboardEvent ?? KeyboardEvent)(type, { key, bubbles: true, composed: true })));
  const wait = () => new Promise((resolve) => setTimeout(resolve, 100));
  const listShown = (widget) => Boolean(listOf(widget) && shown(listOf(widget)));
  const optionsOf = async (widget) => { // the options its list shows, once drawn
    for (const until = Date.now() + LOADED_WITHIN_MS; ;) { // real time: an inactive tab's timers are slow
      const options = listShown(widget) ? all(listOf(widget), '[role="option"]').filter(shown) : [];
      if (options.length || Date.now() >= until) return options;
      await wait();
    }
  };
  // The option written as label clicked, the list closed: null, else why it is not chosen.
  const choose = async (widget, label) => {
    const options = await optionsOf(widget);
    const option = options.find((o) => words(o) === label);
    const picked = Boolean(option) && click(option.querySelector('[data-automation-id="promptOption"]') ?? option);
    if (listShown(widget)) press(widget.input ?? widget.node, "Escape");
    return picked ? null : option || !options.length ? "not_held" : "option_missing";
  };
  // A dropdown button's option, clicked in the list it controls.
  const pick = async (widget, label) => click(widget.node) ? choose(widget, label) : "not_held";
  // A search list's row: its value typed, Enter pressed (a list shown before may be an older
  // search's, its rows dead); then wait until the rows are drawn again and show the row, the page
  // picked it (one match), or they stay the same 300 ms (Workday shows near rows, or « No Items. »);
  // the row clicked, held once its container shows it. Not found, the text cleared.
  const search = async (widget, label) => {
    const nodes = () => listShown(widget) ? all(listOf(widget), '[role="option"]').filter(shown) : [];
    const rows = () => nodes().map(words);
    const chosen = () => all(around(widget.input, MULTI), CHOSEN).some((c) => words(c) === label);
    widget.input.click();
    widget.input.focus();
    typeIn(widget.input, label, ["input"]);
    const old = nodes(), before = rows().join("|");
    press(widget.input, "Enter");
    let last = before, still = 0, changed = false;
    for (const until = Date.now() + LOADED_WITHIN_MS; !chosen() && Date.now() < until;) {
      await wait();
      const now = rows().join("|");
      [still, last] = [now === last ? still + 1 : 0, now];
      changed ||= now !== before || nodes().some((node) => !old.includes(node)); // drawn again, the same rows
      if (changed && (rows().includes(label) || (now && still >= 3))) break;
    }
    if (chosen()) { if (listShown(widget)) press(widget.input, "Escape"); return null; }
    let why = await choose(widget, label);
    for (const until = Date.now() + LOADED_WITHIN_MS; !why && !chosen() && Date.now() < until;) await wait();
    why ??= chosen() ? null : "not_held";
    if (why) typeIn(widget.input, "", ["input"]);
    return why;
  };
  // Workday's month picker (it refuses a month typed): opened, turned to the year, its month's tile
  // clicked. shortcut: « Next Year » is a next control the fill cancels, so a year ahead of the
  // picker's is not_held; open it to the fill if a form asks a future month.
  const pickMonth = async (icon, month, year) => {
    const PICKER = '[data-automation-id="monthPicker"]', stale = [...root.querySelectorAll(PICKER)];
    icon.click();
    let pop = null;
    const opened = () => [...root.querySelectorAll(PICKER)].find((p) => !stale.includes(p)) ?? null;
    for (const until = Date.now() + LOADED_WITHIN_MS; !(pop = opened()) && Date.now() < until;) await wait();
    const shownYear = () => Number(words(pop?.querySelector('[data-automation-id="monthPickerSpinner"]')).match(/\d{4}/)?.[0]);
    const [prev, next] = pop ? [...pop.querySelectorAll('button, [role="button"]')] : [];
    for (let n = 0, was = NaN; pop && n < 60 && shownYear() !== year && shownYear() !== was; n += 1) {
      was = shownYear();
      (was > year ? prev : next)?.click();
      await new Promise((resolve) => setTimeout(resolve, 30));
    }
    const tile = pop?.querySelectorAll('[data-automation-id="monthPickerTile"]')[month - 1];
    if (!tile || shownYear() !== year) {
      if (pop?.isConnected) press(pop, "Escape"); // left open, the next date's picker would be this one
      return "not_held";
    }
    tile.click();
    await new Promise((resolve) => setTimeout(resolve, 150));
    return null;
  };
  // A section's « Add » clicked until it holds its planned fields; no block within 5 s, or no « Add », stops it there.
  const lengthOf = (holder) => runsOf(read()).find((run) => run.holder === holder)?.length ?? 0;
  const addBlocks = async ({ holder, length, size }, wanted) => {
    for (let count = length; count < wanted; count += size) {
      const add = adds().find((b) => around(b, SECTION) === holder);
      if (!add || !click(add)) return;
      for (const until = Date.now() + LOADED_WITHIN_MS; lengthOf(holder) < count + size; await wait()) {
        if (Date.now() >= until) return;
      }
    }
  };
  // A one-page form's flat experience and education blocks (applai.texts.flat_blocks): runs of
  // fields in no section whose label's first folded word names one, a block ending before its
  // run's first label comes again; each {start, end} in the fields read.
  const flatOf = (entries) => {
    const sectioned = new Set(runsOf(entries).flatMap(({ start, length }) => Array.from({ length }, (_, k) => start + k)));
    const KIND = { experience: "experience", experiences: "experience", formation: "education", education: "education" };
    const blocks = [];
    entries.forEach((entry, i) => {
      const kind = sectioned.has(i) ? undefined : KIND[fold(entry.label).split(" ")[0]], last = blocks.at(-1);
      if (!kind) return;
      if (last?.kind === kind && last.end === i && entries[last.start].label !== entry.label) last.end += 1;
      else blocks.push({ kind, start: i, end: i + 1 });
    });
    return blocks;
  };
  // A block's save control: a shown button between its last field and the next block's first,
  // labelled to save or add, never one that submits a form nor one labelled as a send or next.
  const SAVE = /\b(enregistrer|save|ajouter|add)\b/, NEVER = /\b(valider|send)\b/;
  const nodeOf = (entry) => (entry?.options?.[0] ?? entry)?.node;
  const saveOf = (entries, block, next) => {
    const order = all(root, "*"); // as shown: document order does not compare two shadow roots
    const [after, before] = [entries[block.end - 1], entries[next.start]].map((entry) => order.indexOf(nodeOf(entry)));
    return after < 0 ? undefined : order.slice(after, Math.max(before, 0)).find((b) => b.matches('button, input[type="button"], [role="button"]') &&
      shown(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true" && !blocked(b) &&
      !(b.type === "submit" && (b.form || b.hasAttribute("type"))) &&
      labelsOf(b).some((label) => SAVE.test(label)) && !labelsOf(b).some((label) => NEVER.test(label)));
  };
  const attach = (el, payloads) => {
    const made = payloads.map(({ name, type, base64 }) =>
      new (win.File ?? File)([Uint8Array.from(atob(base64 ?? ""), (c) => c.charCodeAt(0))], name, { type: type || "application/pdf" }));
    const DT = win.DataTransfer ?? globalThis.DataTransfer;
    if (typeof DT !== "function") Object.defineProperty(el, "files", { value: made, configurable: true }); // jsdom has none
    else el.files = made.reduce((transfer, file) => (transfer.items.add(file), transfer), new DT()).files;
    for (const type of ["input", "change"]) el.dispatchEvent(new Ev(type, { bubbles: true, composed: type === "input" }));
  };
  // The action carried out: null, else why it is not (option_missing, not_held).
  const act = async (entry, action, wanted) => {
    const { node, widget, options, type, multi } = entry;
    if (multi) {
      let missing = null; // each row searched, then its alternatives till one is found; a row not found does not stop the next
      for (const tried of triedOf(action).filter((labels) => !labels.some((l) => shownOf(entry).includes(l)))) {
        let why = null;
        for (const label of tried) if (!(why = await search(widget, label))) break;
        missing ??= why;
      }
      // Some row found: the field is part held, not absent from the site.
      return missing && triedOf(action).some((labels) => labels.some((l) => shownOf(entry).includes(l))) ? "not_held" : missing;
    }
    if (widget) return pick(widget, wanted);
    if (action.kind === "attach") attach(node, attached(action.field));
    else if (type === "month") {
      const [, month, year] = /^(\d{2})\/(\d{4})$/.exec(wanted) ?? [];
      if (!month) return "not_held"; // the plan gives MM/YYYY: anything else is typed nowhere
      const icon = node.closest('[data-automation-id^="formField-"]')?.querySelector('[data-automation-id="dateIcon"]');
      if (!icon) { typeIn(node, month); typeIn(yearOf(node), year); return null; }
      return pickMonth(icon, Number(month), Number(year));
    } else if (action.kind === "fill") typeIn(node, wanted);
    else if (type === "select") {
      const option = [...node.options].find((o) => o.value && words(o) === wanted);
      if (!option) return "option_missing";
      typeIn(node, option.value);
    } else if (!options) click(node); // a lone checkbox: it shows the other state
    else if (wanted.some((label) => !options.some((o) => o.label === label))) return "option_missing";
    // A checkbox clicked to its wanted state; a radio only to check it (a click unchecks none).
    else options.filter((o) => o.node.checked !== wanted.includes(o.label) && !(type === "radio" && o.node.checked))
      .forEach((o) => click(o.node));
    return null;
  };
  const KINDS = { fill: ["text", "email", "phone", "textarea", "month"], choose: ["select", "radio", "checkbox"], attach: ["file"] };
  const carry = async (entry, action) => { // a search-select (an input in its widget) is code's on Workday only
    if (!entry || entry.label !== action.label || !KINDS[action.kind]?.includes(entry.type) ||
      (entry.widget?.input && !entry.multi)) return "not_held";
    const wanted = wantOf(entry, action);
    if (wanted === undefined) return "not_held";
    if (action.kind !== "attach" && holds(entry, action, wanted)) return "held"; // a file of the same name may be an older one
    // A node the page re-rendered is detached: what it shows is not what the page shows.
    return (await act(entry, action, wanted)) ?? ((entry.options?.[0] ?? entry).node.isConnected && holds(entry, action, wanted) ? "held" : "not_held");
  };

  // While it runs, every submit and any click on a send or next control is cancelled, before the
  // page's own handlers (ADR 0003): a page's script reacting to a fill clicks none.
  const cancel = (event) => {
    if (event.type === "click") event.composedPath().filter((n) => n.nodeType === 11).forEach(guardTree); // before it submits
    const control = event.type === "submit" ? null : event.composedPath().find((el) => el.matches?.(CONTROL)); // as lock.js's
    if (win.applaiSendLock?.passed !== event && (event.type === "submit" || (control && blocked(control)))) { event.preventDefault(); event.stopImmediatePropagation(); }
  };
  // A submit in a shadow root is heard there only: each is guarded, one drawn meanwhile once the page changes.
  const guarded = new Set(), watch = new win.MutationObserver(() => guardRoots());
  const guardTree = (tree) => {
    guarded.add(tree);
    watch.observe(tree, { childList: true, subtree: true });
    tree.addEventListener("submit", cancel, true); // the same listener again is none
  };
  const guardRoots = () => [root, ...all(root, "*").map((el) => el.shadowRoot).filter(Boolean)].forEach(guardTree);
  const FormProto = (win.HTMLFormElement ?? HTMLFormElement).prototype;
  // Fills may overlap: the real submit is kept once, and put back when the last fill ends. Each
  // fill waits for the one before, so a section's blocks are counted once they are added.
  const guard = (win.__applaiFill ??= { running: 0, submit: FormProto.submit, last: Promise.resolve() });
  guard.running += 1;
  const before = guard.last;
  let done;
  guard.last = new Promise((resolve) => { done = resolve; });
  for (const type of ["submit", "click"]) win.addEventListener(type, cancel, true);
  FormProto.submit = () => {};
  const page = win.applaiSendLock?.left, gone = () => win.applaiSendLock?.left !== page; // the candidate clicked next or send
  try {
    guardRoots();
    await before;
    let entries = read(), runs = runsOf(entries);
    const planned = plannedOf(entries, runs);
    for (const run of runs) if (planned.get(run.holder) > run.length) await addBlocks(run, planned.get(run.holder));
    entries = read();
    runs = runsOf(entries);
    // A phone with a dial (the index of its country-code select) comes after its select: the select
    // not held, the phone is typed with the select's code.
    const results = actions.map(({ field }) => ({ field, result: null }));
    // Workday draws a section again once a field changes (a box may also hide a field): a field
    // drawn again keeps its id, and is found by it in a new read: with its hosts' ids, as each shadow
    // root may name its own field alike, and only when no other field has the same.
    const path = (node) => (node ? [node.id, ...path(node.getRootNode().host)] : []), idOf = (entry) => path(nodeOf(entry)).join("/");
    const lone = (list, id, same = list.filter((entry) => idOf(entry) === id)) => (/[^/]/.test(id) && same.length === 1 ? same[0] : undefined);
    const ids = actions.map(({ field }) => idOf(lone(entries, idOf(entries[locate(field, runs, planned)]))));
    const fresh = (now, i) => lone(now, ids[i]);
    const drawn = (entry) => nodeOf(entry)?.isConnected !== false, blocks = flatOf(entries), saved = new Set(); // flat blocks, those saved
    for (const action of [...actions].sort((a, b) => (a.dial != null) - (b.dial != null))) {
      if (gone()) return null;
      const select = action.dial == null ? null : actions.findIndex((a) => a.field === action.dial);
      const code = select !== null && results[select]?.result !== "held" ? actions[select]?.value?.[0] : null;
      const typed = code ? { ...action, value: `${code} ${action.value}` } : action;
      const at = locate(action.field, runs, planned);
      const entry = drawn(entries[at]) ? entries[at] : fresh(read(), actions.indexOf(action)) ?? entries[at];
      guardRoots(); // a root attached to a host already there changes no tree
      let result = await carry(entry, typed).catch(() => "not_held");
      // A flat block refusing its values: the block before it saved, once a fill, then the value
      // tried again every 100 ms, the page read again, until it holds or 5 s have passed.
      const next = blocks.findIndex((b) => at >= b.start && at < b.end);
      if (next > 0 && result === "not_held" && !saved.has(next)) {
        saved.add(next);
        const save = saveOf(entries, blocks[next - 1], blocks[next]);
        if (save && click(save)) {
          for (const until = Date.now() + LOADED_WITHIN_MS; result === "not_held" && Date.now() < until;) {
            await wait();
            entries = read();
            runs = runsOf(entries);
            result = await carry(entries[locate(action.field, runs, planned)], typed).catch(() => "not_held");
          }
        }
      }
      results[actions.indexOf(action)].result = result;
    }
    // Workday draws a field again once it changes: one read on its old node is read on the page.
    const now = read();
    for (const [i, action] of actions.entries()) {
      const entry = fresh(now, i);
      if (results[i].result !== "not_held" || !entry || action.kind === "attach") continue;
      if (holds(entry, action, wantOf(entry, action))) results[i].result = "held";
    }
    return gone() ? null : results; // null: what is left of the page they left is not reported
  } finally {
    done();
    watch.disconnect();
    for (const type of ["submit", "click"]) win.removeEventListener(type, cancel, true);
    for (const tree of guarded) tree.removeEventListener("submit", cancel, true);
    if (--guard.running === 0) { FormProto.submit = guard.submit; delete win.__applaiFill; }
  }
}
