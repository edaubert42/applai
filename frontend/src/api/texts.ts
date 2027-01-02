/** The drafted texts, the CV and the writing rules, as src/applai/api/texts.py serves them. */

import { ApiError, detailOf, request, requestEmpty } from "./client";

export interface FormUrl {
  form_url: string;
  form_url_error: null;
}

export type AnswerStatus = "pending" | "accepted" | "edited" | "rejected" | "missing" | "cleared";

export interface CitedFact {
  id: string;
  text: string | null; // null: no longer in the profile, or a company fact (C1) no longer stored
  url?: string | null; // a company fact's page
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
  cv_warning: string | null; // a message code: of the CV's tailoring or its last render
  cv_changes: CvChange[];
  resolved: boolean;
  cv_tailoring?: boolean; // only GET .../draft says it, as src/applai/api/form.py serves it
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

/** GET /api/cv: the contract is the profile's word for it. */
export interface CvParams {
  title: string;
  contract: "permanent" | "internship" | "apprenticeship";
  lang: "fr" | "en";
  photo: boolean;
}

export const textsApi = {
  pasteFormUrl: (id: number, url: string) =>
    request<FormUrl>("PUT", `/api/applications/${id}/form-url`, { url }),
  draft: (id: number) => request<Draft>("GET", `/api/applications/${id}/draft`),
  decideAnswer: (id: number, answer: number, decision: AnswerDecision) =>
    request<Answer>("POST", `/api/applications/${id}/draft/${answer}`, decision),
  /** Say a letter's company is very formal or not: its closing changes, it is not drafted again. */
  setLetterFormal: (id: number, answer: number, formal: boolean) =>
    request<Answer>("POST", `/api/applications/${id}/draft/${answer}/formal`, { formal }),
  shortCoverLetter: (id: number, answer: number) =>
    request<Answer>("POST", `/api/applications/${id}/draft/${answer}/short`),
  rewriteAnswers: (id: number, body: RewriteRequest) =>
    request<Draft>("POST", `/api/applications/${id}/rewrite`, body),
  decideCvChange: (id: number, change: number, decision: AnswerDecision) =>
    request<CvChange>("POST", `/api/applications/${id}/cv/changes/${change}`, decision),
  editCvHeadline: (id: number, text: string) =>
    request<Draft>("POST", `/api/applications/${id}/cv/headline`, { text }),
  switchCvPhoto: (id: number, photo: "with" | "without") =>
    request<Draft>("POST", `/api/applications/${id}/cv/photo`, { photo }),
  answersChecked: (id: number) => requestEmpty("POST", `/api/applications/${id}/answers-checked`),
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
  writingRules: () => request<WritingRule[]>("GET", "/api/writing-rules"),
  addWritingRule: (text: string) => request<WritingRule>("POST", "/api/writing-rules", { text }),
  editWritingRule: (id: number, text: string) =>
    request<WritingRule>("PATCH", `/api/writing-rules/${id}`, { text }),
  deleteWritingRule: (id: number) => requestEmpty("DELETE", `/api/writing-rules/${id}`),
};
