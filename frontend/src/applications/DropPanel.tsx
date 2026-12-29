import { useEffect, useRef, useState } from "react";
import { ApiError, DROP_REASONS, api, type DropReason } from "../api";
import DeclinePanel from "../shared/DeclinePanel";
import { useSettings } from "../shared/lib/settings";

/** The panel that asks why an application is dropped, and says so under it when the drop failed. */
export default function DropPanel({
  id,
  offerClosed,
  away,
  onEnd,
}: {
  id: number;
  offerClosed: boolean;
  away: boolean;
  /** The panel closes: dropped is true once the application moved, the board loads again. */
  onEnd: (dropped: boolean) => void;
}) {
  const { t } = useSettings();
  // A ref, not state: the panel's key listener may still hold the render from before the failure came back.
  const dropBusy = useRef(false);
  const [dropFailed, setDropFailed] = useState(false);

  // Off screen it closes, unless a drop is on its way: its failure has to show.
  useEffect(() => {
    if (away && !dropBusy.current) onEnd(false);
  }, [away]); // eslint-disable-line react-hooks/exhaustive-deps

  function drop(reasons: DropReason[], note: string) {
    if (dropBusy.current) return; // Enter pressed again while the drop is on its way
    dropBusy.current = true;
    setDropFailed(false);
    api.dropApplication(id, reasons, note || undefined).then(
      () => {
        dropBusy.current = false;
        onEnd(true);
      },
      (error: unknown) => {
        dropBusy.current = false;
        // 409: the application moved on meanwhile; the board shows where it stands.
        if (error instanceof ApiError && error.status === 409) onEnd(true);
        else setDropFailed(true);
      },
    );
  }

  return (
    <>
      <div className="basis-full">
        <DeclinePanel
          kind="drop"
          reasons={DROP_REASONS}
          initial={offerClosed ? ["offer_closed"] : undefined}
          onCancel={() => {
            setDropFailed(false);
            onEnd(false);
          }}
          onSave={drop}
        />
      </div>
      {dropFailed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {t("applications.drop_failed")}
        </p>
      )}
    </>
  );
}
