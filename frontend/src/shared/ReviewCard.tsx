import { useState, type ReactNode } from "react";
import type { Card, Point, Quota, Topic } from "../api";
import { useDemo } from "./lib/demo";
import FastApplyMark from "./FastApplyMark";
import { ServiceLogo } from "./ServiceLogo";
import { serverMessage } from "./lib/server-message";
import { serviceName } from "./lib/service-state";
import { useSettings } from "./lib/settings";

const MARKS = {
  "+": { text: "text-plus" },
  "−": { text: "text-minus" },
  "?": { text: "text-unknown" },
} as const;

const SIGN = { plus: "+ ", minus: "− " };
const focus ="focus-visible:outline-2 focus-visible:outline-link";
const label = "mb-2 text-[13px] font-semibold uppercase tracking-wide text-muted";

/** The company's initials, as "AR" for Acme Robotics. */
function initials(company: string): string {
  const words = company.split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? words.slice(0, 2).map((word) => word[0]).join("") : company.slice(0, 2);
  return letters.toUpperCase();
}

/** The company's logo, or its initials on a pastel square when it has none or it fails. */
export function Logo({ card, className }: { card: Pick<Card, "company" | "logo">; className: string }) {
  const [broken, setBroken] = useState(false);
  if (card.logo && !broken) {
    return (
      <img
        src={`/api/logos/${encodeURIComponent(card.logo)}`}
        alt={card.company}
        loading="lazy"
        decoding="async"
        onError={() => setBroken(true)}
        // logos are drawn for white, in either theme; the theme has no white token
        className={`${className} bg-[#fff] object-contain`}
      />
    );
  }
  const hue = [...card.company].reduce((sum, char) => (sum * 31 + char.charCodeAt(0)) % 360, 7);
  return (
    <span
      aria-hidden="true"
      style={{ background: `hsl(${hue} 60% 85%)`, color: `hsl(${hue} 50% 25%)` }}
      className={`${className} flex items-center justify-center font-semibold`}
    >
      {initials(card.company)}
    </span>
  );
}

/** Where the watch found an offer, in words; the key itself when it has no name. */
export function useSourceName(): (source: string) => string {
  const { lookup } = useSettings();
  return (source) => lookup(`source.${source}`) ?? source;
}

/** « Quota chez Norvane : 3/3 sur 90 jours », and the date of the next place once it is full. */
export function useQuotaText(): (quota: Quota) => string {
  const { t, formatDate } = useSettings();
  return (quota) =>
    t("card.quota", { company: quota.company, used: quota.used, max: quota.max, days: quota.days }) +
    (quota.next_free ? t("card.quotaNext", { date: formatDate(quota.next_free) }) : "");
}

function Mark({ verdict }: { verdict: Point["verdict"] }) {
  return <span className={`${MARKS[verdict].text} font-bold`}>{verdict}</span>;
}

// Lucide's icons (ISC), shared by the key facts and the topics.
const PIN = <><path d="M20 10c0 5-5.5 10.2-7.4 11.8a1 1 0 0 1-1.2 0C9.5 20.2 4 15 4 10a8 8 0 0 1 16 0" /><circle cx="12" cy="10" r="3" /></>;
const FILE = <><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z" /><path d="M14 2v4a2 2 0 0 0 2 2h4M10 9H8M16 13H8M16 17H8" /></>;

// The topics of Pour and Contre, always in this order, each with its icon: the job, the place, the terms, the fit, the start.
const TOPIC_ICONS: readonly (readonly [Topic, ReactNode])[] = [
  ["job", <path d="m18 16 4-4-4-4M6 8l-4 4 4 4M14.5 4l-5 16" />],
  ["place", PIN],
  ["terms", FILE],
  ["profile", <><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2" /><circle cx="12" cy="7" r="4" /></>],
  ["start", <><path d="M8 2v4M16 2v4M3 10h18" /><rect width="18" height="18" x="3" y="4" rx="2" /></>],
];

/** The points by topic; a card triaged before topics has none, and its points keep their order. */
function Points({ points }: { points: (Point & { topic?: Topic })[] }) {
  const rank = (point: { topic?: Topic }) => {
    const at = TOPIC_ICONS.findIndex(([topic]) => topic === point.topic);
    return at < 0 ? TOPIC_ICONS.length : at;
  };
  return (
    <ul className="space-y-2">
      {points.toSorted((a, b) => rank(a) - rank(b)).map((point) => {
        const icon = TOPIC_ICONS.find(([topic]) => topic === point.topic)?.[1];
        return (
          <li key={point.text} data-topic={point.topic} className="flex gap-2">
            <Mark verdict={point.verdict} />
            {icon && (
              <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="mt-1 size-3.5 shrink-0 text-muted">
                {icon}
              </svg>
            )}
            <span>{point.text}</span>
          </li>
        );
      })}
    </ul>
  );
}

// The key facts, always in this order, each with its icon: where, how, which contract, what experience, how much.
const TAG_ICONS = [
  ["location", PIN],
  ["work_mode", <><path d="M6 22V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v18Z" /><path d="M6 12H4a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h2M18 9h2a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-2M10 6h4M10 10h4M10 14h4M10 18h4" /></>],
  ["contract", FILE],
  ["experience", <><path d="M16 20V4a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16" /><rect width="20" height="14" x="2" y="6" rx="2" /></>],
  ["salary", <><rect width="20" height="12" x="2" y="6" rx="2" /><circle cx="12" cy="12" r="2" /><path d="M6 12h.01M18 12h.01" /></>],
] as const;
// A fact's chip: tinted green when it fits the targets, red when it does not, plain when the offer leaves it open.
const FACT_TONES = {
  "+": { chip: "border-plus-border bg-plus-bg text-plus", word: "card.fact.plus" },
  "−": { chip: "border-minus-border bg-minus-bg text-minus", word: "card.fact.minus" },
  "?": { chip: "border-border bg-raised text-text", word: "card.fact.unknown" },
} as const;
// shortcut: cards triaged before the agent left silent tags out still say « Non précisé »; drop once none is left.
const SILENT = /^non (précis|indiqu|communiqu|renseign)/i;

function Block({ title, tone, children }: { title: ReactNode; tone: string; children: ReactNode }) {
  return (
    <section className={`min-w-0 rounded-block border p-5 ${tone}`}>
      <h3 className="mb-3 font-semibold">{title}</h3>
      {children}
    </section>
  );
}

// The ring's colour from the best score to the lowest: blue from 75, green from 65, amber from 55, grey below.
const SCORE_TONES = [
  [75, "text-score"],
  [65, "text-status-green"],
  [55, "text-status-orange"],
  [0, "text-muted"],
] as const;

/** The score in a ring filled to it and coloured by its level; « Score 87 » for screen readers. */
function ScoreRing({ score, small }: { score: number; small: boolean }) {
  const { t } = useSettings();
  const tone = SCORE_TONES.find(([from]) => score >= from)![1];
  const circle = { cx: 18, cy: 18, r: 16.25, fill: "none", strokeWidth: 3 };
  return (
    <span data-score className={`relative grid shrink-0 place-items-center font-bold tabular-nums ${small ? "size-13" : "size-18 text-xl"}`}>
      <svg aria-hidden="true" viewBox="0 0 36 36" className={`score-ring absolute inset-0 -rotate-90 ${tone}`}>
        <circle {...circle} className="stroke-border" />
        <circle {...circle} data-score-fill pathLength={100} stroke="currentColor" style={{ strokeDasharray: `${score} 100` }} />
      </svg>
      <span aria-hidden="true" className="text-text">{score}</span>
      <span className="sr-only">{t("card.score", { n: score })}</span>
    </span>
  );
}

const STAR = "M12 2.5l2.9 6.1 6.6.8-4.9 4.6 1.3 6.6L12 17.3l-5.9 3.3 1.3-6.6-4.9-4.6 6.6-.8z";

export function Star({ className }: { className: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={className}>
      <path fill="currentColor" d={STAR} />
    </svg>
  );
}

/** Five stars, each filled to its share of the rating: 4.3 fills four and 30 % of the fifth. */
export function Stars({ rating }: { rating: number }) {
  return (
    <span className="inline-flex gap-px">
      {[0, 1, 2, 3, 4].map((index) => (
        <span key={index} className="relative size-4">
          <Star className="absolute inset-0 size-4 text-outline" />
          <span
            data-star-fill
            className="absolute inset-0 overflow-hidden"
            style={{ width: `${Math.round(Math.min(1, Math.max(0, rating - index)) * 100)}%` }}
          >
            <Star className="size-4 text-status-orange" />
          </span>
        </span>
      ))}
    </span>
  );
}

const ratingText = (rating: number, language: string) => rating.toLocaleString(language, { minimumFractionDigits: 1 });

/** The company as an uppercase eyebrow, then its Glassdoor rating as five stars and the link to its page, when it has one. */
export function CompanyLine({ company, glassdoor }: { company: string; glassdoor: Card["glassdoor"] }) {
  const { t, language } = useSettings();
  return (
    <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <span className="text-[13px] font-bold tracking-widest text-link uppercase [overflow-wrap:anywhere]">{company}</span>
      {glassdoor && (
        <a
          href={glassdoor.url}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={t("card.glassdoor", { rating: ratingText(glassdoor.rating, language) })}
          className={`inline-flex items-center gap-2 border-l border-outline pl-3 ${focus}`}
        >
          <Stars rating={glassdoor.rating} />
          <span className="text-sm font-semibold">{ratingText(glassdoor.rating, language)}</span>
          <span className="text-xs text-muted underline">{t("card.glassdoorName")}</span>
        </a>
      )}
    </p>
  );
}

/** A row's first line: the company as a small uppercase eyebrow, then the small star and its rating, when it has one. */
export function RowCompany({ company, glassdoor }: { company: string; glassdoor: Card["glassdoor"] }) {
  const { t, language } = useSettings();
  return (
    <span data-line className="flex flex-wrap items-center gap-x-2.5">
      <span className="text-[11px] font-bold tracking-wider text-link uppercase [overflow-wrap:anywhere]">{company}</span>
      {glassdoor && (
        <span className="inline-flex shrink-0 items-center gap-1 text-xs font-bold text-unknown">
          <Star className="size-3 text-status-orange" />
          <span aria-hidden="true">{ratingText(glassdoor.rating, language)}</span>
          <span className="sr-only">{t("card.glassdoor", { rating: ratingText(glassdoor.rating, language) })}</span>
        </span>
      )}
    </span>
  );
}

/** The framed header of a card: the logo, the company and its Glassdoor rating above the title, the score, the tags. */
export function Header({ card, compact = false }: { card: Card; compact?: boolean }) {
  const { t } = useSettings();
  const sourceName = useSourceName();
  const quotaText = useQuotaText();
  return (
    <header className="rounded-[22px] border border-border bg-raised p-5">
      <div className="flex items-center gap-4">
        <Logo card={card} className={`${compact ? "size-10" : "size-14"} shrink-0 rounded-2xl`} />
        <div className="min-w-0 flex-1">
          <CompanyLine company={card.company} glassdoor={card.glassdoor} />
          <h2
            id={`offer-${card.id}-title`}
            className={`${compact ? "text-lg" : "text-2xl"} font-semibold [overflow-wrap:anywhere]`}
          >
            {card.title}
          </h2>
        </div>
        {card.score !== null && <ScoreRing score={card.score} small={compact} />}
      </div>
      {card.earlier_application && (
        <p className="mt-4 rounded-2xl border border-unknown-border bg-background px-4 py-2 text-sm font-semibold text-unknown [overflow-wrap:anywhere]">
          {t("card.earlierApplication", {
            company: card.earlier_application.company,
            title: card.earlier_application.title,
            status: card.earlier_application.status === "sent" ? t("applications.state.sent") : card.earlier_application.status,
          })}
          {card.earlier_application.count > 1 && t("card.earlierApplicationMore", { n: card.earlier_application.count })}
        </p>
      )}
      {card.quota && (
        <p className="mt-4 rounded-2xl border border-unknown-border bg-background px-4 py-2 text-sm font-semibold text-unknown [overflow-wrap:anywhere]">
          {quotaText(card.quota)}
        </p>
      )}
      {!compact && card.tags && (
        <ul className="mt-4 flex flex-wrap gap-2 text-sm">
          {TAG_ICONS.flatMap(([key, icon]) => {
            const tag = card.tags?.[key];
            if (!tag || SILENT.test(tag.text)) return [];
            const tone = FACT_TONES[tag.verdict];
            return [
              <li key={key} data-tag={key} className={`inline-flex items-center gap-1.5 rounded-pill border px-3 py-1 font-medium ${tone.chip}`}>
                <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="size-3.5 shrink-0">
                  {icon}
                </svg>
                {tag.text}
                <span className="sr-only">{t(tone.word)}</span>
              </li>,
            ];
          })}
        </ul>
      )}
      {!compact && (
        <p className="mt-4 text-sm text-muted">
          {card.source && (
            <span className="mr-1.5 inline-flex align-[-5px]">
              <ServiceLogo id={card.source} category="sites" name={sourceName(card.source)} size="sm" />
            </span>
          )}
          {card.source && <span>{t("card.seen", { source: sourceName(card.source) })}</span>}
          {card.source && " · "}
          <a href={card.url} target="_blank" rel="noreferrer" className="text-link underline hover:opacity-80">
            {t("card.original")}
          </a>
          {!card.full_text_read && " · "}
          {!card.full_text_read && <span>{t("card.fullTextNotRead")}</span>}
        </p>
      )}
    </header>
  );
}

/**
 * An offer as a compact row: the logo; the company and its Glassdoor rating, the title, then the source logo, the age
 * and the contract type; the score.
 */
export function OfferRow({ card, selected, onSelect }: { card: Card; selected: boolean; onSelect: () => void }) {
  const { lookup, formatAgo } = useSettings();
  const contract = card.contract_type && lookup(`contract.${card.contract_type}`);
  return (
    <button
      type="button"
      data-row-id={card.id}
      aria-current={selected ? "true" : undefined}
      onClick={onSelect}
      className={`flex min-h-11 w-full items-center gap-4 rounded-block p-4 text-left ${focus} ${
        selected ? "row-selected bg-selected" : "lift bg-surface hover:bg-raised"
      }`}
    >
      <Logo card={card} className="size-10 shrink-0 rounded-xl" />
      <span className="min-w-0 flex-1">
        <RowCompany company={card.company} glassdoor={card.glassdoor} />
        <span data-line className="mt-0.5 block font-semibold [overflow-wrap:anywhere]">
          {card.title}
        </span>
        <span data-line className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-muted">
            {card.source && (
              <ServiceLogo id={card.source} category="sites" name={serviceName(card.source, lookup)} size="sm" />
            )}
            <span>{formatAgo(card.seen_at)}</span>
          </span>
          {contract && (
            <span className="rounded-pill border border-border bg-background px-2.5 py-0.5 text-xs font-medium">
              {contract}
            </span>
          )}
        </span>
      </span>
      {card.score !== null && <ScoreRing score={card.score} small />}
    </button>
  );
}

const button = `min-h-13 flex-1 cursor-pointer rounded-pill px-6 font-semibold ${focus}`;

/** An offer's card without its decisions: the header, the read again line, pros and cons, then about and missions folded. */
export function CardBody({ card, onReread }: { card: Card; onReread: () => void }) {
  const { t, lookup } = useSettings();
  return (
    <>
      <Header card={card} />
      {(card.can_reread || card.rereading || card.reread_error) && (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          {card.can_reread && (
            <button type="button" onClick={onReread} className={`min-h-11 cursor-pointer rounded-pill border border-outline px-5 font-semibold text-link hover:bg-raised ${focus}`}>
              {t("card.reread")}
            </button>
          )}
          {card.rereading && <span role="status">{t("card.rereading")}</span>}
          {card.reread_error && <span role="alert" className="text-minus">{t("card.rereadError", { reason: serverMessage(card.reread_error, lookup) })}</span>}
        </div>
      )}
      <div className="flex flex-col gap-4">
        <Block
          title={
            <span className="text-plus">
              <span aria-hidden="true">{SIGN.plus}</span>
              {t("card.pros")}
            </span>
          }
          tone="glow-plus border-plus-border bg-plus-bg"
        >
          {card.pros && <Points points={card.pros.map((pro) => ({ ...pro, verdict: "+" as const }))} />}
        </Block>
        <Block
          title={
            <span className="text-minus">
              <span aria-hidden="true">{SIGN.minus}</span>
              {t("card.cons")}
            </span>
          }
          tone="glow-minus border-minus-border bg-minus-bg"
        >
          {card.cons && <Points points={card.cons} />}
        </Block>
      </div>
      {(card.about || card.mission) && (
        <details className="group">
          <summary
            className={`inline-flex min-h-11 cursor-pointer list-none items-center gap-2 rounded-pill border border-border px-4 font-semibold text-link hover:border-link [&::-webkit-details-marker]:hidden ${focus}`}
          >
            {t("card.readOffer")}
            <svg aria-hidden="true" viewBox="0 0 16 16" className="size-4 transition-transform group-open:rotate-180">
              <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </summary>
          <div className="mt-3 space-y-5.5">
          {card.about && (
            <div>
              <h3 className={label}>{t("card.about")}</h3>
              <p>{card.about}</p>
            </div>
          )}
          {card.mission && (
            <div>
              <h3 className={label}>{t("card.mission")}</h3>
              <ul className="list-disc space-y-1 pl-5">
                {card.mission.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>
          )}
          </div>
        </details>
      )}
    </>
  );
}

/**
 * An offer's decisions, and « Déjà postulé » as a decline in one click.
 * « Candidature express » accepts it and authorizes its send in advance (ADR 0012): not in the demo, which sends nothing.
 */
export function Decisions({
  card,
  accepted = card.state === "accepted",
  onInterested,
  onFastApply,
  onNotInterested,
  onLater,
  onAlreadyApplied,
}: {
  card: Card;
  accepted?: boolean;
  onInterested: () => void;
  onFastApply: () => void;
  onNotInterested: () => void;
  onLater: () => void;
  onAlreadyApplied: () => void;
}) {
  const { t } = useSettings();
  const demo = useDemo();
  return (
    <div className="flex flex-wrap gap-3">
      <button type="button" onClick={onNotInterested} className={`${button} border border-outline hover:bg-raised`}>
        {t("card.notInterested")}
      </button>
      <button type="button" onClick={onAlreadyApplied} className={`${button} border border-outline hover:bg-raised`}>
        {t("card.alreadyApplied")}
      </button>
      {card.state !== "later" && (
        <button type="button" onClick={onLater} className={`${button} bg-raised hover:bg-border`}>
          {t("card.later")}
        </button>
      )}
      {!accepted && !demo && (
        <button
          type="button"
          onClick={onFastApply}
          className={`${button} inline-flex items-center justify-center gap-2 border border-outline text-link hover:bg-raised`}
        >
          <FastApplyMark />
          {t("card.fastApply")}
        </button>
      )}
      {!accepted && (
        <button type="button" onClick={onInterested} className={`${button} blue-pill hover:brightness-90`}>
          {t("card.interested")}
        </button>
      )}
    </div>
  );
}
