/** A filling agent stopped as its tab could not be locked against sending (applai.browser): its
 * message is a sentence of its own, never inside « Remplissage impossible : … ». */
export const LOCK_FAILED = "fill_lock_failed";

/** What the server recorded, in the candidate's language: a code, maybe with a detail after ":".
 * A message with {reason} takes the detail up to its next ":" as {detail}, and words what follows
 * as a code of its own (linkedin_offer:562:linkedin_stopped).
 * Free text (an agent's words or error, a message stored before codes) shows as it is. */
export function serverMessage(text: string, lookup: (key: string) => string | undefined): string {
  const [code, ...rest] = text.split(":");
  const message = lookup(`message.${code}`);
  if (message === undefined) return text;
  const detail = rest.join(":");
  if (!message.includes("{reason}")) return message.replace("{detail}", detail);
  const [first = "", ...reason] = rest;
  return message.replace("{detail}", first).replace("{reason}", serverMessage(reason.join(":"), lookup));
}

/** The errors the server joined with "; " (the scan's), each worded and joined with a space;
 * free text without a code is returned as it is. */
export function serverMessages(text: string, lookup: (key: string) => string | undefined): string {
  const parts = text.split("; ");
  const worded = parts.map((part) => serverMessage(part, lookup));
  return worded.every((part, i) => part === parts[i]) ? text : worded.join(" ");
}
