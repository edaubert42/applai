import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, ROUND_KINDS, api, type Round } from "../api";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

const field = "min-h-11 w-full min-w-0 rounded-block border border-outline bg-raised px-4 py-2";

/** A UTC date as a datetime-local input holds it, in the browser's time zone, and back. */
function toLocal(iso: string | null): string {
  if (!iso) return "";
  const at = new Date(iso);
  return new Date(at.getTime() - at.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}
const toUtc = (local: string) => (local ? new Date(local).toISOString() : null);

/** The form of a round, to add (round: null) or to change: only the values typed are sent. A failed
 * save keeps them and says why; the board loads again either way. refused: nothing can be saved. */
export default function RoundForm({ id, round, refused, onClose, onChanged }: {
  id: number; round: Round | null; refused: boolean; onClose: () => void; onChanged: () => void;
}) {
  const { t } = useSettings();
  const [before] = useState(() => ({
    kind: round?.kind ?? ROUND_KINDS[0], starts_at: toLocal(round?.starts_at ?? null), ends_at: toLocal(round?.ends_at ?? null),
    person: round?.person ?? "", link: round?.link ?? "",
  }));
  const [typed, setTyped] = useState(before);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<"failed" | "unreachable" | "invalid" | "gone" | null>(null);
  const first = useRef<HTMLSelectElement>(null);
  useEffect(() => first.current?.focus(), []);
  const type = (values: Partial<typeof typed>) => setTyped((old) => ({ ...old, ...values }));
  const said = refused ? "refused" : failed;

  function save(event: FormEvent) {
    event.preventDefault();
    if (busy) return; // sent again while the call is on its way
    setBusy(true);
    setFailed(null);
    const values = {
      kind: typed.kind, starts_at: toUtc(typed.starts_at), ends_at: toUtc(typed.ends_at),
      person: typed.person.trim() || null, link: typed.link.trim() || null,
    };
    const changes = Object.fromEntries(Object.entries(values).filter(([key]) => typed[key as keyof typeof typed] !== before[key as keyof typeof before]));
    (round ? api.changeRound(id, round.id, changes) : api.addRound(id, { ...values, status: "planned" })).then(
      () => {
        onClose();
        onChanged();
      },
      (error: unknown) => {
        setBusy(false);
        const status = error instanceof ApiError ? error.status : null;
        // A 409: the application is refused, which the board loaded again says (refused). An add whose
        // answer was lost may be saved: tried again, it would be there twice; a change would not.
        setFailed(status === null && !round ? "unreachable" : status === 422 ? "invalid" : status === 404 ? "gone" : "failed");
        onChanged();
      },
    );
  }

  return (
    <form
      onSubmit={save}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.stopPropagation(); // closes the form, not the panel
        if (!busy) onClose();
      }}
      className="space-y-3 rounded-block border border-border p-4"
    >
      <h3 className="font-semibold">{round ? `${t("rounds.change")} · ${t(`rounds.kind.${round.kind}`)}` : t("rounds.add")}</h3>
      <label className="block space-y-1">
        <span className="text-sm text-muted">{t("rounds.field.kind")}</span>
        <select ref={first} value={typed.kind} onChange={(event) => type({ kind: event.target.value as Round["kind"] })} className={field}>
          {ROUND_KINDS.map((kind) => <option key={kind} value={kind}>{t(`rounds.kind.${kind}`)}</option>)}
        </select>
      </label>
      {([["starts_at", "datetime-local"], ["ends_at", "datetime-local"], ["person", "text"], ["link", "url"]] as const).map(([name, kind]) => (
        <label key={name} className="block space-y-1">
          <span className="text-sm text-muted">{t(`rounds.field.${name}`)}</span>
          <input
            type={kind} value={typed[name]} onChange={(event) => type({ [name]: event.target.value })} className={field}
            maxLength={name === "person" ? 200 : name === "link" ? 2000 : undefined}
          />
        </label>
      ))}
      {said && <p role="alert" className="text-sm text-minus">{t(`rounds.${said}`)}</p>}
      <div className="flex flex-wrap gap-3">
        <button type="submit" disabled={busy || refused} className={button}>{t("correct.save")}</button>
        <button type="button" disabled={busy} onClick={onClose} className={button}>{t("decline.cancel")}</button>
      </div>
    </form>
  );
}
