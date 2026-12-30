import { useState } from "react";
import { ApiError } from "../api";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

/** The application, in progress or sent, whose form a rescue's 409 says the dropped one has. */
type Kept = { title: string; company: string; sent: boolean };

/** A question before an action that cannot be taken back, with its Confirm and Cancel, and its failure under it. */
export default function ConfirmPanel({
  kind,
  call,
  onDone,
  onCancel,
}: {
  kind: "sent_outside" | "rescue" | "read_again" | "delete_round";
  call: () => Promise<unknown>;
  /** The call succeeded, or answered 409: the application moved on meanwhile, the board shows where it stands.
   * A 409 that names an application with the same form is said here instead. */
  onDone: () => void;
  onCancel: () => void;
}) {
  const { t } = useSettings();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);

  function confirm() {
    if (busy) return; // clicked again while the call is on its way
    setBusy(true);
    setFailed(null);
    call().then(
      () => {
        setBusy(false);
        onDone();
      },
      (error: unknown) => {
        setBusy(false);
        const refused = error instanceof ApiError && error.status === 409;
        const kept = refused ? (error.detail as { duplicate?: Kept } | undefined)?.duplicate : undefined;
        if (kept) setFailed(t(kept.sent ? "applications.rescue.duplicate_sent" : "applications.rescue.duplicate_open", { title: kept.title, company: kept.company }));
        else if (refused) onDone();
        else setFailed(t(`applications.${kind}.failed`));
      },
    );
  }

  return (
    <>
      <div className="flex basis-full flex-wrap items-center gap-3">
        <p className="basis-full">{t(`applications.${kind}.question`)}</p>
        <button type="button" disabled={busy} onClick={confirm} className={button}>
          {t(`applications.${kind}.confirm`)}
        </button>
        <button type="button" onClick={onCancel} className={button}>
          {t("decline.cancel")}
        </button>
      </div>
      {failed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {failed}
        </p>
      )}
    </>
  );
}
