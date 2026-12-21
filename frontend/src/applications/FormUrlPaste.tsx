import { useState, type FormEvent } from "react";
import { ApiError, api } from "../api";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

/** The box to paste a form's URL, and the line saying why the last paste failed, shown even once the box is closed. */
export default function FormUrlPaste({
  id,
  open,
  onSaved,
  onStale,
}: {
  id: number;
  /** Whether the box shows; the failure line stays: a 409 moves the row past capture and still says why. */
  open: boolean;
  onSaved: (formUrl: string) => void;
  /** The row moved on meanwhile: the board loads again. */
  onStale: () => void;
}) {
  const { t } = useSettings();
  const [pasted, setPasted] = useState("");
  // What the last paste failed on: the end of its message's key.
  const [failed, setFailed] = useState<"failed" | "past" | "unreachable" | "error" | null>(null);

  function paste(event: FormEvent) {
    event.preventDefault();
    setFailed(null);
    api.pasteFormUrl(id, pasted.trim()).then(
      (saved) => onSaved(saved.form_url),
      (error: unknown) => {
        const status = error instanceof ApiError ? error.status : null;
        if (status === 409) onStale(); // the row moved on: show where it stands
        setFailed(
          status === null
            ? "unreachable" // fetch rejected: no answer
            : status === 409
              ? "past"
              : status === 422
                ? "failed" // the scheme
                : "error",
        );
      },
    );
  }

  return (
    <>
      {open && (
        <form onSubmit={paste} className="flex basis-full flex-wrap items-center gap-3">
          <input
            type="url"
            required
            aria-label={t("applications.form_url.label")}
            placeholder="https://"
            value={pasted}
            onChange={(event) => setPasted(event.target.value)}
            className="min-h-11 min-w-0 flex-1 basis-60 rounded-pill border border-outline bg-raised px-4"
          />
          <button type="submit" className={button}>
            {t("applications.form_url.save")}
          </button>
        </form>
      )}
      {failed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {t(`applications.form_url.${failed}`)}
        </p>
      )}
    </>
  );
}
