// The extension's texts (#1462): both dictionaries hold the same keys, and its code holds no text.
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";
import en from "../../extension/locales/en.json";
import fr from "../../extension/locales/fr.json";

const ROOT = resolve(__dirname, "../../extension");
// Not converted yet: each slice of #1462 removes its own.
const NOT_CONVERTED = [
  "background/notifications.js", "background/fronts.js", "popup.js", "popup.html", "panel.js", "panel.html",
  "panel/overview.js", "panel/lock.js", "panel/files.js", "panel/preview.js", "panel/cv.js",
  "panel/answers.js", "panel/question.js", "panel/infos.js",
];
// Their French words are those sites write on their pages, matched there: data, not applAI's texts.
const SITES_WORDS = ["send.js", "lock.js", "forms.js", "fill.js", "code_fill.js"];
// A French letter, a guillemet, or a capitalised word (not a part of a name like ApplAI or Content-Type).
const FRENCH = /[àâæçéèêëîïôœùûüÿ«»]|(?<![\p{L}\p{N}_./-])\p{Lu}\p{Ll}+(?![\p{L}\p{N}_/-])/u;

type Dictionary = Record<string, string>;
type Found = { line: number; text: string };

const placeholders = (text: string) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort().join();

/** The string literals of a script, and the keys its t() and lookup() name (null: t() given one built at run time). */
function read(source: string) {
  const file = ts.createSourceFile("source.js", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
  const literals: Found[] = [];
  const keys: { line: number; key: string | null }[] = [];
  const lineOf = (node: ts.Node) => file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1;
  const keysOf = (node: ts.Expression | undefined): (string | null)[] => {
    if (node && ts.isStringLiteralLike(node)) return [node.text];
    if (node && ts.isConditionalExpression(node)) return [...keysOf(node.whenTrue), ...keysOf(node.whenFalse)];
    return [null];
  };
  const visit = (node: ts.Node) => {
    if (ts.isStringLiteralLike(node) || ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) {
      literals.push({ line: lineOf(node), text: node.text });
    }
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && ["t", "lookup"].includes(node.expression.text)) {
      // lookup is how a key built at run time is read: only its literal keys can be checked.
      const named = keysOf(node.arguments[0]).filter((key) => key !== null || node.expression.getText(file) === "t");
      for (const key of named) keys.push({ line: lineOf(node), key });
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  return { literals, keys };
}

/** The texts a page shows or says: its text nodes and the attributes read aloud or shown. */
function pageTexts(source: string): string[] {
  const page = new DOMParser().parseFromString(source, "text/html");
  return [...page.querySelectorAll("*:not(script, style)")].flatMap((element) => [
    ...[...element.childNodes].filter((node) => node.nodeType === 3).map((node) => node.textContent ?? ""),
    ...["title", "alt", "placeholder", "aria-label"].map((name) => element.getAttribute(name) ?? ""),
  ]);
}

function problems(french: Dictionary, english: Dictionary, sources: Record<string, string>): string[] {
  const found: string[] = [];
  const dictionaries = [["fr.json", french, english], ["en.json", english, french]] as const;
  for (const [name, mine, other] of dictionaries) {
    for (const key of Object.keys(other)) if (!Object.hasOwn(mine, key)) found.push(`${name}: missing key ${key}`);
  }
  for (const [key, text] of Object.entries(french)) {
    if (Object.hasOwn(english, key) && placeholders(text) !== placeholders(english[key] ?? "")) {
      found.push(`${key}: its placeholders differ between fr.json and en.json`);
    }
  }
  for (const [name, source] of Object.entries(sources)) {
    if (SITES_WORDS.includes(name)) continue;
    const converted = !NOT_CONVERTED.includes(name);
    if (name.endsWith(".html")) {
      if (converted) found.push(...pageTexts(source).filter((text) => FRENCH.test(text)).map((text) => `${name}: text "${text.trim()}"`));
      continue;
    }
    const { literals, keys } = read(source);
    for (const { line, key } of keys) {
      if (key === null) found.push(`${name}:${line}: a key built at run time goes through lookup`);
      else if (!Object.hasOwn(french, key) && !Object.hasOwn(english, key)) found.push(`${name}:${line}: unknown key ${key}`);
    }
    if (converted) {
      found.push(...literals.filter(({ text }) => FRENCH.test(text)).map(({ line, text }) => `${name}:${line}: text "${text}"`));
    }
  }
  return found;
}

const sources = Object.fromEntries(
  (readdirSync(ROOT, { recursive: true }) as string[])
    .filter((name) => /\.(js|html)$/.test(name) && !name.endsWith(".test.js"))
    .map((name) => [name, readFileSync(resolve(ROOT, name), "utf8")]),
);

describe("the extension's texts", () => {
  it("come from two dictionaries with the same keys and placeholders, none left in the converted files", () => {
    expect(problems(fr, en, sources)).toEqual([]);
    expect([...NOT_CONVERTED, ...SITES_WORDS].filter((name) => !existsSync(resolve(ROOT, name)))).toEqual([]);
    expect(Object.keys(sources)).toEqual(expect.arrayContaining(["background/overlay.js", "background/menu.js", "background/send_lock.js"]));
  });

  it("fail on a key missing from one file, and name it", () => {
    expect(problems({ "a.one": "Un", "a.two": "Deux" }, { "a.one": "One" }, {})).toEqual(["en.json: missing key a.two"]);
    expect(problems({}, { "a.one": "One" }, {})).toEqual(["fr.json: missing key a.one"]);
  });

  it("fail on a placeholder missing from one file, and name its key", () => {
    expect(problems({ "a.count": "{n} champs" }, { "a.count": "fields" }, {})).toEqual([
      "a.count: its placeholders differ between fr.json and en.json",
    ]);
  });

  it("fail on a key the code names and neither file holds, or builds at run time, and name the line", () => {
    const code = 't("a.one");\nt(n === 1 ? "a.one" : "a.gone", { n });\nt(`a.${kind}`);\nlookup(`a.${kind}`);\nlookup("a.lost");';
    expect(problems({ "a.one": "Un" }, { "a.one": "One" }, { "new.js": code, "popup.js": 't("b.gone")' })).toEqual([
      "new.js:2: unknown key a.gone",
      "new.js:3: a key built at run time goes through lookup",
      "new.js:5: unknown key a.lost",
      "popup.js:1: unknown key b.gone",
    ]);
  });

  it("fail on French text in a converted file and name the line, comments and sites' words apart", () => {
    const code = [
      "// Écris « ici »", 'const a = "Envoyer";', "const b = `réglages ${a}`;", 'const c = "« x »";',
      'const d = ["ApplAI", "Content-Type", "lock.js", "applAI is using this tab"];',
    ].join("\n");
    expect(problems({}, {}, { "new.js": code, "popup.js": code, "send.js": code })).toEqual([
      'new.js:2: text "Envoyer"', 'new.js:3: text "réglages "', 'new.js:4: text "« x »"',
    ]);
    const page = '<style>.a::after { content: "é"; }</style><!-- Écris --><p title="Fermer">ok</p><button>Envoyer</button>';
    expect(problems({}, {}, { "new.html": page, "panel.html": page })).toEqual([
      'new.html: text "Fermer"', 'new.html: text "Envoyer"',
    ]);
  });
});
