/** The form's filling, review, validation and send, as src/applai/api/form.py serves them. */

import { ApiError, request, requestEmpty } from "./client";
import type { DropReason } from "./offers";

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
  /** The candidate's own tab closed: applAI cannot open it again, « fill again » is refused (ADR 0014). */
  copilot_tab_closed: boolean;
  /** What was kept of an application sent outside applAI (applai.sent). */
  sent_files: ("cv" | "cover_letter")[]; answers: SentAnswers | null;
  /** When fast apply was turned on (ADR 0012), and the code of what stopped it. */
  fast_apply_at: string | null; fast_apply_stopped: string | null;
}

export const formApi = {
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
  dropApplication: (id: number, reasons: DropReason[], note?: string) =>
    requestEmpty("POST", `/api/applications/${id}/drop`, note ? { reasons, note } : { reasons }),
  /** « Repêcher »: a dropped application goes back to its stage before the drop (409 from any other state). */
  rescueApplication: (id: number) => requestEmpty("POST", `/api/applications/${id}/rescue`),
};
