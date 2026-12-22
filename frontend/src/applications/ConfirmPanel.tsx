import { useState } from "react";
import { ApiError } from "../api";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

/** A question before an action that cannot be taken back, with its Confirm and Cancel, and its failure under it. */
export default function ConfirmPanel({
  kind,
  call,
  onDone,
  onCancel,
}: {
  kind: "sent_outside" | "rescue" | "read_again";
  call: () => Promise<unknown>;
  /** The call succeeded, or answered 409: the application moved on meanwhile, the board shows where it stands. */
  onDone: () => void;
  onCancel: () => void;
}) {
  const { t } = useSettings();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  function confirm() {
    if (busy) return; // clicked again while the call is on its way
    setBusy(true);
    setFailed(false);
    call().then(
      () => {
        setBusy(false);
        onDone();
      },
      (error: unknown) => {
        setBusy(false);
        if (error instanceof ApiError && error.status === 409) onDone();
        else setFailed(true);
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
          {t(`applications.${kind}.failed`)}
        </p>
      )}
    </>
  );
}
