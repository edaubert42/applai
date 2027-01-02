import { useEffect, useId, useRef, useState } from "react";
import type { ArchiveReason, DropReason, Reason } from "../api";
import { useSettings } from "./lib/settings";

// A reason that stands alone: choosing it clears the others, choosing another clears it.
const ALONE = "already_applied";

const REASON_LABELS = {
  company: "reason.company",
  mission: "reason.mission",
  experience: "reason.experience",
  skills: "reason.skills",
  salary: "reason.salary",
  location: "reason.location",
  expired: "reason.expired",
  other: "reason.other",
  already_applied: "reason.already_applied",
  offer_closed: "reason.offer_closed",
  exchange: "reason.exchange",
  no_news: "reason.no_news",
} as const;

// The words of the panel's title, hint and keys line: declining an offer, dropping an application, or
// archiving one, from "In process" or from "Sent".
const WORDS = {
  decline: { title: "decline.title", hint: "decline.hint", keys: "decline.keys" },
  drop: { title: "drop.title", hint: "drop.hint", keys: "drop.keys" },
  archive: { title: "archive.title", hint: "archive.hint", keys: "archive.keys" },
  archive_sent: { title: "archive.title", hint: "archive.hint_sent", keys: "archive.keys" },
} as const;

const action = "min-h-11 rounded-pill px-5 font-semibold focus-visible:outline-2 focus-visible:outline-link";

/**
 * Why the candidate declines an offer, drops or archives an application: the reasons as pills (keys 1
 * to the last) and a note. Enter saves, once a reason is chosen, which archiving does not ask for;
 * Escape cancels. Keys typed in another input stay there.
 */
export default function DeclinePanel<R extends Reason | DropReason | ArchiveReason>({
  reasons,
  kind = "decline",
  initial = [],
  onSave,
  onCancel,
}: {
  reasons: readonly R[];
  kind?: keyof typeof WORDS;
  /** The reasons chosen when the panel opens. */
  initial?: readonly R[];
  onSave: (reasons: R[], note: string) => void;
  onCancel: () => void;
}) {
  const { t } = useSettings();
  const words = WORDS[kind];
  const noteId = useId();
  const hintId = useId();
  const panel = useRef<HTMLDivElement>(null);
  const [chosen, setChosen] = useState<readonly R[]>(initial);
  const [note, setNote] = useState("");
  // The reasons stay in the order of the list, whatever the order they were chosen in.
  const ordered = reasons.filter((reason) => chosen.includes(reason));
  const optional = kind === "archive" || kind === "archive_sent";
  const missing = !optional && ordered.length === 0;

  function toggle(reason: R) {
    setChosen((now) => {
      if (now.includes(reason)) return now.filter((r) => r !== reason);
      return reason === ALONE ? [reason] : [...now.filter((r) => r !== ALONE), reason];
    });
  }

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (panel.current?.closest("[hidden]")) return; // off screen
      const target = event.target instanceof HTMLElement ? event.target : null;
      if (target?.tagName === "INPUT") return;
      const typing = target?.tagName === "TEXTAREA";
      const reason = reasons[Number(event.key) - 1];
      // Archiving asks for no reason, so a key meant for another control must not save it.
      const elsewhere = optional && target !== null && target !== document.body && !panel.current?.contains(target);
      if (event.key === "Escape") {
        onCancel();
      } else if (elsewhere) {
        return;
      } else if (reason && !typing) {
        toggle(reason);
      } else if (event.key === "Enter" && !event.shiftKey && target?.tagName !== "BUTTON") {
        event.preventDefault();
        if (!missing) onSave(ordered, note.trim());
      }
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  });

  return (
    <div ref={panel} className="space-y-4">
      <h3 className="text-xl font-semibold">{t(words.title)}</h3>
      <p className="text-muted">{t(words.hint)}</p>
      <div className="flex flex-wrap gap-2">
        {reasons.map((reason, index) => (
          <button
            key={reason}
            type="button"
            aria-pressed={chosen.includes(reason)}
            onClick={() => toggle(reason)}
            className={`${action} flex cursor-pointer items-center gap-2 border ${
              chosen.includes(reason)
                ? "blue-pill border-primary hover:brightness-90"
                : "border-outline hover:bg-raised"
            }`}
          >
            <kbd className="font-mono text-sm opacity-80">{index + 1}</kbd>
            {t(REASON_LABELS[reason])}
          </button>
        ))}
      </div>
      <div>
        <label htmlFor={noteId} className="mb-1 block text-sm text-muted">
          {t("decline.note")}
        </label>
        <textarea
          id={noteId}
          rows={2}
          maxLength={2000}
          value={note}
          onChange={(event) => setNote(event.target.value)}
          className="w-full rounded-block border border-outline bg-background p-3 focus-visible:outline-2 focus-visible:outline-link"
        />
      </div>
      <div className="flex flex-wrap items-center justify-end gap-3">
        {missing && (
          <p id={hintId} className="text-sm text-muted">
            {t("decline.needReason")}
          </p>
        )}
        <button type="button" onClick={onCancel} className={`${action} cursor-pointer text-link hover:bg-raised`}>
          {t("decline.cancel")}
        </button>
        <button
          type="button"
          disabled={missing}
          aria-describedby={missing ? hintId : undefined}
          onClick={() => onSave(ordered, note.trim())}
          className={`${action} enabled:cursor-pointer disabled:cursor-not-allowed blue-pill enabled:hover:brightness-90 disabled:bg-raised disabled:text-muted`}
        >
          {t("decline.save")}
        </button>
      </div>
      <p className="text-center text-sm text-muted">{t(words.keys)}</p>
    </div>
  );
}
