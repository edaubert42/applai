import { useState } from "react";
import { ApiError } from "../api";
import { type MessageKey, useSettings } from "./lib/settings";
import { button } from "./lib/styles";

/** A call in one click with no confirmation. onDone runs once the server answered, a 409 too (the
 * application had moved meanwhile); any other failure shows the failure line. */
export default function OneClickButton({
  call,
  label,
  failure,
  onDone,
}: {
  call: () => Promise<unknown>;
  label: MessageKey;
  failure: MessageKey;
  onDone: () => void;
}) {
  const { t } = useSettings();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  // A new label means the application changed elsewhere: the failure no longer holds.
  const [shownLabel, setShownLabel] = useState(label);
  if (shownLabel !== label) {
    setShownLabel(label);
    setFailed(false);
  }

  function click() {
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
      <button type="button" disabled={busy} onClick={click} className={button}>
        {t(label)}
      </button>
      {failed && <p role="alert" className="basis-full text-sm text-minus">{t(failure)}</p>}
    </>
  );
}
