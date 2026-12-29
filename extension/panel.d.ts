// The types of panel.js, for the frontend's test of it.
export function openPanel(view: HTMLElement, given?: { tabId: number; selection: string } | null): Promise<void>;
export function onLocks(view: HTMLElement): (changes: Record<string, { oldValue?: unknown; newValue?: unknown }>, area: string) => Promise<void>;
export function onSend(view: HTMLElement): (changes: Record<string, { oldValue?: unknown; newValue?: unknown }>, area: string) => Promise<void>;
export function onKept(view: HTMLElement): (changes: Record<string, { oldValue?: unknown; newValue?: unknown }>, area: string) => Promise<void>;
export function onMoved(view: HTMLElement): (tabId: number, change: { url?: string }) => Promise<void>;
export function onAsk(view: HTMLElement): (changes: Record<string, { newValue?: unknown }>, area: string) => Promise<void>;
