import type { Round, Row } from "../../api";
import { useSettings } from "./settings";

/** The round the hiring process is at; none when each one is cancelled. */
export const currentRound = (row: Row) =>
  row.rounds.find((round) => round.position !== null && round.position === row.round_position);

/** How the bar and the timeline draw a round not cancelled. */
export const stage = (round: Round, current: Round | undefined) =>
  round.status === "done" ? "done" : round.id === current?.id ? "current" : "to_come";

const ORDER: Row["process"][] = ["upcoming", "to_record", "to_schedule", "waiting", null];
// The API's dates have one UTC format: they sort as text.
const date = (row: Row) => currentRound(row)?.starts_at ?? currentRound(row)?.ends_at ?? "";

/** A UTC date as a datetime-local input holds it, in the browser's time zone, and back. */
export function toLocal(iso: string | null): string {
  if (!iso) return "";
  const at = new Date(iso);
  return new Date(at.getTime() - at.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}
export const toUtc = (local: string) => (local ? new Date(local).toISOString() : null);

/** The order of the interviews: a round to come first, the nearest on top, then what each one needs. */
export function byProcess(a: Row, b: Row): number {
  const order = ORDER.indexOf(a.process) - ORDER.indexOf(b.process);
  return order || (a.process === "upcoming" ? date(a).localeCompare(date(b)) : 0);
}

/** A round's date and time in the browser's time zone, or its deadline; none when not known yet. */
export function useRoundTime(): (round: Pick<Round, "starts_at" | "ends_at">) => string | null {
  const { t, language } = useSettings();
  const format = new Intl.DateTimeFormat(language, { weekday: "long", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  return ({ starts_at, ends_at }) => {
    if (starts_at && ends_at) return format.formatRange(new Date(starts_at), new Date(ends_at));
    if (starts_at) return format.format(new Date(starts_at));
    return ends_at && t("rounds.until", { at: format.format(new Date(ends_at)) });
  };
}
