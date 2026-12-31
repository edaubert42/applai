import { useSettings } from "../shared/lib/settings";

/** « Clear », at the corner of a card under the pointer or the focus. */
export default function ClearButton({ onClick }: { onClick: () => void }) {
  const { t } = useSettings();
  return (
    <button
      type="button"
      aria-label={t("notices.clear")}
      title={t("notices.clear")}
      onClick={onClick}
      className="absolute -top-2 -left-2 size-6 cursor-pointer rounded-pill bg-border opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 focus-visible:outline-2 focus-visible:outline-link"
    >
      <svg aria-hidden="true" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2} strokeLinecap="round" className="mx-auto size-4">
        <path d="M6 6l12 12M18 6 6 18" />
      </svg>
    </button>
  );
}
