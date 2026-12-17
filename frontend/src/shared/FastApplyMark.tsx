/** The mark of fast apply (« Candidature express », ADR 0012): a lightning bolt, in the text's colour. */
export default function FastApplyMark({ className = "size-4" }: { className?: string }) {
  return (
    <svg data-icon="lightning" aria-hidden="true" viewBox="0 0 24 24" fill="currentColor" className={`${className} shrink-0`}>
      <path d="M13.5 2 4 13.5h6.5L9.5 22 20 9.5h-6.5L13.5 2Z" />
    </svg>
  );
}
