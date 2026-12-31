import type { Reply } from "../api";
import { useSettings } from "../shared/lib/settings";

const CALENDAR = "M8 2v4M16 2v4M3 10h18M5 4h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z";
const BUBBLE = "M7.9 20A9 9 0 1 0 4 16.1L2 22z";
const CROSS = "M18 6 6 18M6 6l12 12";
const REFUSED = "bg-minus-border/35";

/** Each kind of reply: its word, its icon and its colour, the one of the sends' chart. */
const MARKS = {
  interview: ["applications.interview", CALENDAR, "bg-score text-surface"],
  exchange: ["applications.exchange", BUBBLE, "bg-status-orange/25"],
  refusal: ["applications.refuse", CROSS, REFUSED],
  probable_refusal: ["applications.refusal.probable_mark", CROSS, REFUSED],
} as const;

/** What a company's reply says, read at a glance, on its card and on its application's row. */
export default function ReplyMark({ kind }: { kind: Reply["kind"] }) {
  const { t } = useSettings();
  const [word, icon, colour] = MARKS[kind];
  return (
    <span data-mark className={`inline-flex items-center gap-1 rounded-pill px-2 py-0.5 text-xs font-semibold whitespace-nowrap ${colour}`}>
      <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" className="size-3.5">
        <path d={icon} />
      </svg>
      {t(word)}
    </span>
  );
}
