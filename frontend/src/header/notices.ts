import { CATEGORIES, type Category, type Service, type Services } from "../api";

/** What applAI last answered to GET /api/services and GET /api/scan. */
export interface Told {
  services: Services;
  errors: string[];
  /** The last scan has not finished: it is running, or was cut off. */
  partial: boolean;
  scannedAt: string | null;
}

/** One error of a service. It is the same problem as any item holding one of its keys. */
export interface Item {
  id: string;
  keys: [string, ...string[]];
  /** Keys whose marks last while this item does, though they say nothing of it. */
  holds?: string[];
  /** The key of the page's error its card also says: seen or cleared with it. */
  tells?: string;
  error: string;
  at: string | null;
  /** The service's row, for an item no scan error gave. */
  row?: Service;
  /** The service whose row carries it. */
  from?: string;
}

/** What the browser keeps of each problem, by key; dates as ISO strings. */
export type Marks = Record<string, { since: string; met: string; row?: string; seen?: true; cleared?: true }>;

export interface Notice {
  id: string;
  category: Category;
  state: "red" | "orange";
  service?: Service;
  items: Item[];
  at: number;
}

const DAY_MS = 86_400_000;

// The service a scan error names; one that names none only names an offer, and is the offer search's.
const OWNERS: [RegExp, string][] = [
  [/^(Outlook|A job alert|A reply) /, "mailbox"],
  [/^linkedin_search_/, "search_linkedin"],
  [/^linkedin_/, "alert_linkedin"],
  [/^wttj_/, "alert_wttj"],
  [/^ats_search_/, "alert_google"],
  [/^efinancialcareers_/, "search_efinancialcareers"],
  [/^glassdoor_/, "glassdoor"],
  [/^notion_/, "notion"],
  [/^(Tri impossible |Offer \d+ was not triaged)/, "triage"],
  [/^No offer was screened/, "profile"],
];

// How Triage's summary words the code of its row (applai.pipeline.scan).
const TRIAGE_CAUSES: Record<string, string> = {
  rate_limit: "limite d'usage atteinte",
  overloaded: "API surchargée",
  api_error: "erreur de l'API",
  unknown: "cause inconnue",
  timeout: "délai dépassé",
  cli_missing: "commande claude introuvable",
  unreadable_output: "réponse illisible",
  schema_mismatch: "réponse non conforme",
  no_recording: "enregistrement absent",
};

/** The cause of a failed offer page, as the offer's site carries it. */
const pageCause = (error: string) => /^offer \d+: (?:its page was not read: )?(.*?)\.?$/i.exec(error)?.[1];

/** The extension's row asks for more than its pages' errors do (to reload it, to set it up): a problem of its own. */
const asksMore = ({ id, hint }: Service) => id === "extension" && !!hint && !["open_site", "ats_api_extension"].includes(hint);

/** The same problem met again: a LinkedIn refusal differs by its hour, Triage's summary by its count. */
const keyOf = (id: string, cause: string) =>
  `${id}|${cause.replace(/^(linkedin_search_.*):\d\d:\d\d$/, "$1").replace(/^(Tri impossible) pour \d+ offres?/, "$1")}`;

/** The last scan's errors and the services red or orange, an error both carry once. */
export function itemsOf({ services, errors, scannedAt }: Told): Item[] {
  const items = new Map<string, Item>();
  for (const error of errors) {
    const id = OWNERS.find(([start]) => start.test(error))?.[1] ?? "scan";
    const key = keyOf(id, error);
    items.set(key, { id, keys: [key], error, at: scannedAt });
  }
  // A failed page is its site's when one site alone carries its cause; the extension's row repeats a site's.
  for (const item of items.values()) {
    const cause = pageCause(item.error);
    if (item.id !== "scan" || !cause) continue;
    const carriers = services.sites.filter((row) => row.state !== "green" && row.last_error === cause);
    const sites = carriers.filter((row) => row.id !== "extension");
    const owners = sites.length ? sites : carriers;
    if (owners.length === 1) item.id = owners[0]!.id;
  }
  for (const row of CATEGORIES.flatMap((category) => services[category])) {
    // The scan's row repeats the last scan's errors, listed above: only a scan cut off is its own.
    if (row.state === "green" || (row.id === "scan" && row.last_error !== "Scan stopped early.")) continue;
    const cause = row.last_error ?? row.hint ?? "";
    for (const error of row.id === "mailbox" ? cause.split("; ") : [cause]) {
      const own = asksMore(row);
      const key = keyOf(row.id, own ? `${row.hint}: ${error}` : error);
      // The matches page says the sign-out the row tells: one problem, seen and cleared under both keys.
      const matches = keyOf(row.id, "wttj_signed_out");
      const same = row.hint === "sign_in" && items.delete(matches) ? [matches] : [];
      // Triage's row has only the code of the failure the scan words.
      const summary = row.id === "triage" ? `: ${TRIAGE_CAUSES[error]}.` : null;
      const carried = [...items.values()].filter((item) =>
        item.id === row.id
          ? item.error.includes(error) || (summary !== null && item.error.startsWith("Tri impossible ") && item.error.includes(summary))
          : row.id === "extension" && item.id !== "scan" && pageCause(item.error) === error,
      );
      for (const item of carried) {
        if (!own) item.keys.push(key);
        item.at = row.last_error_at ?? item.at;
        item.from = item.id;
      }
      // An error a page's item already tells is not said twice: the extension's own then says what to do.
      const told = carried.length > 0 ? { ...row, last_error: null } : row;
      if (!own && carried.length > 0) continue;
      const item: Item = { id: row.id, keys: [key, ...same], error, at: row.last_error_at, row: told, from: row.id };
      if (own) {
        const hint = keyOf(row.id, row.hint!);
        const page = keyOf(row.id, error);
        if (told.last_error) item.tells = page;
        else item.keys.push(hint); // the card says what to do alone, whatever the page's error
        item.holds = [page, hint];
      }
      items.set(key, item);
    }
  }
  return [...items.values()];
}

export const isMarked = (marks: Marks, item: Item, mark: "seen" | "cleared") => item.keys.some((key) => marks[key]?.[mark]);

/** One notice per service with an item not cleared, the newest first. */
export function noticesOf({ services }: Told, items: Item[], marks: Marks): Notice[] {
  const timeOf = (item: Item) => Date.parse(item.at ?? marks[item.keys[0]]?.since ?? "") || 0;
  const left = items.filter((item) => !isMarked(marks, item, "cleared")).sort((a, b) => timeOf(b) - timeOf(a));
  return [...new Set(left.map((item) => item.id))].map((id) => {
    const category = CATEGORIES.find((name) => services[name].some((row) => row.id === id));
    const service = category && services[category].find((row) => row.id === id);
    const mine = left.filter((item) => item.id === id);
    return {
      id,
      category: category ?? (id === "triage" ? "agents" : "sites"),
      state: service && service.state !== "green" ? service.state : "orange",
      service,
      items: mine,
      at: timeOf(mine[0]!),
    };
  });
}

/**
 * The marks after a new answer of applAI: a problem that is gone is forgotten, so that it is new if it
 * comes back. A scan not finished has not met all its problems, save those of a service green again; the
 * LinkedIn search is no part of a scan: its problem is over after a day without it. Nor is a sign-out, which each
 * answer tells.
 */
export function synced(marks: Marks, items: Item[], { services, partial }: Told): Marks {
  const rows = CATEGORIES.flatMap((category) => services[category]);
  const green = new Set(rows.filter((row) => row.state === "green").map((row) => row.id));
  const now = new Date().toISOString();
  const kept = Object.entries(marks).filter(
    ([key, mark]) => (partial && !green.has(mark.row ?? "") && !key.endsWith("|sign_in")) || (key.includes("|linkedin_search_") && Date.parse(now) - Date.parse(mark.met) < DAY_MS),
  );
  const next: Marks = Object.fromEntries(kept);
  for (const { holds = [], from } of items) for (const key of holds) if (marks[key]) next[key] = { ...marks[key], met: now, row: from };
  for (const { keys, from } of items) {
    const mark = Object.assign({ since: now }, ...keys.map((key) => marks[key]), { met: now }) as Marks[string];
    if (from) mark.row = from;
    for (const key of keys) next[key] = mark;
  }
  return next;
}

export function marked(marks: Marks, items: Item[], mark: "seen" | "cleared"): Marks {
  const now = new Date().toISOString();
  const next = { ...marks };
  for (const { keys, tells, from } of items) {
    for (const key of keys) next[key] = { since: now, met: now, ...next[key], [mark]: true };
    // No answer met this key yet: without its row, it would outlast its service green again during a scan.
    if (tells) next[tells] = { since: now, met: now, ...next[tells], row: from, [mark]: true };
  }
  return next;
}
