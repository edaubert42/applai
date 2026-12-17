/** The API's JSON, as src/applai/review.py and scan.py serve it. */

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

/** The stages whose failure the board retries: the end of their endpoint's path, but for "capture",
 * the form read in Chrome, whose path is retry-capture, and "resume", the same read after a stop at a
 * sign-in page or a captcha, whose path is resume-capture. */
export type RetryStage = "draft" | "fill" | "review" | "capture" | "resume";

/** What blocks a row, as the server names it (applai.applications.Cause). */
export type Cause = "questions_missing" | "sentences_flagged" | "sign_in" | "captcha" | "closed" | "no_form" | "cap" | "tab_left" | "step_failed";

export const GROUPS = ["in_progress", "waiting", "sent", "refused", "dropped", "archived"] as const;
export type Group = (typeof GROUPS)[number];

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
  /** Why the candidate dropped it; empty for any other application. */
  reasons: DropReason[];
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
}

/** A refusal read in a mail that the candidate has not marked seen; on a sent application, a probable one. */
export interface UnseenRefusal {
  id: number;
  company: string;
  title: string;
  state: "sent" | "refused";
  refusal_received_at: string | null;
  quote: string;
}

export interface BrowserStatus {
  connected: boolean;
  last_asked_at: string | null;
}

export interface FormUrl {
  form_url: string;
  form_url_error: null;
}

/** The answer to adding an offer by its URL: added is false when the URL was already known. */
export interface OfferAdded {
  id: number;
  url: string;
  state: string;
  added: boolean;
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

export type AnswerStatus = "pending" | "accepted" | "edited" | "rejected" | "missing" | "cleared";

export interface CitedFact {
  id: string;
  text: string | null; // null: no longer in the profile
}

export interface Answer {
  id: number;
  kind: "question" | "cover_letter";
  field_index: number;
  label: string;
  sentences: { text: string; facts: CitedFact[] }[];
  text: string; // as drafted
  edited_text: string | null;
  status: AnswerStatus;
  missing: string | null; // what the facts do not say: the candidate writes the text
  optional: boolean; // its field is not required: a missing answer can stay blank
  warnings: string[]; // the judge's, shown without blocking
  base_answer: string | null; // the profile's base answer code copied it from, citing no fact
  formal: boolean; // a letter's: its company is very formal, so it closes formally
}

/** One change CV tailoring kept on the CV: a reorder, a reword, a drop or the intro (old_text: the contract's). */
export interface CvChange {
  id: number;
  op: "reorder" | "reword" | "drop" | "intro";
  path: string;
  old_text: string;
  new_text: string | null; // as drafted; null for a drop
  edited_text: string | null;
  old_items: string[] | null; // a reorder's list, before and after
  new_items: string[] | null;
  facts: CitedFact[];
  status: AnswerStatus;
}

/** GET /api/applications/{id}/draft, as src/applai/correct.py serves it. */
export interface Draft {
  application_id: number;
  offer_id: number;
  title: string;
  company: string;
  state: string;
  draft_error: string | null;
  answers: Answer[];
  cv_headline: string | null; // null: the CV source's
  cv_photo: "with" | "without" | "unknown" | null; // null: no CV tailoring
  cv_photo_reason: string | null;
  cv_changes: CvChange[];
  resolved: boolean;
}

export type AnswerDecision =
  | { decision: "accept" }
  | { decision: "edit"; text: string; reason?: string }
  | { decision: "reject"; reason: string }
  | { decision: "clear" };

export interface Remark {
  answer_id: number;
  passage: string;
  text: string;
  keep: boolean;
}

export interface RewriteRequest {
  remarks?: Remark[];
  instruction?: string;
}

export type FileSlot = "cv" | "cover_letter";

export interface ReviewedField {
  field: number; label: string; type: string; required: boolean;
  /** file: the names of the files it holds; slots: those Filling attaches there, the CV first. */
  value: string | string[] | null; file: string[]; unfilled: string | null; slots: FileSlot[];
  /** What Drafting answered in this field: an open question, or the cover letter. */
  drafted: "question" | "letter" | null;
  /** A required street no source fills: the candidate answers it (POST /street). */
  asked: boolean;
}

/** The form_filler's pick on a choice field, what it rests on (a fact's id, offer.contract_type,
 * offer.source, city, targets or base_answers; candidate for an answer in Review) and its text as
 * sent; blank: all null. asked: the field's own options, when the candidate answers it. */
export interface FillChoice {
  field: number; label: string; options: string[] | null; rests_on: string | null; text: string | null;
  asked: string[] | null;
}

export interface ReviewProblem {
  severity: "blocking" | "warning"; field: string; message: string;
}

/** GET /api/applications/{id}/review, as src/applai/review_form.py serves it. */
/** What was sent outside applAI, as apply-jobs keeps it (applai.sent). */
export interface SentAnswers {
  letter: string | null; // pasted in a field of the form, not attached
  questions: { label: string; answer: string }[];
  fields: {
    group: "identity" | "situation" | "links" | "short" | "consent";
    label: string; value: string; checked: boolean | null; required: boolean;
  }[];
  notes: string[]; // the candidate's own, not sent
}

export interface FormReview {
  application_id: number; offer_id: number; title: string; company: string;
  url: string; form_url: string | null; state: string; fields: ReviewedField[];
  /** None kept by a fill before the form_filler picked the choice fields. */
  choices: FillChoice[] | null;
  problems: ReviewProblem[] | null; review_error: string | null; has_screenshot: boolean;
  send_authorized: boolean; send_error: string | null; cv_warning: string | null;
  /** The fields changed in Chrome before applAI sent the form (sent null: not read), or why
   * the tab was not read. */
  send_corrections: { label: string; filled: string; sent: string | null }[]; send_read_error: string | null;
  fill_error: string | null; fill_again: boolean; filled_in_chrome: boolean; offer_closed: boolean;
  /** What was kept of an application sent outside applAI (applai.sent). */
  sent_files: ("cv" | "cover_letter")[]; answers: SentAnswers | null;
  /** When fast apply was turned on (ADR 0012), and the code of what stopped it. */
  fast_apply_at: string | null; fast_apply_stopped: string | null;
}

export interface ScanStatus {
  running: boolean;
  stopping: boolean;
  active_service: string | null;
  services_used: string[];
  last_scan: {
    started_at: string;
    finished_at: string | null;
    by_hand: boolean;
    new_offers: number;
    errors: string[];
  } | null;
  next_slot: string | null;
  manual_scan_in_s: number | null;
  linkedin_reads_today: number;
  linkedin_reads_per_day: number;
  /** The LinkedIn offers the running scan went through, out of the new ones; null when no scan reads LinkedIn. */
  linkedin_progress: { read: number; total: number } | null;
  /** The offers created in the last 24 hours, by source; the ones added by hand under "manual". */
  last_24h: Record<string, number>;
}

/** One level of GET /api/control (src/applai/control.py): its latest labels, at most the window. */
export interface LevelRate {
  level: "offer" | "answers" | "form" | "application";
  labels: number;
  corrections: number;
  rate: number | null; // percent; null with no label
  status: "autonomy" | "you_check" | "not_enough";
}

/** One decline reason of GET /api/control (src/applai/control.py): most frequent first, at most 3. */
export interface DeclineReason {
  reason: string;
  count: number;
}

/** One edited-answer word diff of GET /api/control: replacement, or deletion when after is null. */
export interface AnswerChange {
  before: string;
  after: string | null;
  count: number;
}

/** GET /api/control: the thresholds of settings.yaml, each level's rate, and why the candidate corrects. */
export interface Control {
  window: number;
  min_labels: number;
  max_rate: number; // percent
  levels: LevelRate[];
  decline_reasons: DeclineReason[];
  answer_changes: AnswerChange[];
}

/** One agent and model of GET /api/costs. */
export interface AgentCost {
  agent: string;
  model: string;
  runs: number;
  cost_usd: number;
}

/** GET /api/costs (src/applai/costs.py): volumes and estimated costs at API list price, since the start. */
export interface Costs {
  offers_read: number;
  applications_prepared: number;
  applications_sent: number;
  total_cost_usd: number;
  cost_per_application_prepared: number;
  triage_cost_per_offer_read: number;
  rewrites: number;
  rewrites_per_application_prepared: number;
  rewrite_cost_usd: number;
  rewrite_cost_per_application_prepared: number;
  agents: AgentCost[]; // most expensive first
}

/** One model's entry in GET /api/bench (bench/results/triage.json). */
export interface TriageBenchEntry {
  model: string;
  cases: number;
  runs: number;
  recall: number;
  precision: number | null;
  cost_per_offer_usd: number;
  date: string;
}

/** GET /api/bench (src/applai/bench/triage.py): measured public bench results. */
export interface BenchResults {
  recall_threshold: number;
  triage: TriageBenchEntry[];
}

export type ServiceState ="green" | "orange" | "red";

/** One row of /api/services; the state and the hint are computed by the API (src/applai/services.py). */
export interface Service {
  id: string;
  state: ServiceState;
  last_at: string | null;
  last_error: string | null;
  last_error_at: string | null;
  /** The code of what to do (a settings file error comes as its own sentence); null when the state is green. */
  hint: string | null;
  /** The model of an agent row. */
  model?: string;
  /** Whether the service is reachable now (the extension: it asked applAI within 5 minutes); null when it cannot tell. */
  connected?: boolean | null;
}

export const CATEGORIES = ["sites", "agents", "mailbox", "applai"] as const;
export type Category = (typeof CATEGORIES)[number];
export type Services = Record<Category, Service[]>;

/**
 * One writing rule kept from a remark on a drafted text, or a general rule the candidate added,
 * with no application, title or company and an empty passage (src/applai/correct.py).
 */
export interface WritingRule {
  id: number;
  passage: string;
  text: string;
  application_id: number | null;
  title: string | null;
  company: string | null;
  created_at: string;
}

/** A request the API answered with an error status; a request that never got an answer throws what fetch throws. */
export class ApiError extends Error {
  constructor(
    method: string,
    path: string,
    readonly status: number,
    /** The error's `detail`, when the API sent one as JSON. */
    readonly detail?: unknown,
  ) {
    super(`${method} ${path}: ${status}`);
  }
}

async function detailOf(response: Response): Promise<unknown> {
  try {
    return ((await response.json()) as { detail?: unknown }).detail;
  } catch {
    return undefined;
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(method, path, response.status, await detailOf(response));
  return (await response.json()) as T;
}

/** A request whose answer has no body (204). */
async function requestEmpty(method: string, path: string, body?: unknown): Promise<void> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(method, path, response.status, await detailOf(response));
}

/** GET /api/health: demo is true when applAI runs as the public demo (applai demo). */
export interface Health {
  status: string;
  database_revision: string | null;
  demo: boolean;
}

/** GET /api/cv: the contract is the profile's word for it. */
export interface CvParams {
  title: string;
  contract: "permanent" | "internship" | "apprenticeship";
  lang: "fr" | "en";
  photo: boolean;
}

/** POST /api/applications/{id}/check: the problems found in the CV and letter rendered, and what was
 * checked: the CV's choice and the letter's text (null before a letter). */
export interface Checked {
  problems: ReviewProblem[];
  cv: CvParams;
  letter: string | null;
}

/** POST /api/applications/{id}/generate: a by-hand application's letter, or one question's answer. */
export type GenerateItem =
  | { kind: "cover_letter"; language: "fr" | "en" }
  | { kind: "question"; language: "fr" | "en"; label: string; max_chars?: number };

export const api = {
  health: () => request<Health>("GET", "/api/health"),
  cards: (view: View) => request<Card[]>("GET", `/api/review?view=${view}`),
  decide: (id: number, decision: Decision) =>
    request<unknown>("POST", `/api/offers/${id}/decision`, decision),
  /** Add a by-hand application; title, company and text only after a 422 (the page cannot be read). */
  addByHand: (body: { url: string; title?: string; company?: string; text?: string }) =>
    request<unknown>("POST", "/api/by-hand", body),
  addOffer: (url: string) => request<OfferAdded>("POST", "/api/offers", { url }),
  reread: (id: number) => request<unknown>("POST", `/api/offers/${id}/reread`),
  applications: () => request<Applications>("GET", "/api/applications"),
  browserStatus: () => request<BrowserStatus>("GET", "/api/browser/status"),
  pasteFormUrl: (id: number, url: string) =>
    request<FormUrl>("PUT", `/api/applications/${id}/form-url`, { url }),
  trace: (id: number) => request<ApplicationTrace>("GET", `/api/applications/${id}/trace`),
  draft: (id: number) => request<Draft>("GET", `/api/applications/${id}/draft`),
  decideAnswer: (id: number, answer: number, decision: AnswerDecision) =>
    request<Answer>("POST", `/api/applications/${id}/draft/${answer}`, decision),
  /** Say a letter's company is very formal or not: its closing changes, it is not drafted again. */
  setLetterFormal: (id: number, answer: number, formal: boolean) =>
    request<Answer>("POST", `/api/applications/${id}/draft/${answer}/formal`, { formal }),
  shortCoverLetter: (id: number, answer: number) =>
    request<Answer>("POST", `/api/applications/${id}/draft/${answer}/short`),
  /** Generate (again) the item of a by-hand application: the whole draft, with its new text. */
  generateText: (id: number, item: GenerateItem) =>
    request<Draft>("POST", `/api/applications/${id}/generate`, item),
  rewriteAnswers: (id: number, body: RewriteRequest) =>
    request<Draft>("POST", `/api/applications/${id}/rewrite`, body),
  decideCvChange: (id: number, change: number, decision: AnswerDecision) =>
    request<CvChange>("POST", `/api/applications/${id}/cv/changes/${change}`, decision),
  editCvHeadline: (id: number, text: string) =>
    request<Draft>("POST", `/api/applications/${id}/cv/headline`, { text }),
  switchCvPhoto: (id: number, photo: "with" | "without") =>
    request<Draft>("POST", `/api/applications/${id}/cv/photo`, { photo }),
  answersChecked: (id: number) => requestEmpty("POST", `/api/applications/${id}/answers-checked`),
  formReview: (id: number) => request<FormReview>("GET", `/api/applications/${id}/review`),
  /** The CV or cover letter PDF an application attaches. */
  file: async (id: number, slot: string): Promise<Blob> => {
    const path = `/api/applications/${id}/files/${slot}`;
    const response = await fetch(path);
    if (!response.ok) throw new ApiError("GET", path, response.status);
    return response.blob();
  },
  /** « Tout est bon, envoyer »: the form check (reviewed only), final validation and send
   * authorization still missing from the state the screen shows; a refusal's detail is a message code. */
  validateAndAuthorize: (id: number, state: string, corrected_fields: string[]) =>
    requestEmpty("POST", `/api/applications/${id}/validate-and-authorize`, state === "reviewed" ? { state, corrected_fields } : { state }),
  /** « Vérifier » a by-hand application's CV, for this choice, and its letter (409 while a check runs). */
  checkByHand: (id: number, params: CvParams) => request<Checked>("POST", `/api/applications/${id}/check`, params),
  /** A CV made for this title, contract, language and photo choice: the PDF and its file name. A by-hand
   * application's is the one its check kept while the choice is the one checked. */
  generateCv: async (params: CvParams, applicationId?: number): Promise<{ blob: Blob; name: string }> => {
    const base = applicationId === undefined ? "/api/cv" : `/api/applications/${applicationId}/cv`;
    const path = `${base}?${new URLSearchParams({ ...params, photo: String(params.photo) })}`;
    const response = await fetch(path);
    if (!response.ok) throw new ApiError("GET", path, response.status, await detailOf(response));
    const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1] ?? "CV.pdf";
    return { blob: await response.blob(), name };
  },
  fillAgain: (id: number) => requestEmpty("POST", `/api/applications/${id}/fill-again`),
  /** The candidate's answer to a required choice left blank: kept as a base answer (422 off its options). */
  answerChoice: (id: number, field: number, options: string[]) =>
    requestEmpty("POST", `/api/applications/${id}/choices/${field}`, { options }),
  /** The candidate's answer to a required street field no source fills: kept as a base answer (422 blank or too long, 409 none asked). */
  answerStreet: (id: number, value: string) => requestEmpty("POST", `/api/applications/${id}/street`, { value }),
  /** Back to drafted from reviewed or form_checked: the answers are corrected again (409 from any other state). */
  reopenAnswers: (id: number) => requestEmpty("POST", `/api/applications/${id}/reopen-answers`),
  markSent: (id: number) => requestEmpty("POST", `/api/applications/${id}/sent`),
  /** Record a send the candidate already made outside applAI: applAI sends nothing. */
  markSentOutside: (id: number) => requestEmpty("POST", `/api/applications/${id}/sent-outside`),
  /** The company said no to a sent application, or the candidate undoes it (409 from any other state). */
  refuse: (id: number) => requestEmpty("POST", `/api/applications/${id}/refusal`),
  /** « Vu »: the refusal read in the mail received at that date (409 if it is no longer the stored one). */
  refusalSeen: (id: number, received_at: string) => requestEmpty("POST", `/api/applications/${id}/refusal/seen`, { received_at }),
  unseenRefusals: () => request<UnseenRefusal[]>("GET", "/api/refusals/unseen"),
  undoRefusal: (id: number) => requestEmpty("DELETE", `/api/applications/${id}/refusal`),
  /** Turn fast apply off, while no send is queued (409 once it is). */
  cancelFastApply: (id: number) => requestEmpty("DELETE", `/api/applications/${id}/fast-apply`),
  dropApplication: (id: number, reasons: DropReason[], note?: string) =>
    requestEmpty("POST", `/api/applications/${id}/drop`, note ? { reasons, note } : { reasons }),
  /** « Repêcher »: a dropped application goes back to its stage before the drop (409 from any other state). */
  rescueApplication: (id: number) => requestEmpty("POST", `/api/applications/${id}/rescue`),
  /** Start a failed stage again: Drafting, Filling, Review or the form read in Chrome runs in the background (202). */
  retryStage: (id: number, stage: RetryStage) =>
    stage === "capture"
      ? requestEmpty("POST", `/api/applications/${id}/retry-capture`)
      : stage === "resume"
        ? requestEmpty("POST", `/api/applications/${id}/resume-capture`)
        : stage === "draft"
          ? requestEmpty("POST", `/api/applications/${id}/draft`)
          : stage === "fill"
            ? requestEmpty("POST", `/api/applications/${id}/fill`)
            : requestEmpty("POST", `/api/applications/${id}/review`),
  scanStatus: () => request<ScanStatus>("GET", "/api/scan"),
  services: () => request<Services>("GET", "/api/services"),
  writingRules: () => request<WritingRule[]>("GET", "/api/writing-rules"),
  addWritingRule: (text: string) => request<WritingRule>("POST", "/api/writing-rules", { text }),
  editWritingRule: (id: number, text: string) =>
    request<WritingRule>("PATCH", `/api/writing-rules/${id}`, { text }),
  deleteWritingRule: (id: number) => requestEmpty("DELETE", `/api/writing-rules/${id}`),
  control: () => request<Control>("GET", "/api/control"),
  costs: () => request<Costs>("GET", "/api/costs"),
  bench: () => request<BenchResults>("GET", "/api/bench"),
  startScan: () => request<unknown>("POST", "/api/scan"),
  stopScan: () => requestEmpty("POST", "/api/scan/stop"),
};
