// The types of pages.js, for the frontend's test of it.
export function turnPage(click?: boolean, root?: Document): "final" | "next" | "none";
export function clickApply(root?: Document): "clicked" | "none";
export function signInShown(root?: Document): boolean;
export function workdayStep(root?: Document): number | null;
