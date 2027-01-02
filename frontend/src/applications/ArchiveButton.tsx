import { api } from "../api";
import OneClickButton from "../shared/OneClickButton";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

/** « Archiver » on a sent application, which opens the panel that asks why and leaves while it is open;
 * on an archived one, the undo in one click. */
export default function ArchiveButton({ id, archived, open, onOpen, onDone }: {
  id: number; archived: boolean; open: boolean; onOpen: () => void; onDone: () => void;
}) {
  const { t } = useSettings();
  if (archived) {
    return <OneClickButton call={() => api.undoArchive(id)} label="applications.archive_undo" failure="applications.archive_undo_failed" onDone={onDone} />;
  }
  return !open && <button type="button" onClick={onOpen} className={button}>{t("applications.archive")}</button>;
}
