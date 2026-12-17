import type { Row } from "../api";
import RefusalButton from "../shared/RefusalButton";
import { useSettings } from "../shared/lib/settings";

/** A refusal the watch read in a mail: « Refus reçu le … » with its quote on a refused row; « Refus probable »
 * with its quote and « Confirmer » (the candidate's refusal) on a sent one. Nothing without a quote. */
export default function RefusalNote({ row, onDone }: { row: Row; onDone: () => void }) {
  const { t, language } = useSettings();
  const quote = row.refusal_quote;
  if (row.id === null || quote === null) return null;
  if (row.state === "refused") {
    const at = row.refusal_received_at;
    const day = at ? new Date(at).toLocaleDateString(language, { day: "numeric", month: "short" }) : "";
    return (
      <p role="note" className="basis-full text-sm text-muted">
        {t("applications.refusal.received", { day, quote })}
      </p>
    );
  }
  if (row.state !== "sent") return null;
  return (
    <div role="note" className="flex basis-full flex-wrap items-center gap-3 text-sm">
      <p className="text-unknown">{t("applications.refusal.probable", { quote })}</p>
      <RefusalButton id={row.id} refused={false} onDone={onDone} label="applications.refusal.confirm" />
    </div>
  );
}
