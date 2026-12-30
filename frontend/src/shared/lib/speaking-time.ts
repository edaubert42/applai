import { useSettings } from "./settings";

const WORDS_PER_SECOND = 2; // 120 words a minute, an unhurried answer
const STEP = 5; // seconds: it is an estimate

/** About how many seconds a text takes to say, from its number of words; null without a word. */
export function speakingSeconds(text: string): number | null {
  // A sign between spaces (« : », « ? ») is no word.
  const words = text.split(/\s+/).filter((part) => /[\p{L}\p{N}]/u.test(part)).length;
  return words === 0 ? null : Math.max(STEP, Math.round(words / WORDS_PER_SECOND / STEP) * STEP);
}

/** The same in words, like « 15 secondes environ à l’oral ». */
export function useSpeakingTime(): (text: string) => string | null {
  const { t } = useSettings();
  return (text) => {
    const seconds = speakingSeconds(text);
    if (seconds === null) return null;
    const [m, s] = [Math.floor(seconds / 60), seconds % 60];
    return t(m === 0 ? "training.time.seconds" : s === 0 ? "training.time.minutes" : "training.time.both", { m, s });
  };
}
