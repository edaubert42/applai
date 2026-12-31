import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { REASONS, VIEWS, ApiError, api, type Card, type Decision, type Place, type Quota, type View } from "../api";
import ContractFilter, { Picker, matches, useContractChoice } from "../shared/ContractFilter";
import DeclinePanel from "../shared/DeclinePanel";
import { CardBody, Decisions, Header, Logo, OfferRow, useQuotaText, useSourceName } from "../shared/ReviewCard";
import ScanBar from "./ScanBar";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

type Sort = "score" | "date";
const SORTS: readonly Sort[] = ["date", "score"];

const focus = "focus-visible:outline-2 focus-visible:outline-link";
const REREAD_POLL_MS = 5000;
const PAGE = 50; // the offers a view shows at first, and adds at each « Voir plus »
const WIDE = "(min-width: 64rem)"; // Tailwind's lg: the panel stands beside the rows from there on

/** Whether the window is wide enough for the panel beside the rows. */
function useWide() {
  const [wide, setWide] = useState(() => typeof matchMedia === "undefined" || matchMedia(WIDE).matches);
  useEffect(() => {
    if (typeof matchMedia === "undefined") return;
    const query = matchMedia(WIDE);
    const changed = () => setWide(query.matches);
    query.addEventListener("change", changed);
    return () => query.removeEventListener("change", changed);
  }, []);
  return wide;
}

/** The quota a 409 carries as its detail, when it is one. */
function asQuota(detail: unknown): Quota | null {
  const quota = detail as Partial<Quota> | null;
  return typeof quota === "object" && quota !== null && typeof quota.company === "string" && typeof quota.max === "number"
    ? (quota as Quota)
    : null;
}

/**
 * The To review screen: the scan, the three views, and the offers with their decisions.
 * To review lists its offers as rows at the left and shows the selected offer's card in a panel at the right;
 * Later shows its cards. A view's offers load when its tab is first opened.
 * onScanEnded tells the page that a scan ended, so it asks for the services' state again.
 * asked is the offer a link names: its card shows marked, or the screen says why it cannot, and onAskedShown is told.
 */
export default function ReviewScreen({
  onScanEnded,
  asked,
  onAskedShown,
}: {
  onScanEnded: () => void;
  asked: string | null;
  onAskedShown: () => void;
}) {
  const { t } = useSettings();
  const quotaText = useQuotaText();
  const [view, setView] = useState<View>("to_review");
  const [sort, setSort] = useState<Sort>("date");
  const [contract, setContract] = useContractChoice();
  const [lists, setLists] = useState<Partial<Record<View, Card[]>>>({}); // the views opened so far
  const [counts, setCounts] = useState<Record<View, number> | null>(null);
  const [limit, setLimit] = useState(PAGE);
  const [failed, setFailed] = useState(false);
  const [problem, setProblem] = useState(false); // a decision the API refused
  const [full, setFull] = useState<Quota | null>(null); // the quota that refused an Accept
  const [rereadFailed, setRereadFailed] = useState(false);
  const [declining, setDeclining] = useState<number | null>(null);
  const [acceptingId, setAcceptingId] = useState<number | null>(null);
  const [chosen, setChosen] = useState<number | null>(null); // the row picked among those of To review
  const [marked, setMarked] = useState<number | null>(null); // the card a link asked for
  const [gone, setGone] = useState<Exclude<Place, View> | "unknown" | null>(null); // why that card does not show
  const deciding = useRef(false);
  const visible = useRef(new Map<number, number>()); // the share of each card on screen

  const [loads, setLoads] = useState(0); // each change loads the cards again, those of another view once it is opened
  const loadedAt = useRef<Partial<Record<View, number>>>({}); // the value of loads each view was loaded for
  // The answers and decisions so far: of two that overlap, neither says if it knows the other, so the cards load again.
  const changes = useRef(0);
  const reload = useCallback(() => setLoads((count) => count + 1), []);
  const scanned = useCallback(() => {
    reload();
    onScanEnded();
  }, [reload, onScanEnded]);

  useEffect(() => {
    if (loadedAt.current[view] === loads) return;
    let current = true;
    const before = changes.current;
    Promise.all([api.cards(view), api.reviewCounts(), asked === null ? null : api.offerPlace(asked)]).then(
      ([cards, count, place]) => {
        if (!current) return;
        if (changes.current !== before) return reload();
        changes.current += 1;
        loadedAt.current[view] = loads;
        setLists((now) => ({ ...now, [view]: cards }));
        setCounts(count);
        setFailed(false);
        if (place === null) return;
        if (place === "to_review" || place === "later") {
          // The offer's view loads, and asks again where the offer stands; so does a card decided in between.
          if (place !== view) setView(place);
          const card = place === view ? cards.find((other) => other.id === Number(asked)) : undefined;
          if (!card) return reload();
          setMarked(card.id);
          setChosen(card.id);
        } else setGone(place);
        onAskedShown();
      },
      () => current && setFailed(true),
    );
    return () => {
      current = false;
    };
  }, [loads, view, reload, asked, onAskedShown]);

  const loaded = lists[view];
  const matching = useMemo(() => {
    // The card asked for shows whatever contract type is chosen.
    const cards = (loaded ?? []).filter((card) => card.id === marked || matches(contract, card));
    if (view === "screened_out") return cards;
    return [...cards].sort((a, b) =>
      sort === "date"
        ? new Date(b.seen_at).getTime() - new Date(a.seen_at).getTime()
        : (b.score ?? -1) - (a.score ?? -1),
    );
  }, [loaded, view, sort, contract, marked]);
  const shown = useMemo(() => matching.slice(0, limit), [matching, limit]);
  // As many pages as it takes to reach the card asked for, then bring it on screen.
  const markedAt = matching.findIndex((card) => card.id === marked);
  if (markedAt >= limit) setLimit(Math.ceil((markedAt + 1) / PAGE) * PAGE); // kept once the card is decided
  const markedShown = markedAt >= 0 && markedAt < limit;
  useEffect(() => {
    if (markedShown) document.querySelector(`[data-row-id="${marked}"], #offer-${marked}`)?.scrollIntoView?.({ block: "start" });
  }, [marked, markedShown]);
  const decliningCard = shown.find((card) => card.id === declining);
  const asRows = view === "to_review";
  const wide = useWide();
  // The selected offer: the one picked, the first when none is or the one picked left the list.
  const selected = asRows ? (shown.find((card) => card.id === chosen) ?? shown[0]) : undefined;

  // On a narrow window the card opens under its row, and the card above may have just closed: bring the row back up.
  useEffect(() => {
    if (!wide && chosen !== null) document.querySelector(`[data-row-id="${chosen}"]`)?.scrollIntoView?.({ block: "start" });
  }, [wide, chosen]);

  function select(id: number | null) {
    setChosen(id);
    setDeclining(null);
  }

  // In Later the decline panel is far shorter than its card: show the top again. In the panel of To review the
  // card is drawn afresh, its scroll at the top.
  useEffect(() => {
    if (!asRows && declining !== null) document.getElementById(`offer-${declining}`)?.scrollIntoView?.({ block: "start" });
  }, [asRows, declining]);

  function moveBetweenRows(step: 1 | -1) {
    const at = shown.findIndex((card) => card.id === selected?.id);
    const next = shown[Math.min(Math.max(at + step, 0), shown.length - 1)];
    if (!next) return;
    select(next.id);
    document.querySelector<HTMLElement>(`[data-row-id="${next.id}"]`)?.focus();
  }

  // The card in view: the one most on screen, the first when none is known.
  const inView = useCallback(() => {
    let best: Card | undefined;
    for (const card of shown) {
      if (!best || (visible.current.get(card.id) ?? 0) > (visible.current.get(best.id) ?? 0)) best = card;
    }
    return best;
  }, [shown]);

  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        const id = Number((entry.target as HTMLElement).dataset.offerId);
        if (entry.intersectionRatio > 0) visible.current.set(id, entry.intersectionRatio);
        else visible.current.delete(id);
      }
    });
    document.querySelectorAll("[data-offer-id]").forEach((element) => observer.observe(element));
    return () => observer.disconnect();
  }, [shown, declining]);

  /** opensPanel: « Intéressé » itself, whose click or key Chrome still takes to open the side panel. */
  async function decide(card: Card, decision: Decision, opensPanel = false) {
    if (deciding.current) return;
    deciding.current = true;
    if (opensPanel) window.postMessage({ type: "applai-panel" }, window.location.origin); // before any await
    setProblem(false);
    setFull(null);
    if (decision.decision === "interested" || decision.decision === "fast_apply") setAcceptingId(card.id);
    const before = changes.current;
    try {
      await api.decide(card.id, decision);
      const alone = changes.current === before;
      changes.current += 1;
      // « Intéressé » asks the extension for the offer's form in a tab: it opens now (extension/wake.js).
      if (decision.decision === "interested") window.postMessage({ type: "applai-wake" }, window.location.origin);
      if (selected?.id === card.id) {
        const at = matching.indexOf(card);
        select((matching[at + 1] ?? matching[at - 1])?.id ?? null); // the next offer, or the one above the last
      }
      setLists((now) => ({
        ...now,
        ...(alone && decision.decision === "later" && now.later && { later: [{ ...card, state: "later" }, ...now.later] }),
        [view]: now[view]?.filter((other) => other.id !== card.id),
      }));
      const kept = decision.decision === "later" ? 1 : 0;
      if (alone) setCounts((now) => now && { ...now, later: now.later + kept, [view]: now[view] - 1 });
      else reload();
      setDeclining(null);
    } catch (error) {
      const quota = error instanceof ApiError && error.status === 409 ? asQuota(error.detail) : null;
      if (quota) setFull(quota);
      else setProblem(true);
    } finally {
      deciding.current = false;
      setAcceptingId(null);
    }
  }

  // The extension answers within a minute or so: the cards load again until no read is pending.
  const waiting = asRows && (loaded?.some((card) => card.rereading) ?? false);
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(reload, REREAD_POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, reload]);

  async function reread(card: Card) {
    try {
      await api.reread(card.id);
      setRereadFailed(false);
      reload();
    } catch {
      setRereadFailed(true); // not connected, or not an offer to read again
    }
  }

  // A layout effect: a passive one runs after the paint, and a key sent in between would reach the listener of the
  // render before, and decide the card that has just left. The listener itself attaches once and delegates to the ref.
  const onKeyRef = useRef<(event: KeyboardEvent) => void>(() => {});
  useLayoutEffect(() => {
    onKeyRef.current = (event: KeyboardEvent) => {
      const target = event.target instanceof HTMLElement ? event.target : null;
      if (declining !== null || view === "screened_out" || event.ctrlKey || event.metaKey || event.altKey) return;
      if (target && ["TEXTAREA", "INPUT", "SELECT"].includes(target.tagName)) return;
      if (asRows && event.key === "ArrowDown") moveBetweenRows(1);
      else if (asRows && event.key === "ArrowUp") moveBetweenRows(-1);
      else {
        const card = selected ?? inView();
        if (!card) return;
        if (event.key === "ArrowRight") void decide(card, { decision: "interested" }, true);
        else if (event.key === "ArrowLeft") setDeclining(card.id);
        else return;
      }
      event.preventDefault();
    };
  });
  useEffect(() => {
    const listener = (event: KeyboardEvent) => onKeyRef.current(event);
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, []);

  /**
   * An offer's card. In Later the cards follow one another; in To review the card is the panel at the right of the
   * rows: its decisions stay at the bottom while the rest scrolls, and a new body starts at the top.
   */
  function fullCard(card: Card, panel = false) {
    const declined = card.id === decliningCard?.id;
    const body = (
      <>
        {card.id === marked && <p className="font-semibold text-link">{t("offerLink.mark")}</p>}
        {declined ? (
          <>
            <Header card={card} compact />
            <DeclinePanel
              reasons={REASONS}
              onCancel={() => setDeclining(null)}
              onSave={(reasons, note) => void decide(card, { decision: "not_interested", reasons, ...(note ? { note } : {}) })}
            />
          </>
        ) : (
          <CardBody card={card} onReread={() => void reread(card)} />
        )}
      </>
    );
    const decisions = declined ? null : (
      <Decisions
        card={card}
        accepted={card.state === "accepted" || acceptingId === card.id}
        onInterested={() => void decide(card, { decision: "interested" }, true)}
        onFastApply={() => void decide(card, { decision: "fast_apply" })}
        onNotInterested={() => setDeclining(card.id)}
        onLater={() => void decide(card, { decision: "later" })}
        onAlreadyApplied={() => void decide(card, { decision: "not_interested", reasons: ["already_applied"] })}
      />
    );
    return (
      <article
        key={card.id}
        id={`offer-${card.id}`}
        data-offer-id={card.id}
        aria-labelledby={`offer-${card.id}-title`}
        className={
          panel
            ? "lift sticky top-4 flex max-h-[calc(100vh-2rem)] min-w-0 flex-1 flex-col overflow-hidden rounded-card border border-border bg-surface"
            : "lift scroll-mt-4 space-y-5.5 rounded-card border border-border bg-surface p-7"
        }
      >
        {panel ? (
          <>
            <div
              key={`${card.id}-${declined}`}
              className="space-y-5.5 overflow-y-auto p-7 [scrollbar-color:var(--ui-border)_transparent] [scrollbar-width:thin]"
            >
              {body}
            </div>
            {decisions && <div className="border-t border-border p-4">{decisions}</div>}
          </>
        ) : (
          <>
            {body}
            {decisions}
          </>
        )}
      </article>
    );
  }

  const more = matching.length > shown.length && (
    <div className="text-center">
      <button type="button" onClick={() => setLimit(limit + PAGE)} className={button}>
        {t("review.more", { n: matching.length - shown.length })}
      </button>
    </div>
  );

  return (
    <div data-wide={asRows || undefined} className={`mx-auto space-y-7 ${asRows ? "max-w-350" : "max-w-215"}`}>
      <ScanBar onScanned={scanned} onAdded={reload} />
      {counts && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div role="tablist" aria-label={t("review.tabs")} className="flex flex-wrap gap-1 rounded-pill bg-surface p-1">
            {VIEWS.map((name) => (
              <button
                key={name}
                type="button"
                role="tab"
                aria-selected={name === view}
                onClick={() => {
                  setView(name);
                  setLimit(PAGE);
                  if (failed) reload();
                  setFailed(false);
                  select(null);
                  setMarked(null);
                  setGone(null);
                }}
                className={`min-h-11 cursor-pointer rounded-pill px-5 font-medium ${focus} ${
                  name === view ? "blue-pill hover:brightness-90" : "text-muted hover:text-text"
                }`}
              >
                {t(`review.tab.${name}`, { n: counts[name] })}
              </button>
            ))}
          </div>
          <div hidden={!loaded} className="flex flex-wrap items-center gap-3">
            <ContractFilter
              items={loaded ?? []}
              choice={contract}
              onChoose={(type) => {
                setContract(type);
                select(null);
                setMarked(null);
              }}
            />
            {view !== "screened_out" && (
              <Picker
                label={t("review.sort.short")}
                name={t("review.sort.label")}
                value={sort}
                onChoose={setSort}
                options={SORTS.map((by) => ({ value: by, text: t(`review.sort.${by}`) }))}
              />
            )}
          </div>
        </div>
      )}
      {failed && <p role="alert" className="text-minus">{t("review.error")}</p>}
      {!loaded && !failed && <p role="status" className="text-muted">{t("screen.loading")}</p>}
      {gone && <p role="status" className="text-unknown">{t(`offerLink.${gone}`)}</p>}
      {problem && <p role="alert" className="text-minus">{t("decision.error")}</p>}
      {full && <p role="alert" className="text-minus">{quotaText(full)}</p>}
      {rereadFailed && <p role="alert" className="text-minus">{t("card.rereadRefused")}</p>}
      {view === "screened_out" ? (
        <>
          <ScreenedOut cards={shown} acceptingId={acceptingId} onRescue={(card) => void decide(card, { decision: "interested" })} />
          {more}
        </>
      ) : (
        <>
          {asRows ? (
            <div className="flex flex-col items-start gap-6 lg:flex-row">
              <ul className="w-full shrink-0 space-y-3 lg:w-105">
                {shown.map((card) => (
                  <li key={card.id}>
                    <OfferRow card={card} selected={card.id === selected?.id} onSelect={() => select(card.id)} />
                    {!wide && card.id === selected?.id && <div className="mt-3">{fullCard(card)}</div>}
                  </li>
                ))}
                {more && <li>{more}</li>}
              </ul>
              {wide && selected && fullCard(selected, true)}
              {loaded && !selected && (
                <p className="w-full min-w-0 flex-1 rounded-card border border-border bg-surface p-7 text-center text-muted">
                  {t("review.empty")}
                </p>
              )}
            </div>
          ) : (
            <>
              {loaded && shown.length === 0 && <p className="text-center text-muted">{t("review.empty")}</p>}
              {shown.map((card) => fullCard(card))}
              {more}
            </>
          )}
          {shown.length > 0 && (
            <p className="text-center text-sm text-muted">{t(asRows ? "review.keys.rows" : "review.keys")}</p>
          )}
        </>
      )}
    </div>
  );
}

function ScreenedOut({
  cards,
  acceptingId,
  onRescue,
}: {
  cards: Card[];
  acceptingId: number | null;
  onRescue: (card: Card) => void;
}) {
  const { t, lookup } = useSettings();
  const sourceName = useSourceName();
  // applai.screening names a rule by its code; title_word carries the word.
  const ruleText = (rule: string) =>
    rule.startsWith("title_word:")
      ? t("screened.rule.title_word", { word: rule.slice("title_word:".length) })
      : (lookup(`screened.rule.${rule}`) ?? rule);
  return (
    <section className="space-y-3">
      <h2 className="text-xl font-semibold">{t("screened.title")}</h2>
      <p className="text-muted">{t("screened.hint")}</p>
      <ul className="space-y-3">
        {cards.map((card) => (
          <li key={card.id} className="flex flex-wrap items-center gap-4 rounded-block bg-surface p-4">
            <Logo card={card} className="size-10 shrink-0 rounded-xl" />
            <div className="min-w-0 flex-1 basis-60">
              <h3 className="font-semibold [overflow-wrap:anywhere]">{card.title}</h3>
              <p className="text-sm text-muted [overflow-wrap:anywhere]">
                {[card.company, card.source && sourceName(card.source)].filter(Boolean).join(" · ")}
              </p>
            </div>
            <span className="rounded-pill bg-raised px-3 py-1 text-sm">
              {card.rule ? t("screened.rule", { rule: ruleText(card.rule) }) : t("card.score", { n: card.score ?? 0 })}
            </span>
            {card.rule_error && <p className="basis-full text-sm text-muted [overflow-wrap:anywhere]">{card.rule_error}</p>}
            {acceptingId !== card.id && card.state !== "accepted" && (
              <button
                type="button"
                onClick={() => onRescue(card)}
                className={`min-h-11 cursor-pointer rounded-pill border border-outline px-5 font-semibold text-link hover:bg-raised ${focus}`}
              >
                {t("screened.rescue")}
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
