import { useEffect, useState } from "react";
import { ApiError, api, type CvParams, type ReviewProblem } from "../api";
import CheckProblems from "./CheckProblems";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

/** The titles the field suggests; it accepts any other text. */
const TITLES = [
  "AI Engineer",
  "Ingénieur IA",
  "Forward Deployed Engineer",
  "Développeur IA",
  "AI Software Engineer",
  "Agentic Engineer",
  "Applied AI Engineer",
  "Software Engineer",
  "AI Native Software Engineer",
  "Junior AI Engineer",
  "Junior Developer",
  "Junior Software Engineer",
];

const CONTRACTS: CvParams["contract"][] = ["permanent", "internship", "apprenticeship"];

/**
 * The « Générer un CV » block of Générer: a CV made from a title, a contract, a language and a
 * photo choice, and downloaded. Nothing is stored; a click that fails says so, and the next click
 * renders again. On an offer's page, title is its CV title and chosenLang the page's language
 * choice, which replaces the block's own; the block tells onChoice its choice, downloads the
 * application's CV (the one checked while the choice is unchanged) and shows the check's problems.
 */
export default function CvGenerate({ title: initialTitle = "", chosenLang, applicationId, onChoice, problems = [] }: {
  title?: string;
  chosenLang?: CvParams["lang"];
  applicationId?: number;
  onChoice?: (choice: CvParams) => void;
  problems?: ReviewProblem[];
}) {
  const { t } = useSettings();
  const [title, setTitle] = useState(initialTitle);
  const [contract, setContract] = useState<CvParams["contract"]>("permanent");
  const [ownLang, setLang] = useState<CvParams["lang"]>("fr");
  const lang = chosenLang ?? ownLang;
  const [photo, setPhoto] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => onChoice?.({ title: title.trim(), contract, lang, photo }), [onChoice, title, contract, lang, photo]);

  function download() {
    if (busy || !title.trim()) return;
    setBusy(true);
    setError(null);
    api.generateCv({ title: title.trim(), contract, lang, photo }, applicationId).then(
      ({ blob, name }) => {
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = name;
        link.click();
        URL.revokeObjectURL(url);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(failure instanceof ApiError && failure.status === 422 ? t("settings.cv.title_refused") : t("settings.cv.error"));
        setBusy(false);
      },
    );
  }

  const field = "min-h-11 w-full rounded-block border border-outline bg-raised px-4 py-2";
  // Not a named region: the regions of this page are the services' categories.
  return (
    <section className="space-y-3">
      <h2 className="text-xl font-semibold">{t("settings.cv")}</h2>
      {error && <p role="alert" className="text-sm text-minus">{error}</p>}
      <form onSubmit={(e) => { e.preventDefault(); download(); }} className="space-y-3">
        <label className="block space-y-1">
          <span className="text-sm text-muted">{t("settings.cv.title")}</span>
          <input list="cv-titles" value={title} onChange={(e) => setTitle(e.target.value)} className={field} />
          <datalist id="cv-titles">
            {TITLES.map((suggested) => <option key={suggested} value={suggested} />)}
          </datalist>
        </label>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("settings.cv.contract")}</span>
            <select value={contract} onChange={(e) => setContract(e.target.value as CvParams["contract"])} className={field}>
              {CONTRACTS.map((value) => <option key={value} value={value}>{t(`settings.cv.contract.${value}`)}</option>)}
            </select>
          </label>
          {chosenLang === undefined && (
            <label className="block space-y-1">
              <span className="text-sm text-muted">{t("settings.cv.lang")}</span>
              <select value={ownLang} onChange={(e) => setLang(e.target.value as CvParams["lang"])} className={field}>
                <option value="fr">{t("language.fr")}</option>
                <option value="en">{t("language.en")}</option>
              </select>
            </label>
          )}
        </div>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={photo} onChange={(e) => setPhoto(e.target.checked)} className="size-5" />
          <span>{t("settings.cv.photo")}</span>
        </label>
        <button type="submit" disabled={busy || !title.trim()} className={button}>{t("settings.cv.download")}</button>
        <CheckProblems problems={problems} />
      </form>
    </section>
  );
}
