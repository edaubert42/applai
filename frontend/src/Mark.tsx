/** The ApplAI mark: the favicon's ticked briefcase in a rounded square. */
export default function Mark({ className = "size-8" }: { className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 64 64" className={className}>
      <rect width="64" height="64" rx="15" className="fill-primary" />
      <path d="M25 21V17q0-3.5 3.5-3.5h7Q39 13.5 39 17v4" fill="none" strokeWidth="4.5" className="stroke-on-primary" />
      <rect x="11" y="21" width="42" height="30" rx="6" className="fill-on-primary" />
      <path
        d="M24 36l5.5 5.5L40 31"
        fill="none"
        strokeWidth="5"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="stroke-primary"
      />
    </svg>
  );
}
