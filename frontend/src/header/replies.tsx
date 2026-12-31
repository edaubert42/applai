import { useCallback, useEffect, useState } from "react";
import { api, type Reply } from "../api";
import ClearButton from "./ClearButton";
import RefusalButton from "../shared/RefusalButton";
import ReplyMark from "../shared/ReplyMark";
import { Logo } from "../shared/ReviewCard";
import { useRoundTime } from "../shared/lib/rounds";
import { useSettings } from "../shared/lib/settings";

/**
 * The companies' replies not cleared, as applAI keeps them; null until it first answers, and an ask it does
 * not answer changes nothing. What this page saw or cleared holds over an older answer; a clear that fails
 * brings its card back.
 */
export function useReplies(asks: number, scanEnds: number) {
  const [listed, setListed] = useState<Reply[] | null>(null);
  const [down, setDown] = useState(false);
  const [seen, setSeen] = useState<number[]>([]);
  const [cleared, setCleared] = useState<number[]>([]);

  useEffect(() => {
    let current = true;
    api.replies().then(
      (next) => {
        if (!current) return;
        setListed(next);
        setDown(false);
      },
      () => current && setDown(true),
    );
    return () => {
      current = false;
    };
  }, [asks, scanEnds]);

  const see = useCallback((ids: number[]) => {
    api.seeReplies(ids).then(
      () => setSeen((old) => [...old, ...ids]),
      () => {}, // still not seen: the bell counts them again
    );
  }, []);
  const clear = useCallback((ids: number[]) => {
    if (ids.length === 0) return;
    setCleared((old) => [...old, ...ids]);
    api.clearReplies(ids).catch(() => setCleared((old) => old.filter((id) => !ids.includes(id))));
  }, []);

  const replies = (listed ?? []).filter(({ id }) => !cleared.includes(id)).map((reply) => ({ ...reply, seen: reply.seen || seen.includes(reply.id) }));
  return { listed, replies, answered: listed !== null && !down, see, clear };
}

/** One reply: a click opens its application; a probable refusal has « Confirm ». onWaiting holds the passing
 * card from the click on « Confirm » until applAI took it. */
export function ReplyCard({
  reply,
  fresh,
  onOpen,
  onClear,
  onConfirmed,
  onWaiting,
}: {
  reply: Reply;
  fresh: boolean;
  onOpen: () => void;
  onClear: () => void;
  onConfirmed: () => void;
  onWaiting?: (waiting: boolean) => void;
}) {
  const { formatDay } = useSettings();
  const time = useRoundTime();
  const when = reply.kind === "interview" ? time({ starts_at: reply.starts_at, ends_at: null }) : null;
  useEffect(() => () => onWaiting?.(false), [onWaiting]);
  return (
    <li data-reply aria-label={reply.company} className="group relative flex items-center gap-3 rounded-block border border-border bg-raised p-3">
      <Logo card={reply} className="size-10 shrink-0 rounded-xl" />
      <div className="min-w-0 flex-1">
        <p className="flex flex-wrap items-center gap-x-2">
          {/* The button covers the card: a click anywhere on it opens the application. */}
          <button type="button" onClick={onOpen} className="cursor-pointer text-left font-semibold after:absolute after:inset-0 after:rounded-block focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-link">
            {reply.company}
          </button>
          <ReplyMark kind={reply.kind} />
          <time dateTime={reply.received_at} className="text-muted">{formatDay(reply.received_at)}</time>
          {fresh && <span data-new aria-hidden="true" className="size-2 rounded-pill bg-link" />}
        </p>
        <p>{reply.title}</p>
        <p data-sentence>{when ?? `“${reply.quote}”`}</p>
      </div>
      {reply.kind === "probable_refusal" && (
        <div className="relative max-w-32 shrink-0" onClickCapture={() => onWaiting?.(true)}>
          <RefusalButton
            id={reply.application_id}
            refused={false}
            label="applications.refusal.confirm"
            onDone={() => {
              onWaiting?.(false);
              onConfirmed();
            }}
          />
        </div>
      )}
      <ClearButton onClick={onClear} />
    </li>
  );
}
