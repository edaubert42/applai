/** A filling agent stopped as its tab could not be locked against sending (applai.browser): its
 * message is a sentence of its own, never inside « Remplissage impossible : … ». */
export const LOCK_FAILED = "fill_lock_failed";

/** What the server recorded, in the candidate's language: a code, maybe with a detail after ":",
 * which has a sentence of its own when one is keyed `code.detail` (judge_answer:short_value).
 * Free text (an agent's words or error, a message stored before codes) shows as it is. */
export function serverMessage(text: string, lookup: (key: string) => string | undefined): string {
  const [code, ...detail] = text.split(":");
  const own = detail.length ? lookup(`message.${code}.${detail.join(":")}`) : undefined;
  return own ?? lookup(`message.${code}`)?.replace("{detail}", detail.join(":")) ?? text;
}
