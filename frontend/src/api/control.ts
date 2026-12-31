/** The health, the autonomy levels, the costs, the bench and the services, as src/applai/api/control.py serves them. */

import { request } from "./client";

/** GET /api/health: demo is true when applAI runs as the public demo (applai demo). */
export interface Health {
  status: string;
  database_revision: string | null;
  demo: boolean;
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
  /** The LinkedIn row's while applAI leaves the candidate's account alone, since last_error_at: what « Reprendre » ends. */
  stop_id?: number;
  /** A silent source's last alert: what `I stopped this alert` sends back. */
  last_alert_at?: string;
  /** The sign-in page of a site Chrome is signed out of, since last_error_at. */
  sign_in_url?: string;
}

export const CATEGORIES = ["sites", "agents", "mailbox", "applai"] as const;
export type Category = (typeof CATEGORIES)[number];
export type Services = Record<Category, Service[]>;

export const controlApi = {
  health: () => request<Health>("GET", "/api/health"),
  services: () => request<Services>("GET", "/api/services"),
  control: () => request<Control>("GET", "/api/control"),
  costs: () => request<Costs>("GET", "/api/costs"),
  bench: () => request<BenchResults>("GET", "/api/bench"),
};
