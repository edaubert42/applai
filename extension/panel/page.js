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

// Run in the page, alone: which of names the page shows, as text the candidate sees, in the block of a
// control to choose a file (its input, shown or not, or a button named for it): the largest one around
// it holding no other field or such control. A link, a line with other words than an upload's and a
// block telling of a refusal do not count. chooser: whether a shown button chooses a file.
export function seenFiles(root, names) {
  root ??= document;
  const win = root.defaultView ?? globalThis;
  const CHOOSE = /^(parcourir|browse|joindre|attach|upload|importer|televerser)$|\b(parcourir|browse|choisir|choisissez|selectionner|selectionnez|ajouter|ajoutez|joindre|joignez|importer|importez|telecharger|telechargez|televerser|televersez|deposer|deposez|remplacer|attach|upload|choose|select|add|replace)\b.{0,30}\b(fichiers?|files?|cv|resume|documents?|lettre|cover letter|piece jointe)\b/;
  const FIELD = 'input:not([type="hidden"], [type="submit"], [type="button"], [type="reset"], [type="image"], [type="file"]), select, textarea, [type="submit"]';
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
  const gone = (el) => el.hidden || win.getComputedStyle(el).display === "none";
  const displayed = (el) => !el || (!gone(el) && displayed(up(el)));
  const flat = (text) => text.normalize("NFC").replace(/\s+/g, " ");
  const fold = (text) => (text ?? "").normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().replace(/[^a-z]+/g, " ").trim();
  // The name whole: « Mon_CV.pdf » and « CV.pdf.bak » are other files.
  const whole = (name) => new RegExp(`(?<![\\p{L}\\p{N}_.-])${flat(name).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![\\p{L}\\p{N}_-]|\\.[\\p{L}\\p{N}])`, "u");
  // One line a block or a button; any other element, and a button showing a name, is part of its sentence.
  const BUTTON = 'button, [role="button"]';
  const LINE = `${BUTTON}, address, article, aside, blockquote, br, dd, details, div, dl, dt, fieldset, figcaption, figure, footer, form, h1, h2, h3, h4, h5, h6, header, hr, input, label, legend, li, main, nav, ol, p, pre, section, summary, svg, table, tbody, td, th, tr, ul`;
  const textOf = (node, links = false, visible = true) => {
    if (node.nodeType === 3) return visible ? node.data.replace(/\s+/g, " ") : "";
    if (node.nodeType !== 1 || node.matches("style, script, noscript, template, select, textarea") || (!links && node.matches("a[href]")) || gone(node)) return "";
    const seen = win.getComputedStyle(node).visibility !== "hidden";
    const text = inside(node).map((child) => textOf(child, links, seen)).join(" ");
    return node.matches(LINE) && !(node.matches(BUTTON) && names.some((name) => whole(name).test(flat(text)))) ? `\n${text}\n` : text;
  };
  const inputs = all(root, 'input[type="file"]');
  const buttons = all(root, `${BUTTON}, input[type="button"], label`).filter((el) => !el.control && displayed(el) &&
    [el.tagName === "INPUT" ? el.value : textOf(el, true), el.getAttribute("aria-label"), el.getAttribute("title")].some((label) => CHOOSE.test(fold(label))));
  const alone = (node) => !all(node, `${FIELD}, main, form, nav, header, footer`).length &&
    all(node, 'input[type="file"]').length <= 1 && all(node, "*").filter((el) => buttons.includes(el)).length <= 1;
  const blockOf = (control) => {
    let at = control;
    for (let next = up(at); next && !next.matches("form, main, body, html") && !at.matches('fieldset, [role="group"]') && alone(next); next = up(at)) at = next;
    return at;
  };
  const rest = (text) => fold(names.reduce((left, name) => left.split(whole(name)).join(" "), flat(text)));
  // A refusal: a negation counts, « n'a pu être envoyé » too, but not a hint's (« ne doit pas dépasser 5 Mo », « Pas plus
  // de 5 Mo », « N'oubliez pas », “Don't forget”), nor a question's (« Vous n'avez pas de CV à jour ? »).
  const ASKS = /(?:pas (?:encore )?de|(?:don['’]?t|do not) have an?) (?:cv|r[ée]sum[ée]|lettre|cover letter)(?![\p{L}\p{N}])[^.,;:!?\n]*\?/giu;
  const REFUSED = /\b(err(eu|o)rs?|echec|echou\w*|fail\w*|refus\w*|reje(t|ct)\w*|invalid\w*|incorrect\w*|incompatible\w*|corromp\w*|corrupt\w*|illisible\w*|interdit\w*|impossible|unable|cannot(?! (?:exceed|be (?:larger|bigger|more|over)\b))|could not|not(?! (?:exceed|be (?:larger|bigger|more|over)\b|forget|required|mandatory))|wrong|bad|virus|retry|try again|reessa\w*|(?<!(?:ne|doit|doivent|oublie|oubliez|oublier|hesite|hesitez) )pas(?! (?:depasser|exceder|obligatoire|requis|necessaire|(?:(?:etre|faire|peser|contenir|comporter|avoir) )?plus (?:d|de|grand|gros|lourd|long|volumineux)\w*|etre superieur))|n (?:a|as|ont|avons|avez) pu|ne (?:peut|peuvent|pouvons) (?!pas |plus |depasser|exceder|(?:(?:etre|faire|peser|contenir|comporter|avoir) )?plus (?:d|de|grand|gros|lourd|long|volumineux)\w*|etre superieur)|(?:n est|ne sont|ne peut|ne peuvent) plus|(?:is|are|was|were|does|did|do|could|would|has|have)n t(?! (?:exceed|forget))|(?:can|won) t|non (ete|pu|valide|autorise|accepte|pris|support|reconnu|compatible|conforme|lisible|envoye|charge|telecharge|televerse|transmis|enregistre|joint)\w*|trop|too|depass(e|ent|ee|es|ees)|exced(e|ent|ee|es|ees)|(?<!(?:don t|doesn t|not|cannot) )exceed\w*|unsupported)\b/;
  // What a site writes on the line of a file it took.
  const ENTRY = new Set("fichier file cv resume lettre votre your a bien ete has been correctement avec succes successfully charge chargee telecharge televerse ajoute joint importe envoye depose selectionne uploaded loaded attached added selected supprimer retirer remplacer modifier voir telecharger remove delete replace view download ko mo go kb mb gb octets bytes ok".split(" "));
  const taken = (text) => rest(text).split(" ").every((word) => !word || ENTRY.has(word));
  // Or an alert or an error the site shows there, whatever its words, unless they say it took the file.
  const refused = (block) => REFUSED.test(rest(textOf(block).replace(ASKS, " "))) ||
    all(block, '[role="alert"], [class*="error" i], [class*="erreur" i]').some((el) => displayed(el) && !taken(textOf(el)));
  const lines = [...new Set([...inputs, ...buttons].map(blockOf))].filter((block) => displayed(block) && !refused(block))
    .flatMap((block) => textOf(block).split("\n").map(flat));
  const holds = (name) => lines.some((line) => whole(name).test(line) && taken(line));
  // Or what is around a file input says so: a <span> drawn as a button.
  const chooser = buttons.length > 0 || inputs.map(up).some((box) => displayed(box) && CHOOSE.test(fold(textOf(box, true))));
  return { seen: names.filter(holds), chooser };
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
