/** A filling agent stopped as its tab could not be locked against sending (applai.browser): its
 * message is a sentence of its own, never inside « Remplissage impossible : … ». */
export const LOCK_FAILED = "fill_lock_failed";

/** What the server recorded, in the candidate's language: a code, maybe with a detail after ":".
 * A detail with a sentence of its own keyed `code.detail` shows that sentence (judge_answer:short_value).
 * A message with {reason} takes the detail up to its next ":" as {detail}, and words what follows
 * as codes of their own (linkedin_offer:562:linkedin_stopped); with no {detail}, it words the
 * whole detail (cv_untailored: cv_pages:2; cv_dashes:1).
 * Free text (an agent's words or error, a message stored before codes) shows as it is. */
export function serverMessage(text: string, lookup: (key: string) => string | undefined): string {
  const [code, ...rest] = text.split(":");
  const detail = rest.join(":");
  const own = rest.length ? lookup(`message.${code}.${detail}`) : undefined;
  if (own !== undefined) return own;
  const message = lookup(`message.${code}`);
  if (message === undefined) return text;
  if (!message.includes("{reason}")) return message.replace("{detail}", () => detail);
  const [first = "", ...after] = rest;
  const reason = message.includes("{detail}") ? after.join(":") : detail;
  return message.replace("{detail}", () => first).replace("{reason}", () => serverMessages(reason.trim(), lookup));
}

/** The errors the server joined with "; " (the scan's), each worded and joined with a space;
 * free text without a code is returned as it is. */
export function serverMessages(text: string, lookup: (key: string) => string | undefined): string {
  const parts = text.split("; ");
  const worded = parts.map((part) => serverMessage(part, lookup));
  return worded.every((part, i) => part === parts[i]) ? text : worded.join(" ");
}
