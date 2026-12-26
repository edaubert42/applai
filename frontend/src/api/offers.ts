/** The offers and their review, as src/applai/api/offers.py serves them. */

import { ApiError, request } from "./client";

/** Where one offer stands: in a view where it waits for a decision, or why it does not. */
export type Place = "to_review" | "later" | "accepted" | "declined" | "set_aside" | "closed" | "not_triaged";

export type View = "to_review" | "later" | "screened_out";
export const VIEWS: readonly View[] = ["to_review", "later", "screened_out"];

export type Reason =
  | "company"
  | "mission"
  | "experience"
  | "skills"
  | "salary"
  | "location"
  | "expired"
  | "other"
  | "already_applied";
export const REASONS: readonly Reason[] = [
  "company",
  "mission",
  "experience",
  "skills",
  "salary",
  "location",
  "expired",
  "other",
  "already_applied", // alone: the offer goes to the sent applications
];

/** Why the candidate drops an application: an offer's decline reasons, or the offer closed. */
export type DropReason = Exclude<Reason, "already_applied"> | "offer_closed";
// An application's offer is already accepted: its closed offer is offer_closed, not expired.
// An application sent outside applAI is recorded by « J'ai postulé », not dropped.
export const DROP_REASONS: readonly DropReason[] = [
  ...REASONS.filter(
    (reason): reason is Exclude<Reason, "already_applied"> => reason !== "expired" && reason !== "already_applied",
  ),
  "offer_closed",
];

export type Decision =
  | { decision: "interested" | "later" }
  /** Accepts the offer and authorizes its send in advance, while the application stays clean (ADR 0012). */
  | { decision: "fast_apply" }
  | { decision: "not_interested"; reasons: Reason[]; note?: string };

export interface Point {
  text: string;
  verdict: "+" | "−" | "?";
}

/** What a pro or a con is about; a card triaged before topics has none. */
export type Topic = "job" | "place" | "terms" | "profile" | "start";

export interface Pro {
  text: string;
  topic?: Topic;
}

export interface Con extends Point {
  topic?: Topic;
}

export interface Card {
  id: number;
  url: string;
  title: string;
  company: string;
  logo: string | null;
  source: string | null;
  state: string;
  score: number | null;
  tags: Record<string, Point | null> | null; // null: the offer does not give it
  about: string | null;
  mission: string[] | null;
  pros: Pro[] | null;
  cons: Con[] | null;
  rule: string | null;
  rule_error: string | null; // the last error of an offer set aside as unreadable
  full_text_read: boolean; // false: described from its job alert only
  can_reread: boolean; // the button "Relire l'offre" shows
  rereading: boolean; // the extension was asked and has not answered
  reread_error: string | null; // one line: why the last read again failed
  contract_type: "permanent" | "fixed_term" | "internship" | "apprenticeship" | null;
  seen_at: string;
  /** The latest application at the offer's company: "sent" for applAI's, else the Notion status as written. */
  earlier_application: { company: string; title: string; status: string; count: number } | null;
  /** The company's application quota (company_limits.yaml), none when it has no limit. */
  quota: Quota | null;
  /** The company's Glassdoor rating and page, none when none was read. */
  glassdoor: { rating: number; url: string } | null;
}

/** The places a limited company has left; next_free (a date, YYYY-MM-DD) is set when none is. */
export interface Quota {
  company: string;
  used: number;
  max: number;
  days: number;
  next_free: string | null;
}

/** The answer to adding an offer by its URL: added is false when the URL was already known. */
export interface OfferAdded {
  id: number;
  url: string;
  state: string;
  added: boolean;
}

export const offersApi = {
  cards: (view: View) => request<Card[]>("GET", `/api/review?view=${view}`),
  reviewCounts: () => request<Record<View, number>>("GET", "/api/review/counts"),
  /** id is what a link's address gives, so anything: unknown when it names no offer. */
  offerPlace: async (id: string): Promise<Place | "unknown"> => {
    if (!/^\d+$/.test(id) || !Number.isSafeInteger(Number(id))) return "unknown";
    try {
      return (await request<{ place: Place }>("GET", `/api/offers/${id}/place`)).place;
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return "unknown";
      throw error;
    }
  },
  decide: (id: number, decision: Decision) =>
    request<unknown>("POST", `/api/offers/${id}/decision`, decision),
  addOffer: (url: string) => request<OfferAdded>("POST", "/api/offers", { url }),
  reread: (id: number) => request<unknown>("POST", `/api/offers/${id}/reread`),
};
