/** The by-hand applications and the browser, as src/applai/api/apply.py serves them. */

import { request, requestEmpty } from "./client";
import type { ReviewProblem } from "./form";
import type { CvParams, Draft } from "./texts";

export interface BrowserStatus {
  connected: boolean;
  last_asked_at: string | null;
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

export const applyApi = {
  /** Add a by-hand application; title, company and text only after a 422 (the page cannot be read). */
  addByHand: (body: { url: string; title?: string; company?: string; text?: string }) =>
    request<unknown>("POST", "/api/by-hand", body),
  browserStatus: () => request<BrowserStatus>("GET", "/api/browser/status"),
  /** Generate (again) the item of a by-hand application: the whole draft, with its new text. */
  generateText: (id: number, item: GenerateItem) =>
    request<Draft>("POST", `/api/applications/${id}/generate`, item),
  /** « Vérifier » a by-hand application's CV, for this choice, and its letter (409 while a check runs). */
  checkByHand: (id: number, params: CvParams) => request<Checked>("POST", `/api/applications/${id}/check`, params),
  /** Turn fast apply off, while no send is queued (409 once it is). */
  cancelFastApply: (id: number) => requestEmpty("DELETE", `/api/applications/${id}/fast-apply`),
};
