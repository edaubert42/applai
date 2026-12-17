import { useState } from "react";
import { ApiError, api } from "../api";
import { type MessageKey, useSettings } from "./lib/settings";
import { button } from "./lib/styles";

/** « Refus » on a sent application, « Annuler le refus » on a refused one: one click and no confirmation,
 * as the undo is the safety. onDone runs once the server answered, a 409 too (it had moved meanwhile).
 * label replaces « Refus » (« Confirmer » of a probable refusal). */
export default function RefusalButton({
  id,
  refused,
  onDone,
  label = "applications.refuse",
}: {
  id: number;
  refused: boolean;
  onDone: () => void;
  label?: MessageKey;
}) {
  const { t } = useSettings();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  function click() {
    if (busy) return; // clicked again while the call is on its way
    setBusy(true);
    setFailed(false);
    (refused ? api.undoRefusal(id) : api.refuse(id)).then(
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
      <button type="button" disabled={busy} onClick={click} className={button}>
        {t(refused ? "applications.refuse_undo" : label)}
      </button>
      {failed && <p role="alert" className="basis-full text-sm text-minus">{t("applications.refuse_failed")}</p>}
    </>
  );
}
