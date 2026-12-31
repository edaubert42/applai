import { createContext, useContext, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError } from "../api";
import { type MessageKey, useSettings } from "./lib/settings";
import { button } from "./lib/styles";

/** Where the failure line shows, when the button's own place hides it (a closed menu); else under it. */
export const FailureSlot = createContext<HTMLElement | null>(null);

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
  const [clicked, setClicked] = useState(label);
  const slot = useContext(FailureSlot);
  // The application changed elsewhere since the click: its failure, even one that comes late, no longer holds.
  if (failed && clicked !== label) setFailed(false);

  function click() {
    if (busy) return; // clicked again while the call is on its way
    setBusy(true);
    setFailed(false);
    setClicked(label);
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

  const line = failed && <p role="alert" className="basis-full text-sm text-minus">{t(failure)}</p>;

  return (
    <>
      <button type="button" disabled={busy} onClick={click} className={button}>
        {t(label)}
      </button>
      {line && slot ? createPortal(line, slot) : line}
    </>
  );
}
