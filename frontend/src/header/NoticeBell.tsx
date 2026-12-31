import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { api, type Reply } from "../api";
import ClearButton from "./ClearButton";
import { ReplyCard, useReplies } from "./replies";
import ReloadExtension from "../shared/ReloadExtension";
import { ServiceLogo } from "../shared/ServiceLogo";
import { serverMessages } from "../shared/lib/server-message";
import { STATE_DOT, serviceHint, serviceName } from "../shared/lib/service-state";
import { useSettings, useStored } from "../shared/lib/settings";
import { isMarked, itemsOf, marked, noticesOf, synced, type Item, type Marks, type Notice, type Told } from "./notices";

const NOTICES_MS = 60_000;
const PASSING_MS = 6_000;
const STORE = "applai.notices";
const link = "cursor-pointer text-sm font-semibold text-link focus-visible:outline-2 focus-visible:outline-link";

const stored = () => JSON.parse(localStorage.getItem(STORE) ?? "{}") as Marks;

/**
 * The bell of the header: in its panel, the companies' replies, a card each, then the incidents (the services
 * red or orange and the last scan's errors), a card per service, until cleared. The bell counts those not
 * seen. It asks again each time scanEnds changes, each return of the window's focus and each minute; an ask
 * applAI does not answer changes nothing. With the panel closed, one arriving while the page is open also
 * shows on a passing card.
 */
export default function NoticeBell({
  scanEnds,
  onOpenSettings,
  onOpenApplication,
}: {
  scanEnds: number;
  onOpenSettings: () => void;
  onOpenApplication: (id: number) => void;
}) {
  const { t } = useSettings();
  const [told, setTold] = useState<Told | null>(null);
  const [down, setDown] = useState(false);
  const [open, setOpen] = useState(false);
  const [dotted, setDotted] = useState<string[]>([]);
  const [asks, setAsks] = useState(0);
  const [passing, setPassing] = useState<string[]>([]); // the keys of the problems and replies on the passing card
  const [reloading, setReloading] = useState(false);
  // What this page has met, kept like the store: a problem not in it is new. Null until applAI first answers.
  const known = useRef<Marks | null>(null);
  const gone = useCallback(() => setPassing([]), []);
  const ask = useCallback(() => setAsks((count) => count + 1), []);
  const box = useRef<HTMLDivElement>(null);
  const bell = useRef<HTMLButtonElement>(null);
  const [saved, setSaved] = useStored<string>(STORE, null, "{}");
  const { listed, replies, answered, see, clear: clearReplies } = useReplies(asks, scanEnds);
  const met = useRef<number[] | null>(null); // the replies this page has had; null until applAI first gives them
  const sending = useRef(new Set<number>()); // the replies marked seen since the panel opened

  // Reads the store as it writes it: what another open page marked stays.
  const change = useCallback(
    (next: (marks: Marks) => Marks) => {
      const merged = JSON.stringify(next(stored()));
      localStorage.setItem(STORE, merged);
      setSaved(merged);
    },
    [setSaved],
  );
  const shut = useCallback(() => {
    setOpen(false);
    setDotted([]);
    setPassing([]);
    sending.current.clear(); // one applAI did not record is tried again at the next opening
    bell.current?.focus({ preventScroll: true }); // a click far down the page must not scroll it back up
  }, []);

  useEffect(() => {
    if (!listed) return;
    const before = met.current;
    met.current = [...(before ?? []), ...listed.map(({ id }) => id)];
    if (!before) return;
    const fresh = listed.filter(({ id, seen }) => !seen && !before.includes(id)).map(({ id }) => `reply:${id}`);
    setPassing((keys) => [...keys, ...fresh]);
  }, [listed]);

  useEffect(() => {
    let current = true;
    Promise.all([api.services(), api.scanStatus()]).then(
      ([services, { running, last_scan: last }]) => {
        if (!current) return;
        const scannedAt = last && (last.finished_at ?? last.started_at);
        // A scan applAI restarted during never ends: like a running one, it has not met every problem.
        const partial = running || last?.finished_at === null;
        setTold({ services, partial, errors: last?.errors ?? [], scannedAt });
        setDown(false);
      },
      () => current && setDown(true),
    );
    return () => {
      current = false;
    };
  }, [asks, scanEnds]);
  useEffect(() => {
    window.addEventListener("focus", ask);
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") ask();
    }, NOTICES_MS);
    return () => {
      window.removeEventListener("focus", ask);
      clearInterval(timer);
    };
  }, [ask]);
  useEffect(() => {
    if (!told) return;
    const items = itemsOf(told);
    const before = known.current;
    // The store's marks first: a scan running as the page opens has not met all the problems known before.
    known.current = synced(before ?? stored(), items, told);
    if (before) {
      const present = new Set(items.flatMap((item) => item.keys));
      const fresh = items.filter((item) => !item.keys.some((key) => before[key])).flatMap((item) => item.keys);
      setPassing((keys) => [...keys.filter((key) => key.startsWith("reply:") || present.has(key)), ...fresh]);
    }
    change((marks) => synced(marks, items, told));
  }, [told, change]);
  useEffect(() => {
    if (!open) return;
    // Caught before the page's own handlers: a clicked button of the panel is still in it, and Escape closes nothing else.
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent) {
        if (event.key !== "Escape") return;
        event.stopPropagation();
      } else if (box.current?.contains(event.target as Node)) return;
      shut();
    };
    document.addEventListener("click", close, true);
    document.addEventListener("keydown", close, true);
    return () => {
      document.removeEventListener("click", close, true);
      document.removeEventListener("keydown", close, true);
    };
  }, [open, shut]);

  const marks = JSON.parse(saved) as Marks;
  const notices = told ? noticesOf(told, itemsOf(told), marks) : [];
  const unseen = notices.filter((notice) => notice.items.some((item) => !isMarked(marks, item, "seen")));
  // With the panel open, what is not seen yet gets its dot, then is marked seen.
  const arrived = open ? unseen.flatMap((notice) => notice.items).filter((item) => !isMarked(marks, item, "seen")) : [];
  const unread = replies.filter((reply) => !reply.seen);
  const arriving = [...arrived.flatMap((item) => item.keys), ...(open ? unread.map(({ id }) => `reply:${id}`) : [])];
  const undotted = arriving.filter((key) => !dotted.includes(key));
  if (undotted.length > 0) setDotted([...dotted, ...undotted]);
  useEffect(() => {
    if (arrived.length > 0) change((kept) => marked(kept, arrived, "seen"));
    if (!open) return;
    const ids = unread.map(({ id }) => id).filter((id) => !sending.current.has(id));
    for (const id of ids) sending.current.add(id);
    if (ids.length > 0) see(ids);
  });

  const count = open ? 0 : unseen.length + unread.length;
  const label = count ? `${t("notices.title")} (${count})` : t("notices.title");
  const clear = (items: Item[]) => change((kept) => marked(kept, items, "cleared"));
  const clearAll = () => {
    clear(notices.flatMap((notice) => notice.items));
    clearReplies(replies.map(({ id }) => id));
  };
  const setServices = (services: Told["services"]) => setTold((last) => last && { ...last, services });
  const passed = open
    ? []
    : notices.filter((notice) => notice.items.some((item) => !isMarked(marks, item, "seen") && item.keys.some((key) => passing.includes(key))));
  const passedReplies = open ? [] : unread.filter(({ id }) => passing.includes(`reply:${id}`));
  const total = passed.length + passedReplies.length;
  const openApplication = (reply: Reply) => {
    if (!reply.seen) see([reply.id]);
    shut();
    onOpenApplication(reply.application_id);
  };
  const replyCard = (reply: Reply, onWaiting?: (waiting: boolean) => void) => (
    <ReplyCard
      key={reply.id}
      reply={reply}
      fresh={dotted.includes(`reply:${reply.id}`)}
      onOpen={() => openApplication(reply)}
      onClear={() => clearReplies([reply.id])}
      onConfirmed={ask}
      onWaiting={onWaiting}
    />
  );
  return (
    <div ref={box} className="relative">
      <button
        ref={bell}
        type="button"
        aria-label={label}
        aria-expanded={open}
        title={label}
        onClick={() => (open ? shut() : setOpen(true))}
        className="relative inline-flex size-11 cursor-pointer items-center justify-center rounded-pill hover:bg-raised focus-visible:outline-2 focus-visible:outline-link"
      >
        <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" className="size-5">
          <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9M10.3 21a1.94 1.94 0 0 0 3.4 0" />
        </svg>
        {count > 0 && <span className="blue-pill absolute top-0 right-0 min-w-4.5 rounded-pill px-1 text-xs font-bold">{count}</span>}
      </button>
      {open && (
        <div
          role="dialog"
          aria-label={t("notices.title")}
          className="absolute right-0 z-30 mt-1 flex max-h-[calc(100vh-6rem)] w-108 max-w-[90vw] flex-col gap-3 overflow-y-auto rounded-block border border-border bg-surface p-4 shadow-lg"
        >
          <div className="flex items-center justify-between gap-3">
            <h2 className="font-semibold">{t("notices.title")}</h2>
            {notices.length + replies.length > 0 && (
              <button type="button" onClick={clearAll} className={link}>
                {t("notices.clear_all")}
              </button>
            )}
          </div>
          {replies.length > 0 && <Group title={t("notices.replies")}>{replies.map((reply) => replyCard(reply))}</Group>}
          {notices.length > 0 && (
            <Group title={t("notices.incidents")}>
              {notices.map((notice) => (
                <NoticeCard
                  key={notice.id}
                  notice={notice}
                  fresh={notice.items.some((item) => item.keys.some((key) => dotted.includes(key)))}
                  onClear={() => clear(notice.items)}
                  onServices={setServices}
                />
              ))}
            </Group>
          )}
          {notices.length + replies.length === 0 && told && !down && answered && <p className="text-sm text-muted">{t("notices.none")}</p>}
          <a
            href="#settings"
            onClick={(event) => {
              event.preventDefault();
              shut();
              onOpenSettings();
            }}
            className={`border-t border-border pt-3 ${link}`}
          >
            {t("nav.settings")}
          </a>
        </div>
      )}
      {/* Always there: a screen reader only reads what comes into a live region it already knows. */}
      <div aria-live="polite" data-passing className="fixed top-20 right-6 z-30 w-108 max-w-[90vw] text-sm [overflow-wrap:anywhere]">
        {total > 0 && (
          <PassingCard key={total > 1 ? "several" : (passed[0]?.id ?? passedReplies[0]!.id)} since={passing.join()} waiting={reloading} onGone={gone}>
            {total > 1 ? (
              <button
                type="button"
                onClick={() => {
                  setOpen(true);
                  bell.current?.focus({ preventScroll: true });
                }}
                className="w-full cursor-pointer rounded-block border border-border bg-raised p-3 text-left font-semibold focus-visible:outline-2 focus-visible:outline-link"
              >
                {t("notices.new", { n: total })}
              </button>
            ) : (
              <ul>
                {passedReplies.length > 0 ? (
                  replyCard(passedReplies[0]!, setReloading)
                ) : (
                  <NoticeCard notice={passed[0]!} fresh={false} onClear={() => clear(passed[0]!.items)} onServices={setServices} onWaiting={setReloading} />
                )}
              </ul>
            )}
          </PassingCard>
        )}
      </div>
    </div>
  );
}

/** A named group of the panel's cards. */
function Group({ title, children }: { title: string; children: ReactNode }) {
  const id = useId();
  return (
    <section className="flex flex-col gap-2 text-sm [overflow-wrap:anywhere]">
      <h3 id={id} className="px-1 font-semibold text-muted">
        {title}
      </h3>
      <ul aria-labelledby={id} className="flex flex-col gap-3">
        {children}
      </ul>
    </section>
  );
}

/** Calls onGone 6 seconds after `since` last changed, later while the pointer or the focus is on it, or while waiting. */
function PassingCard({ since, waiting, onGone, children }: { since: string; waiting: boolean; onGone: () => void; children: ReactNode }) {
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const card = useRef<HTMLDivElement>(null);
  const held = hovered || focused || waiting;
  // A focused button removed or disabled by a redraw sends no blur that can be counted on.
  useEffect(() => {
    if (focused && !card.current?.querySelector(":focus:not(:disabled)")) setFocused(false);
  }, [children, focused]);
  useEffect(() => {
    if (held) return;
    const timer = setTimeout(onGone, PASSING_MS);
    return () => clearTimeout(timer);
  }, [held, since, onGone]);
  return (
    <div
      ref={card}
      role="status"
      onPointerEnter={() => setHovered(true)}
      onPointerLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)}
      onBlur={(event) => setFocused(event.currentTarget.contains(event.relatedTarget))}
      className="rounded-block shadow-lg"
    >
      {children}
    </div>
  );
}

function NoticeCard({
  notice,
  fresh,
  onClear,
  onServices,
  onWaiting,
}: {
  notice: Notice;
  fresh: boolean;
  onClear: () => void;
  onServices: (services: Told["services"]) => void;
  onWaiting?: (waiting: boolean) => void;
}) {
  const { lookup, formatTime } = useSettings();
  const [unfolded, setUnfolded] = useState(false);
  const name = serviceName(notice.id, lookup);
  const [first, ...others] = notice.items.map((item, i) => (
    <span key={i} data-sentence className="block">
      {item.row && !item.row.last_error ? serviceHint(item.row, lookup) : serverMessages(item.error, lookup)}
    </span>
  ));
  return (
    <li
      aria-label={name}
      className={`group relative flex gap-3 rounded-block border border-border bg-raised p-3 [&_.text-minus]:text-text ${others.length ? "shadow-[0_5px_0_-2px_var(--ui-border)]" : ""}`}
    >
      <span className="relative self-start">
        <ServiceLogo id={notice.id} category={notice.category} name={name} size="lg" />
        <span aria-hidden="true" className={`absolute -right-0.5 -bottom-0.5 size-2.5 rounded-pill ${STATE_DOT[notice.state]}`} />
      </span>
      <div className="min-w-0 flex-1">
        <p className="flex flex-wrap items-center gap-x-2">
          <span className="font-semibold">{name}</span>
          {notice.at > 0 && <span className="text-muted">{formatTime(new Date(notice.at).toISOString())}</span>}
          {fresh && <span data-new aria-hidden="true" className="size-2 rounded-pill bg-link" />}
        </p>
        {others.length === 0 ? (
          first
        ) : (
          <>
            <button type="button" aria-expanded={unfolded} onClick={() => setUnfolded(!unfolded)} className="flex w-full cursor-pointer items-start gap-2 text-left focus-visible:outline-2 focus-visible:outline-link">
              <span className="min-w-0 flex-1">{first}</span>
              <span className="rounded-pill bg-surface px-2 font-semibold">{others.length + 1}</span>
            </button>
            {unfolded && others}
          </>
        )}
      </div>
      {notice.service && (
        <div className="max-w-32 shrink-0 self-center empty:hidden">
          <ReloadExtension service={notice.service} onServices={onServices} onWaiting={onWaiting} />
        </div>
      )}
      <ClearButton onClick={onClear} />
    </li>
  );
}
