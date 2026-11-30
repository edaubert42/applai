import { useEffect, useState } from "react";
import {
  api,
  type AnswerChange,
  type BenchResults,
  type Control,
  type DeclineReason,
  type LevelRate,
} from "./api";
import { modelName } from "./service-state";
import { useSettings, type MessageKey } from "./settings";

const PILL: Record<LevelRate["status"], string> = {
  autonomy: "border-plus-border bg-plus-bg text-plus",
  you_check: "border-unknown-border bg-unknown-bg text-unknown",
  not_enough: "border-border bg-raised text-muted",
};
const BAR: Record<LevelRate["status"], string> = {
  autonomy: "bg-plus",
  you_check: "bg-unknown",
  not_enough: "bg-muted",
};

/**
 * The Insights page: every number about the agents. Its autonomy section shows each level's correction rate over
 * its window, as GET /api/control counts it (ADR 0004), with a mark at the threshold. It only shows: no gate opens here.
 */
export default function InsightsScreen() {
  const { t } = useSettings();
  const [control, setControl] = useState<Control | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let current = true;
    api.control().then(
      (loaded) => current && setControl(loaded),
      () => current && setFailed(true),
    );
    return () => {
      current = false;
    };
  }, []);

  return (
    <div className="mx-auto max-w-215 space-y-7">
      {failed && <p role="alert" className="text-minus">{t("insights.error")}</p>}
      {control && (
        <>
          <section aria-labelledby="insights-autonomy" className="space-y-3">
            <h2 id="insights-autonomy" className="text-xl font-semibold">{t("insights.autonomy")}</h2>
            <ul className="space-y-3">
              {control.levels.map((level) => (
                <LevelRow key={level.level} level={level} maxRate={control.max_rate} />
              ))}
            </ul>
          </section>
          <WhySection declineReasons={control.decline_reasons} answerChanges={control.answer_changes} />
        </>
      )}
      <CostSection />
      <BenchSection />
    </div>
  );
}

function useLoaded<T>(load: () => Promise<T>): { data: T | null; failed: boolean } {
  const [data, setData] = useState<T | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let current = true;
    load().then(
      (loaded) => current && setData(loaded),
      () => current && setFailed(true),
    );
    return () => {
      current = false;
    };
  }, [load]);

  return { data, failed };
}

function formatMoney(
  t: (key: MessageKey, values?: Record<string, string | number>) => string,
  language: string,
  usd: number,
): string {
  const amount = usd.toLocaleString(language, { minimumFractionDigits: 2, maximumFractionDigits: 3 });
  return t("insights.costs.money", { amount });
}

function ThresholdBar({
  rate,
  threshold,
  barClass,
  thresholdLabel,
}: {
  rate: number;
  threshold: number;
  barClass: string;
  thresholdLabel: string;
}) {
  return (
    <div className="relative h-2 min-w-32 flex-1 rounded-pill bg-raised">
      <div aria-hidden="true" className={`h-full rounded-pill ${barClass}`} style={{ width: `${Math.min(rate, 100)}%` }} />
      <span role="img" aria-label={thresholdLabel} title={thresholdLabel} className="absolute -top-1 h-4 w-0.5 bg-text" style={{ left: `${threshold}%` }} />
    </div>
  );
}

/** Why the candidate corrects: most frequent offer-decline reasons and edited-answer word changes. */
function WhySection({ declineReasons, answerChanges }: {
  declineReasons: DeclineReason[];
  answerChanges: AnswerChange[];
}) {
  const { t, lookup } = useSettings();
  return (
    <section aria-labelledby="insights-why" className="space-y-3">
      <h2 id="insights-why" className="text-xl font-semibold">{t("insights.why")}</h2>
      <div className="space-y-3 rounded-block border border-border bg-surface px-5 py-4">
        <h3 className="text-[17px] font-semibold">{t("insights.why.declines")}</h3>
        {declineReasons.length === 0 ? (
          <p className="text-sm text-muted">{t("insights.why.declines.none")}</p>
        ) : (
          <ul className="flex flex-wrap gap-2">
            {declineReasons.map((item) => (
              <li key={item.reason} className="rounded-pill border border-border bg-raised px-3 py-1 text-sm">
                {t("insights.why.reason_count", {
                  reason: lookup(`reason.${item.reason}`) ?? item.reason,
                  count: item.count,
                })}
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="space-y-3 rounded-block border border-border bg-surface px-5 py-4">
        <h3 className="text-[17px] font-semibold">{t("insights.why.changes")}</h3>
        {answerChanges.length === 0 ? (
          <p className="text-sm text-muted">{t("insights.why.changes.none")}</p>
        ) : (
          <ul className="divide-y divide-border">
            {answerChanges.map((change) => (
              <li
                key={`${change.before}\u0000${change.after ?? ""}`}
                className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-2 first:pt-0 last:pb-0"
              >
                <p className="min-w-0 [overflow-wrap:anywhere]">
                  <span className="text-muted">{t("insights.why.before", { text: change.before })}</span>
                  {change.after !== null ? (
                    <span>{t("insights.why.after", { text: change.after })}</span>
                  ) : (
                    <span className="text-muted">{t("insights.why.removed")}</span>
                  )}
                </p>
                <span className="shrink-0 text-sm text-muted">{change.count}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

/** The Cost section: what the agents cost since the start, as GET /api/costs counts it. */
function CostSection() {
  const { t, lookup, language } = useSettings();
  const { data: costs, failed } = useLoaded(api.costs);

  const number = (value: number, digits: { minimumFractionDigits?: number; maximumFractionDigits: number }) =>
    value.toLocaleString(language, digits);
  const money = (usd: number) => formatMoney(t, language, usd);

  if (failed) return <p role="alert" className="text-minus">{t("insights.costs.error")}</p>;
  if (!costs) return null;
  const stats: [string, string | number][] = [
    ["insights.costs.offers_read", costs.offers_read],
    ["insights.costs.prepared", costs.applications_prepared],
    ["insights.costs.sent", costs.applications_sent],
    ["insights.costs.total", money(costs.total_cost_usd)],
    ["insights.costs.per_application", money(costs.cost_per_application_prepared)],
  ];
  const rewrites = new Intl.PluralRules(language).select(costs.rewrites_per_application_prepared) === "one" ? "one" : "other";
  const biggest = costs.agents[0]?.cost_usd ?? 0;

  return (
    <section aria-labelledby="insights-costs" className="space-y-3">
      <h2 id="insights-costs" className="text-xl font-semibold">{t("insights.costs")}</h2>
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        {stats.map(([key, value]) => (
          <div key={key} className="rounded-block border border-border bg-surface px-5 py-4">
            <dt className="text-sm text-muted">{t(key as MessageKey)}</dt>
            <dd className="text-xl font-semibold">{value}</dd>
          </div>
        ))}
      </dl>
      <p className="text-sm text-muted">
        {t(rewrites === "one" ? "insights.costs.rewrites.one" : "insights.costs.rewrites.other", {
          rate: number(costs.rewrites_per_application_prepared, { maximumFractionDigits: 1 }),
          cost: money(costs.rewrite_cost_per_application_prepared),
        })}
      </p>
      {costs.agents.length > 0 && (
        <ul className="space-y-3">
          {costs.agents.map((row) => (
            <li key={`${row.agent}/${row.model}`} className="flex flex-wrap items-center gap-x-5 gap-y-3 rounded-block border border-border bg-surface px-5 py-4">
              <div className="w-44">
                <h3 className="text-[17px] font-semibold">{lookup(`trace.agent.${row.agent}`) ?? row.agent}</h3>
                <p className="text-sm text-muted">{modelName(row.model)}</p>
              </div>
              <div aria-hidden="true" className="h-2 min-w-32 flex-1 rounded-pill bg-raised">
                <div className="h-full rounded-pill bg-primary" style={{ width: `${biggest > 0 ? (row.cost_usd / biggest) * 100 : 0}%` }} />
              </div>
              <p className="text-sm">{money(row.cost_usd)}</p>
              {row.agent === "triage" && (
                <p className="text-sm text-muted">{t("insights.costs.per_offer_read", { cost: money(costs.triage_cost_per_offer_read) })}</p>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function LevelRow({ level, maxRate }: { level: LevelRate; maxRate: number }) {
  const { t } = useSettings();
  const id = `insights-level-${level.level}`;
  const rate = level.rate === null ? null : Math.round(level.rate);
  const count =
    rate === null
      ? t("insights.count.none")
      : t(level.labels === 1 ? "insights.count.one" : "insights.count.other", { rate, n: level.labels });
  const threshold = t("insights.threshold", { rate: maxRate });

  return (
    <li aria-labelledby={id} className="flex flex-wrap items-center gap-x-5 gap-y-3 rounded-block border border-border bg-surface px-5 py-4">
      <h3 id={id} className="w-44 text-[17px] font-semibold">{t(`insights.level.${level.level}`)}</h3>
      <ThresholdBar rate={rate ?? 0} threshold={maxRate} barClass={BAR[level.status]} thresholdLabel={threshold} />
      <p className="text-sm text-muted">{count}</p>
      <span className={`rounded-pill border px-3 py-1 text-sm font-medium ${PILL[level.status]}`}>{t(`insights.status.${level.status}`)}</span>
    </li>
  );
}

/** The Bench section: Triage recall, precision and cost per offer from bench/results/triage.json. */
function BenchSection() {
  const { t, language } = useSettings();
  const { data: bench, failed } = useLoaded<BenchResults>(api.bench);

  if (failed) return <p role="alert" className="text-minus">{t("insights.bench.error")}</p>;
  if (!bench) return null;
  const thresholdPct = Math.round(bench.recall_threshold * 100);
  const thresholdLabel = t("insights.threshold", { rate: thresholdPct });

  return (
    <section aria-labelledby="insights-bench" className="space-y-3">
      <h2 id="insights-bench" className="text-xl font-semibold">{t("insights.bench")}</h2>
      {bench.triage.length === 0 ? (
        <p className="text-sm text-muted">{t("insights.bench.empty")}</p>
      ) : (
        <ul className="space-y-3">
          {bench.triage.map((entry) => {
            const recallPct = Math.round(entry.recall * 100);
            const passed = entry.recall >= bench.recall_threshold;
            const casesKey = new Intl.PluralRules(language).select(entry.cases) === "one"
              ? "insights.bench.cases.one"
              : "insights.bench.cases.other";
            const precision = entry.precision === null
              ? t("insights.bench.precision_none")
              : t("insights.bench.precision", { rate: Math.round(entry.precision * 100) });
            return (
              <li key={entry.model} className="flex flex-wrap items-center gap-x-5 gap-y-3 rounded-block border border-border bg-surface px-5 py-4">
                <div className="w-44">
                  <h3 className="text-[17px] font-semibold">{modelName(entry.model)}</h3>
                  <p className="text-sm text-muted">{t(casesKey, { n: entry.cases, date: entry.date })}</p>
                </div>
                <ThresholdBar rate={recallPct} threshold={thresholdPct} barClass={passed ? "bg-plus" : "bg-minus"} thresholdLabel={thresholdLabel} />
                <p className={`text-sm font-medium ${passed ? "text-plus" : "text-minus"}`}>{t("insights.bench.recall", { rate: recallPct })}</p>
                <p className="text-sm text-muted">{precision}</p>
                <p className="text-sm">{t("insights.bench.per_offer", { cost: formatMoney(t, language, entry.cost_per_offer_usd) })}</p>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
