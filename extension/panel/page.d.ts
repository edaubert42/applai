// The types of panel/page.js, for the frontend's test of it.
export function markSlot(root: Document | null, index: number, mark: boolean, any?: boolean): boolean;
export function markSlot(root: Document | null, index: null, mark: boolean, any?: boolean): number | null;
export function markField(root: Document | null, label: string, mark: boolean): { value: string | null } | null;
export function seenFiles(root: Document | null, names: string[]): { seen: string[]; chooser: boolean };
