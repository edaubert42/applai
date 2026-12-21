import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { button } from "../shared/lib/styles";

const MENU_MIN_SPACE = 260;

/** The « ⋯ » menu of a card: its items are the children; a click outside, or on an item, closes it. */
export default function MoreMenu({ label, children }: { label: string; children: ReactNode }) {
  // A click outside closes it, as a native <details> does not.
  const menu = useRef<HTMLDetailsElement>(null);
  const [upward, setUpward] = useState(false);
  function placeMenu() {
    const rect = menu.current?.getBoundingClientRect();
    if (!rect) return;
    setUpward(window.innerHeight - rect.bottom < MENU_MIN_SPACE);
  }
  // A layout effect: the listener is there as soon as the row is, not after a deferred paint.
  useLayoutEffect(() => {
    const close = (event: MouseEvent) => {
      if (!menu.current?.contains(event.target as Node)) menu.current?.removeAttribute("open");
    };
    document.addEventListener("click", close);
    return () => document.removeEventListener("click", close);
  }, []);

  return (
    <details ref={menu} onToggle={() => menu.current?.open && placeMenu()} className="relative ml-auto">
      <summary aria-label={label} onClick={() => !menu.current?.open && placeMenu()} className={`${button} list-none`}>
        <svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor" className="size-5">
          <circle cx="5" cy="12" r="2" />
          <circle cx="12" cy="12" r="2" />
          <circle cx="19" cy="12" r="2" />
        </svg>
      </summary>
      {/* An action chosen closes the menu. z-20: above the stepper dots (z-10) of the card below. */}
      <div
        onClick={() => menu.current?.removeAttribute("open")}
        className={`absolute right-0 z-20 ${upward ? "bottom-full mb-2" : "mt-2"} flex w-max flex-col gap-2 rounded-block border border-outline bg-surface p-2 shadow-lg`}
      >
        {children}
      </div>
    </details>
  );
}
