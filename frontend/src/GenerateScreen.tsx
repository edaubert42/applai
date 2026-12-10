import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ApiError, api, type Row } from "./api";
import CvGenerate from "./CvGenerate";
import GenerateTexts from "./GenerateTexts";
import { useSettings } from "./settings";
import { button } from "./styles";

const field = "min-h-11 w-full rounded-block border border-outline bg-raised px-4 py-2";

/** The by-hand applications not sent nor dropped, newest first. */
function open(rows: Row[]): Row[] {
  return rows
    .filter((row) => row.by_hand_at !== null)
    .sort((a, b) => (b.by_hand_at ?? "").localeCompare(a.by_hand_at ?? "") || (b.id ?? 0) - (a.id ?? 0));
}

/**
 * The « Générer » tab: a CV made without an offer, the by-hand applications (applAI generates their
 * texts, the candidate applies themselves) with the field that adds one by its URL, and the page of
 * the one opened.
 */
export default function GenerateScreen() {
  const [opened, setOpened] = useState<Row | null>(null);
  if (opened) return <OfferPage row={opened} onBack={() => setOpened(null)} />;
  return (
    <div className="mx-auto max-w-215 space-y-7">
      <CvGenerate />
      <ByHandList onOpen={setOpened} />
    </div>
  );
}

function ByHandList({ onOpen }: { onOpen: (row: Row) => void }) {
  const { t } = useSettings();
  const [rows, setRows] = useState<Row[] | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(() => {
    api.applications().then(
      (board) => {
        setRows(open([...board.in_progress, ...board.waiting]));
        setFailed(false);
      },
      () => setFailed(true),
    );
  }, []);
  useEffect(load, [load]);

  return (
    <section className="space-y-3">
      <h2 className="text-xl font-semibold">{t("generate.list")}</h2>
      <AddByHand onAdded={load} />
      {failed && <p role="alert" className="text-sm text-minus">{t("generate.list_error")}</p>}
      {rows?.length === 0 && <p className="text-muted">{t("generate.empty")}</p>}
      {rows && rows.length > 0 && (
        <ul aria-label={t("generate.list")} className="space-y-2">
          {rows.map((row) => (
            <li key={row.id}>
              <button
                type="button"
                onClick={() => onOpen(row)}
                className="flex min-h-11 w-full cursor-pointer flex-wrap items-baseline gap-x-3 rounded-block border border-outline px-4 py-2 text-left hover:bg-raised focus-visible:outline-2 focus-visible:outline-link"
              >
                <span className="font-semibold [overflow-wrap:anywhere]">{row.title}</span>
                <span className="text-muted [overflow-wrap:anywhere]">{row.company}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/**
 * The URL field and « Ajouter ». When the page cannot be read (422) the offer's title, company and text
 * are asked, and « Ajouter » sends them. What was typed stays until the offer is added.
 */
function AddByHand({ onAdded }: { onAdded: () => void }) {
  const { t } = useSettings();
  const [url, setUrl] = useState("");
  const [pasting, setPasting] = useState(false);
  const [title, setTitle] = useState("");
  const [company, setCompany] = useState("");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  function add(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setProblem(null);
    const body = pasting
      ? { url: url.trim(), title: title.trim(), company: company.trim(), text: text.trim() }
      : { url: url.trim() };
    api.addByHand(body).then(
      () => {
        setUrl("");
        setTitle("");
        setCompany("");
        setText("");
        setPasting(false);
        setBusy(false);
        onAdded();
      },
      (error: unknown) => {
        const status = error instanceof ApiError ? error.status : null;
        const taken = status === 409 ? (error as ApiError).detail : undefined;
        const named = (taken as { taken?: { title: string; company: string } } | undefined)?.taken;
        if (status === 422 && !pasting) {
          setPasting(true);
          setProblem(t("generate.unreadable"));
        } else if (named) {
          setProblem(t("generate.taken", { title: named.title, company: named.company }));
        } else {
          setProblem(t("generate.error"));
        }
        setBusy(false);
      },
    );
  }

  return (
    <form onSubmit={add} className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <input
          type="url"
          required
          aria-label={t("generate.url")}
          placeholder={`${t("generate.url")} https://`}
          value={url}
          onChange={(event) => setUrl(event.target.value)}
          className="min-h-11 min-w-0 flex-1 basis-60 rounded-pill border border-outline bg-raised px-4"
        />
        <button type="submit" disabled={busy} className={button}>{t("generate.add")}</button>
      </div>
      {problem && <p role="alert" className="text-sm text-minus">{problem}</p>}
      {pasting && (
        <div className="space-y-3">
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("generate.title")}</span>
            <input required maxLength={300} value={title} onChange={(event) => setTitle(event.target.value)} className={field} />
          </label>
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("generate.company")}</span>
            <input required maxLength={200} value={company} onChange={(event) => setCompany(event.target.value)} className={field} />
          </label>
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("generate.text")}</span>
            <textarea required maxLength={100_000} rows={8} value={text} onChange={(event) => setText(event.target.value)} className={field} />
          </label>
        </div>
      )}
    </form>
  );
}

/** A by-hand application's page: its offer, the language of its texts, its CV, then its letter and answers. */
function OfferPage({ row, onBack }: { row: Row; onBack: () => void }) {
  const { t } = useSettings();
  const [lang, setLang] = useState<"fr" | "en">(row.language ?? "fr");

  return (
    <div className="mx-auto max-w-215 space-y-6">
      <button type="button" onClick={onBack} className={button}>
        {t("correct.back")}
      </button>
      <header className="space-y-1">
        <h2 className="text-xl font-semibold [overflow-wrap:anywhere]">{row.title}</h2>
        <p className="text-muted [overflow-wrap:anywhere]">{row.company}</p>
        <a href={row.url} target="_blank" rel="noreferrer" className={`${button} mt-2`}>
          {t("applications.offer")}
        </a>
      </header>
      <label className="block max-w-xs space-y-1">
        <span className="text-sm text-muted">{t("generate.language")}</span>
        <select value={lang} onChange={(event) => setLang(event.target.value as "fr" | "en")} className={field}>
          <option value="fr">{t("language.fr")}</option>
          <option value="en">{t("language.en")}</option>
        </select>
      </label>
      <CvGenerate title={row.cv_title ?? ""} chosenLang={lang} />
      {row.id !== null && <GenerateTexts applicationId={row.id} lang={lang} />}
    </div>
  );
}
