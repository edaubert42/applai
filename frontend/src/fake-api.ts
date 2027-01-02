import { vi } from "vitest";
import type {
  Answer, Applications, Attempt, BenchResults, BrowserStatus, Card, Control, Costs, CvChange, Draft, FormReview, PrepSheet, Reply as CompanyReply, ReviewedField, Round, Row, ScanStatus, Service, Services, TrainingQuestion, WritingRule,
} from "./api";

export interface Call {
  method: string;
  path: string;
  body: unknown;
}

type Reply = unknown;

/**
 * Fakes the network, and only it: fetch answers by "METHOD /path?query", as the API would.
 * A route that is not listed answers 404. Returns every call made, in order.
 */
export function fakeApi(routes: Record<string, Reply | ((call: Call) => Reply)>): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const call: Call = {
      method: init?.method ?? "GET",
      path: url.pathname,
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
    };
    calls.push(call);
    const route = routes[`${call.method} ${url.pathname}${url.search}`];
    if (route === undefined) return new Response("not found", { status: 404 });
    const answer = await (typeof route === "function" ? route(call) : route);
    return answer instanceof Response ? answer : Response.json(answer);
  });
  return calls;
}

export const REVIEW = (view: string) => `GET /api/review?view=${view}`;
export const REVIEW_COUNTS = "GET /api/review/counts";
export const DECISION = (id: number) => `POST /api/offers/${id}/decision`;

/** A fictional offer's card, a Triage result included. */
export function aCard(overrides: Partial<Card> = {}): Card {
  return {
    id: 1,
    url: "https://jobs.example.org/acme/ingenieur-logiciel",
    title: "Ingénieur logiciel",
    company: "Acme Robotics",
    logo: "acme-robotics.png",
    source: "alert_wttj",
    state: "triaged",
    score: 87,
    tags: {
      location: { text: "Paris 11e", verdict: "+" },
      work_mode: { text: "Hybride", verdict: "+" },
      contract: { text: "CDI", verdict: "+" },
      experience: { text: "3 ans et plus", verdict: "?" },
      salary: { text: "Non indiqué", verdict: "−" },
    },
    about: "Acme Robotics fabrique des robots de cuisine.",
    mission: ["Écrire le service de commandes", "Relire le code de l’équipe"],
    pros: [
      { text: "Le poste est en Python", topic: "job" },
      { text: "Revue de code en binôme", topic: "job" },
    ],
    cons: [
      { text: "Le salaire n’est pas indiqué", verdict: "−" },
      { text: "L’équipe compte trois personnes", verdict: "?" },
    ],
    rule: null,
    rule_error: null,
    full_text_read: true,
    can_reread: false,
    rereading: false,
    reread_error: null,
    contract_type: "permanent",
    seen_at: "2026-11-22T09:00:00Z",
    earlier_application: null,
    quota: null,
    glassdoor: null,
    ...overrides,
  };
}

/** A fictional application's row of the Applications dashboard. */
export function aRow(overrides: Partial<Row> = {}): Row {
  return {
    id: 1,
    offer_id: 1,
    url: "https://jobs.example.org/brindille-logistique/chef-de-quai",
    title: "Chef de quai",
    company: "Brindille Logistique",
    state: "drafted",
    origin: "applai",
    changed_at: "2026-11-20T09:30:00Z",
    form_url: null,
    form_url_error: null,
    form_agent_error: null,
    form_agent_reason: null,
    lists_without_choices: 0,
    fill_error: null,
    draft_error: null,
    review_error: null,
    send_error: null,
    offer_closed: false,
    running: null,
    agent_state: null,
    waiting_on: null,
    cause: null,
    reasons: [],
    note: null,
    duplicate_of: null,
    tab_open: null,
    contract_type: null,
    logo: null,
    glassdoor: null,
    fast_apply_at: null,
    fast_apply_stopped: null,
    copilot_at: null,
    by_hand_at: null,
    language: null,
    cv_title: null,
    sent_outside: false,
    send_authorized: false,
    refusal_quote: null,
    refusal_received_at: null,
    acknowledged_at: null,
    interview_at: null,
    exchange_at: null,
    process: null,
    round_position: null,
    round_count: 0,
    rounds: [],
    answer_late: null,
    archived_at: null,
    sent_at: null,
    sent_on: null,
    ...overrides,
  };
}

/** A fictional interview round, planned with no date yet. */
export function aRound(overrides: Partial<Round> = {}): Round {
  return {
    id: 1, position: 1, kind: "first_call", starts_at: null, ends_at: null, person: null, link: null, status: "planned",
    prep_sheet: null, prep_error: null, preparing: false, debrief: null, ...overrides,
  };
}

/** A fictional prep sheet: one requirement matched, one gap, one a fact to confirm would cover. */
export function aPrepSheet(overrides: Partial<PrepSheet> = {}): PrepSheet {
  return {
    kind: "technical",
    checks: "Votre façon d’organiser un quai.",
    requirements: [
      { requirement: "Gestion d’un quai", sentences: [{ text: "J’ai réduit les retards de 20 %.", facts: ["F2"] }] },
      { requirement: "Permis cariste", to_confirm: [] },
      { requirement: "Encadrement", to_confirm: ["F4"] },
    ],
    questions: [{ question: "Racontez un retard évité.", facts: ["F2"] }, { question: "Conduisez-vous un chariot ?", facts: [] }],
    to_ask: ["Combien de camions par jour ?"],
    facts: { F2: "Retards de livraison réduits de 20 % en 2024.", F4: "Encadre trois caristes." },
    ...overrides,
  };
}

/** A fictional question of a training, from the prep sheet, not tried yet. */
export function aTrainingQuestion(overrides: Partial<TrainingQuestion> = {}): TrainingQuestion {
  return {
    id: 11, origin: "sheet", text: "Racontez un retard évité.", language: "fr", translation: null, translation_error: null,
    translating: false, mark: null, done: false, attempts: [], suggested: null, ...overrides,
  };
}

/** A fictional attempt with its feedback: one passage no fact covers, one advice. */
export function anAttempt(overrides: Partial<Attempt> = {}): Attempt {
  return {
    id: 21, here: true, answer: "J’ai évité un retard dans tous les entrepôts d’Europe.", error: null, running: false,
    created_at: "2026-12-29T09:00:00Z",
    feedback: {
      works: "Vous partez d’un exemple.",
      to_correct: [{ quotes: ["tous les entrepôts d’Europe"], facts: ["F2"] }, { advice: "Donnez le point de départ", why: "On mesure mieux le progrès." }],
      stronger: [{ text: "J’ai réduit les retards de 20 %.", facts: ["F2"] }],
      facts: { F2: "Retards de livraison réduits de 20 % en 2024." },
    },
    ...overrides,
  };
}

/** The routes of the Applications dashboard with these rows in each group. */
export function applicationsRoutes(groups: Partial<Applications> = {}) {
  const board: Applications = { in_progress: [], waiting: [], interviews: [], exchanges: [], sent: [], refused: [], dropped: [], archived: [], ...groups };
  const status: BrowserStatus = { connected: true, last_asked_at: "2026-11-22T07:02:00Z" };
  return {
    "GET /api/applications": board,
    "GET /api/browser/status": status,
  };
}

/** The scan status after a clean scan that ended long ago. */
export function aScan(overrides: Partial<ScanStatus> = {}): ScanStatus {
  return {
    running: false,
    stopping: false,
    active_service: null,
    services_used: [],
    last_scan: {
      started_at: "2026-11-22T07:00:00+01:00",
      finished_at: "2026-11-22T07:02:00+01:00",
      by_hand: false,
      new_offers: 4,
      errors: [],
    },
    next_slot: "2026-11-22T18:00:00+01:00",
    manual_scan_in_s: null,
    linkedin_reads_today: 3,
    linkedin_reads_per_day: 20,
    linkedin_progress: null,
    last_24h: {},
    ...overrides,
  };
}

/** The routes of a screen with these cards in each view and this scan status. */
export function reviewRoutes(
  views: { to_review?: Card[]; later?: Card[]; screened_out?: Card[] } = {},
  scan: ScanStatus = aScan(),
) {
  return {
    [REVIEW("to_review")]: views.to_review ?? [],
    [REVIEW("later")]: views.later ?? [],
    [REVIEW("screened_out")]: views.screened_out ?? [],
    [REVIEW_COUNTS]: {
      to_review: views.to_review?.length ?? 0,
      later: views.later?.length ?? 0,
      screened_out: views.screened_out?.length ?? 0,
    },
    "GET /api/scan": scan,
    "GET /api/replies": [], // the header's bell asks on every page
  };
}

/** A fictional company's reply read in a mail, not seen yet: an exchange unless overridden. */
export function aReply(overrides: Partial<CompanyReply> = {}): CompanyReply {
  return {
    id: 1, application_id: 4, company: "Brindille Logistique", title: "Agent de transit", logo: null, kind: "exchange",
    quote: "Quelles sont vos disponibilités ?", received_at: "2026-12-02T10:30:00Z", starts_at: null, seen: false, ...overrides,
  };
}

/** A fictional service of the Settings page: green unless overridden. */
export function aService(overrides: Partial<Service> = {}): Service {
  return {
    id: "alert_wttj",
    state: "green",
    last_at: "2026-11-22T07:02:00Z",
    last_error: null,
    last_error_at: null,
    hint: null,
    ...overrides,
  };
}

/** A fictional writing rule kept from a candidate's remark on a drafted answer. */
export function aWritingRule(overrides: Partial<WritingRule> = {}): WritingRule {
  return {
    id: 1, passage: "passionné par", text: "jamais ce genre de formule", application_id: 1,
    title: "Chef de quai", company: "Brindille Logistique", created_at: "2026-11-22T09:00:00Z", ...overrides,
  };
}

/** The routes of the Settings page with these services in each category and these writing rules. */
export function servicesRoutes(services: Partial<Services> = {}, rules: WritingRule[] = []) {
  const status: Services = { sites: [], agents: [], mailbox: [], applai: [], ...services };
  return { "GET /api/services": status, "GET /api/writing-rules": rules };
}

/** A fictional drafted answer, still pending. */
export function anAnswer(overrides: Partial<Answer> = {}): Answer {
  return {
    id: 1,
    kind: "question",
    field_index: 0,
    label: "Pourquoi ce poste ?",
    sentences: [
      {
        text: "J’ai organisé les quais d’un entrepôt de 40 personnes.",
        facts: [{ id: "#F1", text: "Responsable de quai chez Silo Nord, équipe de 40 personnes." }],
      },
      {
        text: "J’ai réduit les retards de 20 %.",
        facts: [{ id: "#F2", text: "Retards de livraison réduits de 20 % en 2024." }],
      },
    ],
    text: "J’ai organisé les quais d’un entrepôt de 40 personnes. J’ai réduit les retards de 20 %.",
    edited_text: null,
    status: "pending",
    missing: null,
    optional: false,
    warnings: [],
    base_answer: null,
    formal: false,
    ...overrides,
  };
}

/** A fictional application's draft. */
export function aDraft(answers: Answer[] = [anAnswer()], overrides: Partial<Draft> = {}): Draft {
  return {
    application_id: 1,
    offer_id: 1,
    title: "Chef de quai",
    company: "Brindille Logistique",
    state: "drafted",
    draft_error: null,
    answers,
    cv_headline: null,
    cv_photo: null,
    cv_photo_reason: null,
    cv_warning: null,
    cv_changes: [],
    resolved: answers.every((a) => a.status === "accepted" || a.status === "edited"),
    ...overrides,
  };
}

/** A fictional CV change: a reword of one bullet, still pending. */
export function aCvChange(overrides: Partial<CvChange> = {}): CvChange {
  return {
    id: 10,
    op: "reword",
    path: "experience[0].bullets[1]",
    old_text: "Suivi des retards de livraison.",
    new_text: "Réduit les retards de livraison de 20 %.",
    edited_text: null,
    old_items: null,
    new_items: null,
    facts: [{ id: "F2", text: "Retards de livraison réduits de 20 % en 2024." }],
    status: "pending",
    ...overrides,
  };
}

/** The default thresholds, and one level in each status; the full application has no label yet. */
export function aControl(overrides: Partial<Control> = {}): Control {
  return {
    window: 20, min_labels: 20, max_rate: 10,
    levels: [
      { level: "offer", labels: 20, corrections: 1, rate: 5, status: "autonomy" },
      { level: "answers", labels: 20, corrections: 3, rate: 15, status: "you_check" },
      { level: "form", labels: 1, corrections: 0, rate: 0, status: "not_enough" },
      { level: "application", labels: 0, corrections: 0, rate: null, status: "not_enough" },
    ],
    decline_reasons: [],
    answer_changes: [],
    ...overrides,
  };
}

/** Ten offers read and 5 applications prepared, one of them sent; Drafting costs the most. */
export function aCosts(overrides: Partial<Costs> = {}): Costs {
  return {
    offers_read: 10, applications_prepared: 5, applications_sent: 1,
    total_cost_usd: 1.8, cost_per_application_prepared: 0.36, triage_cost_per_offer_read: 0.002,
    rewrites: 7, rewrites_per_application_prepared: 1.4, rewrite_cost_usd: 0.45,
    rewrite_cost_per_application_prepared: 0.09,
    agents: [
      { agent: "drafting", model: "claude-opus-5-5", runs: 12, cost_usd: 1.5 },
      { agent: "review", model: "claude-sonnet-5-5", runs: 5, cost_usd: 0.28 },
      { agent: "triage", model: "claude-haiku-5-5", runs: 10, cost_usd: 0.02 },
    ],
    ...overrides,
  };
}

/** Measured Triage bench results for Haiku and Sonnet. */
export function aBench(overrides: Partial<BenchResults> = {}): BenchResults {
  return {
    recall_threshold: 0.9,
    triage: [
      { model: "claude-haiku-5-5", cases: 34, runs: 102, recall: 0.91, precision: 0.85, cost_per_offer_usd: 0.002, date: "2026-11-30" },
      { model: "claude-sonnet-5-5", cases: 34, runs: 102, recall: 0.94, precision: 0.88, cost_per_offer_usd: 0.012, date: "2026-11-30" },
    ],
    ...overrides,
  };
}

/** A fictional filled field reported from Chrome. */
export function aReviewedField(overrides: Partial<ReviewedField> = {}): ReviewedField {
  return {
    field: 0, label: "E-mail", type: "email", required: true,
    value: "camille@example.org", file: [], unfilled: null, slots: [], drafted: null, asked: false, ...overrides,
  };
}

/** A fictional form review ready for final validation. */
export function aFormReview(overrides: Partial<FormReview> = {}): FormReview {
  return {
    application_id: 1, offer_id: 1, title: "Chef de quai", company: "Brindille Logistique",
    url: "https://jobs.example.org/brindille-logistique/chef-de-quai",
    form_url: "https://forms.example.org/brindille-logistique/apply",
    state: "reviewed",
    fields: [
      aReviewedField(),
      aReviewedField({ field: 1, label: "Téléphone", type: "tel", value: "06 00 00 00 00" }),
      aReviewedField({ field: 2, label: "CV", type: "file", value: null, file: ["cv-camille.pdf"], slots: ["cv"] }),
    ],
    choices: null, problems: [], review_error: null, has_screenshot: true,
    send_authorized: false, send_error: null, cv_warning: null, fill_error: null, fill_again: false, filled_in_chrome: false, copilot_tab_closed: false, offer_closed: false,
    send_corrections: [], send_read_error: null, sent_files: [], answers: null, fast_apply_at: null, fast_apply_stopped: null, ...overrides,
  };
}
