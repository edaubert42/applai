import { useEffect, useState } from "react";
import { api, type Control, type LevelRate } from "./api";
import { useSettings } from "./settings";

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
        <section aria-labelledby="insights-autonomy" className="space-y-3">
          <h2 id="insights-autonomy" className="text-xl font-semibold">{t("insights.autonomy")}</h2>
          <ul className="space-y-3">
            {control.levels.map((level) => (
              <LevelRow key={level.level} level={level} maxRate={control.max_rate} />
            ))}
          </ul>
        </section>
      )}
    </div>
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
      <div className="relative h-2 min-w-32 flex-1 rounded-pill bg-raised">
        <div aria-hidden="true" className={`h-full rounded-pill ${BAR[level.status]}`} style={{ width: `${Math.min(rate ?? 0, 100)}%` }} />
        <span role="img" aria-label={threshold} title={threshold} className="absolute -top-1 h-4 w-0.5 bg-text" style={{ left: `${maxRate}%` }} />
      </div>
      <p className="text-sm text-muted">{count}</p>
      <span className={`rounded-pill border px-3 py-1 text-sm font-medium ${PILL[level.status]}`}>{t(`insights.status.${level.status}`)}</span>
    </li>
  );
}
