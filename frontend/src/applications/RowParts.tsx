import type { Row } from "../api";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

/** The links every row has behind « ⋯ »: the offer, the form when there is a URL to show, the Trace. */
export function RowLinks({ row, formUrl, onTrace }: { row: Row; formUrl: string | null; onTrace: (row: Row) => void }) {
  const { t } = useSettings();
  return (
    <>
      <a href={row.url} target="_blank" rel="noreferrer" className={button}>
        {t("applications.offer")}
      </a>
      {formUrl && (
        <a href={formUrl} target="_blank" rel="noopener noreferrer" className={button}>
          {t("applications.form")}
        </a>
      )}
      {row.id !== null && (
        <button type="button" onClick={() => onTrace(row)} className={button}>
          {t("trace.open")}
        </button>
      )}
    </>
  );
}

export function DuplicateLine({ row }: { row: Row }) {
  const { t } = useSettings();
  return (
    row.duplicate_of && (
      <p className="basis-full text-sm text-muted">
        {t("applications.duplicate_of", { title: row.duplicate_of.title, company: row.duplicate_of.company })}
      </p>
    )
  );
}
