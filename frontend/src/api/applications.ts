/** The applications' board and their trace, as src/applai/api/applications.py serves them. */

import { requestEmpty, request } from "./client";
import type { Card, DropReason } from "./offers";

/** What blocks a row, as the server names it (applai.applications.Cause). */
export type Cause = "questions_missing" | "sentences_flagged" | "sign_in" | "captcha" | "closed" | "no_form" | "cap" | "tab_left" | "tab_unusable" | "step_failed";

export const GROUPS = ["in_progress", "waiting", "interviews", "exchanges", "sent", "refused", "dropped", "archived"] as const;
export type Group = (typeof GROUPS)[number];

/** Why the candidate may archive a sent application (applai.applications.ArchiveReason). */
export const ARCHIVE_REASONS = ["company", "mission", "salary", "location", "exchange", "no_news", "other"] as const;
export type ArchiveReason = (typeof ARCHIVE_REASONS)[number];

export const ROUND_KINDS = ["first_call", "team", "technical", "exercise", "final", "other"] as const;

/** What the candidate writes of an interview round (applai.rounds.Written), its dates in UTC. */
export interface RoundValues {
  kind: (typeof ROUND_KINDS)[number];
  starts_at: string | null;
  ends_at: string | null; // with no start, a deadline
  person: string | null;
  link: string | null;
  status: "planned" | "done" | "cancelled";
}

/** An interview round; position: its rank among those not cancelled, null for a cancelled one. */
export interface Round extends RoundValues {
  id: number;
  position: number | null;
  /** Kept until a newer one is ready; prep_error: a code, or why the last one asked for is not there. */
  prep_sheet: PrepSheet | null;
  prep_error: string | null;
  preparing: boolean;
  /** What the candidate noted after it, null until they save one. */
  debrief: Debrief | null;
}

/** A debrief as the candidate writes it (applai.training.debrief.Written). version: the one read, 0 for none. */
export interface DebriefValues {
  version: number;
  questions: { text: string; hard: boolean }[]; // hard: to work on
  went_well: string;
  was_hard: string;
  /** pick: the planned round it fills, "new" to add one, null when none is planned. A kind or date left out stays. */
  next:
    | { step: "round"; pick: number | "new" | null; kind?: RoundValues["kind"]; starts_at?: string | null }
    | { step: "waiting"; answer_on: string | null } // YYYY-MM-DD
    | null;
}

/** As stored; next_round: the round its next step added or filled. */
export interface Debrief extends DebriefValues {
  next_round: number | null;
}

/** What to read before a round, as applai.texts.prep_sheet stores it. */
export interface PrepSheet {
  kind: RoundValues["kind"]; // the round's when it was written
  checks: string;
  /** Each matched, by sentences citing their facts, or a gap, with the facts to confirm that would cover it. */
  requirements: ({ requirement: string } & ({ sentences: { text: string; facts: string[] }[] } | { to_confirm: string[] }))[];
  questions: { question: string; facts: string[] }[];
  to_ask: string[];
  facts: Record<string, string>; // the text of each fact named
}

/** One application of the dashboard, or an old-workflow offer, which has no application. */
export interface Row {
  id: number | null;
  offer_id: number;
  url: string;
  title: string;
  company: string;
  /** The application's state, or the Notion status as written for an old-workflow offer. */
  state: string | null;
  origin: "applai" | "manual" | "old_workflow";
  changed_at: string;
  /** Where the offer's form lives, or why it was not found: the candidate pastes it. */
  form_url: string | null;
  form_url_error: string | null;
  /** Why the agent reading the form in Chrome failed: a code the candidate can retry. */
  form_agent_error: string | null;
  /** What that agent saw on the page, in its own French sentence: shown instead of the error. */
  form_agent_reason: string | null;
  /** How many required lists were read without their choices, still empty on the page. */
  lists_without_choices: number;
  fill_error: string | null;
  draft_error: string | null;
  review_error: string | null;
  /** Why the last send failed, until the send is authorized again. */
  send_error: string | null;
  /** The site closed the offer after it was accepted. */
  offer_closed: boolean;
  /** The agent running on it now (its name), or null. */
  running: string | null;
  /** Where the agent filling its form in Chrome stands; null: not read in Chrome, or past it. */
  agent_state: "waiting" | "running" | "to_validate" | null;
  /** The cap its waiting fill stands behind, with how many hold its room; null: room, or not waiting. */
  waiting_on: { cap: "filling_agents_max" | "final_validation_max"; count: number; max: number } | null;
  /** The one thing that blocks it, in the table's order; count: the questions or sentences, else null. */
  cause: { code: Cause; count: number | null } | null;
  /** Why the candidate dropped or archived it, or duplicate when applAI dropped it; else empty. */
  reasons: (DropReason | ArchiveReason | "duplicate")[];
  /** What they added to why they archived it. */
  note: string | null;
  /** The application kept, whose form a duplicate applAI dropped has. */
  duplicate_of: { id: number; title: string; company: string } | null;
  /** Whether the filled form's tab is open; null: unknown, or no tab to wait for. */
  tab_open: boolean | null;
  /** The offer's contract type, as on its review card. */
  contract_type: Card["contract_type"];
  /** The company's logo file, as on its review card. */
  logo: string | null;
  /** The company's Glassdoor rating and page, none when none was read, as on its review card. */
  glassdoor: { rating: number; url: string } | null;
  /** When fast apply was turned on (ADR 0012), and the code of what stopped it. */
  fast_apply_at: string | null;
  fast_apply_stopped: string | null;
  /** When copilot started on the open tab in Chrome (ADR 0014). */
  copilot_at: string | null;
  /** When the candidate added it by hand: they apply themselves, no agent runs on it. */
  by_hand_at: string | null;
  /** Of a by-hand application only: the offer's language and the CV's title (null when it is no headline). */
  language: "fr" | "en" | null;
  cv_title: string | null;
  /** Sent outside applAI (« J’ai postulé » or « Déjà postulé »). */
  sent_outside: boolean;
  /** A send authorized: validated with it, the send is queued. */
  send_authorized: boolean;
  /** A refusal read in a mail: its sentence and when it came; on a sent row, a probable one to confirm. */
  refusal_quote: string | null;
  refusal_received_at: string | null;
  /** When the company acknowledged receipt, read in a mail: a fact, never a stage. */
  acknowledged_at: string | null;
  /** When the candidate recorded an interview, or a mail invited to one; a refusal keeps it. */
  interview_at: string | null;
  /** When the candidate recorded an exchange with the company, or its first mail came; a refusal keeps it. */
  exchange_at: string | null;
  /** Where its hiring process stands, null without a round and once refused; the current round's position. */
  process: "upcoming" | "to_schedule" | "to_record" | "waiting" | null;
  round_position: number | null;
  /** How many rounds are not cancelled, and every round, in order. */
  round_count: number;
  rounds: Round[];
  /** The day (YYYY-MM-DD) the company gave for its answer, once passed while the process waits for it. */
  answer_late: string | null;
  /** When the candidate archived it, still sent; a refusal keeps it. */
  archived_at: string | null;
  /** When it was sent, a refusal's undo aside; none when never sent, and for the old workflow's. */
  sent_at: string | null;
  /** The day Notion says an old workflow's row was sent: changed_at then holds that day, its time means nothing. */
  sent_on: string | null;
}

export type Applications = Record<Group, Row[]>;

/** GET /api/applications/{id}/trace, as src/applai/trace.py serves it. */
export interface RunStep {
  kind: "run";
  at: string;
  agent: string;
  model: string;
  effort: string | null;
  duration_ms: number;
  cost_usd: number | null; // a failed run has none
  outcome: string; // "ok", or the kind of the error
}

export interface GateStep {
  kind: "gate";
  at: string;
  to_state: string;
  decision: string | null;
  corrections: number;
  reasons: string[];
  rejections: Rejection[]; // the answers gate's
}

/** An answer the candidate rejected, or a letter asked shorter (reason "short"). */
export interface Rejection {
  answer_id: number | null; // none, as text, for a label older than this field
  reason: string | null;
  text: string | null; // the text turned down
}

export interface ApplicationTrace {
  steps: (RunStep | GateStep)[]; // in time order
  total_cost_usd: number;
  total_duration_ms: number; // the agents' time
}

export const applicationsApi = {
  applications: () => request<Applications>("GET", "/api/applications"),
  trace: (id: number) => request<ApplicationTrace>("GET", `/api/applications/${id}/trace`),
  /** The company said no to a sent application, or the candidate undoes it (409 from any other state). */
  refuse: (id: number) => requestEmpty("POST", `/api/applications/${id}/refusal`),
  undoRefusal: (id: number) => requestEmpty("DELETE", `/api/applications/${id}/refusal`),
  /** The company invited the candidate, or the candidate undoes it (409 outside sent, or twice). */
  recordInterview: (id: number) => requestEmpty("POST", `/api/applications/${id}/interview`),
  undoInterview: (id: number) => requestEmpty("DELETE", `/api/applications/${id}/interview`),
  /** The company is in touch with the candidate, or the candidate undoes it (409 as for an interview). */
  recordExchange: (id: number) => requestEmpty("POST", `/api/applications/${id}/exchange`),
  undoExchange: (id: number) => requestEmpty("DELETE", `/api/applications/${id}/exchange`),
  /** Archive a sent application, or undo it (409 outside sent, or twice). */
  archive: (id: number, reasons: ArchiveReason[], note?: string) =>
    requestEmpty("POST", `/api/applications/${id}/archive`, note ? { reasons, note } : { reasons }),
  undoArchive: (id: number) => requestEmpty("DELETE", `/api/applications/${id}/archive`),
  /** Add, change or delete an interview round (409 once the application is not sent, 404 once the round is gone). */
  addRound: (id: number, values: RoundValues) => requestEmpty("POST", `/api/applications/${id}/rounds`, values),
  /** Only these values: the server keeps the others, even changed elsewhere meanwhile. */
  changeRound: (id: number, roundId: number, changes: Partial<RoundValues>) =>
    requestEmpty("PATCH", `/api/applications/${id}/rounds/${roundId}`, changes),
  deleteRound: (id: number, roundId: number) => requestEmpty("DELETE", `/api/applications/${id}/rounds/${roundId}`),
  /** Save a round's debrief, refused application or not (409: nothing saved, its code as the detail). */
  saveDebrief: (id: number, roundId: number, values: DebriefValues) =>
    request<{ version: number }>("PUT", `/api/applications/${id}/rounds/${roundId}/debrief`, values),
  /** Prepare a planned round's sheet again in the background (202; 409 once not planned, or while one is prepared). */
  prepareAgain: (id: number, roundId: number) => requestEmpty("POST", `/api/applications/${id}/rounds/${roundId}/prep-sheet`),
  /** Read the form again in Chrome, in the background (202), of an application drafted to reviewed. */
  readAgain: (id: number) => requestEmpty("POST", `/api/applications/${id}/read-again`),
  /** Start a failed Review again, in the background (202). */
  retryReview: (id: number) => requestEmpty("POST", `/api/applications/${id}/review`),
  /** Ask the extension for the tab of an unfinished application, where copilot goes on (202; 403, 409, 503: a code). */
  askForTab: (id: number) => requestEmpty("POST", `/api/applications/${id}/resume`),
};
