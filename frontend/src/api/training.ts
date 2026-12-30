/** The training on an interview round, as src/applai/api/training.py serves it. */

import { requestEmpty, request } from "./client";

export type TrainingLanguage = "fr" | "en";
export type Mark = "ready" | "to_work_on";

/** What the agent says of an answer, as applai.training.agent stores it. */
export interface Feedback {
  works: string;
  /** Each says what the answer states that no fact covers, beside the facts that say what is true, or gives an advice. */
  to_correct: ({ quotes: string[]; facts: string[] } | { advice: string; why: string })[];
  stronger: { text: string; facts: string[] }[]; // empty when no fact answers the question
  facts: Record<string, string>; // the text of each fact named
}

export interface Attempt {
  id: number;
  here: boolean; // made for this round, not another one
  answer: string;
  feedback: Feedback | null;
  error: string | null; // a code, or why there is no feedback
  running: boolean;
  created_at: string;
}

export interface TrainingQuestion {
  id: number;
  origin: "sheet" | "added" | "other_round";
  text: string;
  language: TrainingLanguage; // the text's
  translation: string | null; // the text in the other language
  translation_error: string | null;
  translating: boolean;
  mark: Mark | null;
  done: boolean; // it has a feedback in this round, or is ready
  attempts: Attempt[]; // oldest first
  suggested: string | null; // in the demo: an answer whose feedback is recorded
}

export interface Training {
  questions: TrainingQuestion[];
  next: number | null; // the question to go on with, none once each is done
}

const path = (id: number, roundId: number, end = "") => `/api/applications/${id}/rounds/${roundId}/training${end}`;

/** Every write answers 409 once the application is no longer sent, 404 once the round is gone. */
export const trainingApi = {
  training: (id: number, roundId: number) => request<Training>("GET", path(id, roundId)),
  addQuestion: (id: number, roundId: number, text: string, language: TrainingLanguage) =>
    requestEmpty("POST", path(id, roundId, "/questions"), { text, language }),
  markQuestion: (id: number, roundId: number, questionId: number, mark: Mark | null) =>
    requestEmpty("PUT", path(id, roundId, `/questions/${questionId}/mark`), { mark }),
  /** Write the question in the other language, in the background (202). */
  translateQuestion: (id: number, roundId: number, questionId: number) =>
    requestEmpty("POST", path(id, roundId, `/questions/${questionId}/translation`)),
  /** Store an answer as a new attempt; its feedback is written in the background (202). */
  answerQuestion: (id: number, roundId: number, questionId: number, answer: string) =>
    requestEmpty("POST", path(id, roundId, `/questions/${questionId}/attempts`), { answer }),
  /** Write the feedback of an attempt that has none, in the background (202): never a second attempt. */
  askFeedbackAgain: (id: number, roundId: number, attemptId: number) =>
    requestEmpty("POST", path(id, roundId, `/attempts/${attemptId}/feedback`)),
};
