// The types of panel.js, for the frontend's test of it.
export function openPanel(view: HTMLElement): Promise<void>;
export function markSlot(root: Document | null, index: number, mark: boolean): boolean;
export function markField(root: Document | null, label: string, mark: boolean): { value: string | null } | null;
