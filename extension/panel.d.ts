// The types of panel.js, for the frontend's test of it.
export function openPanel(view: HTMLElement): Promise<void>;
export function markField(root: Document | null, label: string, mark: boolean): { value: string | null } | null;
