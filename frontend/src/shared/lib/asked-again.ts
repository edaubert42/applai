import { useEffect, useState } from "react";

const AGAIN_MS = 60_000;

/** A count that grows at each return of the window's focus, and each minute the page shows: what to ask applAI again on. */
export function useAskedAgain(): number {
  const [asks, setAsks] = useState(0);
  useEffect(() => {
    const ask = () => setAsks((count) => count + 1);
    window.addEventListener("focus", ask);
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") ask();
    }, AGAIN_MS);
    return () => {
      window.removeEventListener("focus", ask);
      clearInterval(timer);
    };
  }, []);
  return asks;
}
