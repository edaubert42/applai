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
  error: string;
  at: string | null;
  /** The service's row, for an item no scan error gave. */
  row?: Service;
}

/** What the browser keeps of each problem, by key; dates as ISO strings. */
export type Marks = Record<string, { since: string; met: string; seen?: true; cleared?: true }>;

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
  for (const row of CATEGORIES.flatMap((category) => services[category])) {
    // The scan's row repeats the last scan's errors, listed above: only a scan cut off is its own.
    if (row.state === "green" || (row.id === "scan" && row.last_error !== "Scan stopped early.")) continue;
    const cause = row.last_error ?? row.hint ?? "";
    for (const error of row.id === "mailbox" ? cause.split("; ") : [cause]) {
      const key = keyOf(row.id, error);
      // Triage's row has only the code of the failure the scan words.
      const carried = [...items.values()].find(
        (item) => item.id === row.id && (item.error.includes(error) || item.error.startsWith("Tri impossible ")),
      );
      if (carried) {
        carried.keys.push(key);
        carried.at = row.last_error_at ?? carried.at;
      } else items.set(key, { id: row.id, keys: [key], error, at: row.last_error_at, row });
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
 * comes back. A scan not finished has not met all its problems, and the LinkedIn search is no part of a
 * scan: its problem is over after a day without it.
 */
export function synced(marks: Marks, items: Item[], partial: boolean): Marks {
  const now = new Date().toISOString();
  const kept = Object.entries(marks).filter(
    ([key, mark]) => partial || (key.includes("|linkedin_search_") && Date.parse(now) - Date.parse(mark.met) < DAY_MS),
  );
  const next: Marks = Object.fromEntries(kept);
  for (const { keys } of items) {
    const mark = Object.assign({ since: now }, ...keys.map((key) => marks[key]), { met: now }) as Marks[string];
    for (const key of keys) next[key] = mark;
  }
  return next;
}

export function marked(marks: Marks, items: Item[], mark: "seen" | "cleared"): Marks {
  const now = new Date().toISOString();
  const next = { ...marks };
  for (const key of items.flatMap((item) => item.keys)) next[key] = { since: now, met: now, ...next[key], [mark]: true };
  return next;
}
