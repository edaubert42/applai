import { useRef, useState } from "react";
import { ARCHIVE_REASONS, ApiError, api, type ArchiveReason } from "../api";
import DeclinePanel from "../shared/DeclinePanel";
import { useSettings } from "../shared/lib/settings";

/** The panel that asks why a sent application is archived, none needed, and says so under it when it
 * failed. inProcess: it has an interview or an exchange. onEnd: it closes; moved, the board loads again. */
export default function ArchivePanel({ id, inProcess, onEnd }: {
  id: number; inProcess: boolean; onEnd: (moved: boolean) => void;
}) {
  const { t } = useSettings();
  // A ref, not state: the panel's key listener may still hold the render from before the failure came back.
  const busy = useRef(false);
  const [failed, setFailed] = useState(false);

  function archive(reasons: ArchiveReason[], note: string) {
    if (busy.current) return; // Enter pressed again while the call is on its way
    busy.current = true;
    setFailed(false);
    api.archive(id, reasons, note || undefined).then(
      () => onEnd(true),
      (error: unknown) => {
        busy.current = false;
        // 409: the application moved on meanwhile; the board shows where it stands.
        if (error instanceof ApiError && error.status === 409) onEnd(true);
        else setFailed(true);
      },
    );
  }

  return (
    <div className="basis-full space-y-4">
      <DeclinePanel
        kind={inProcess ? "archive" : "archive_sent"}
        reasons={ARCHIVE_REASONS}
        onCancel={() => {
          if (!busy.current) onEnd(false); // on its way: its failure has to show
        }}
        onSave={archive}
      />
      {failed && <p role="alert" className="text-sm text-minus">{t("applications.archive_failed")}</p>}
    </div>
  );
}
