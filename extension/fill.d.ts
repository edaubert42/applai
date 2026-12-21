// The types of fill.js, for the frontend's test of it.
export type FillAction = { field: number; label: string; kind: "fill" | "choose" | "attach"; value: string | string[]; dial?: number | null; alternatives?: string[][] | null };
export type FillFile = { name: string; type: string; base64: string }; // base64: the file's bytes
export type Filled = { field: number; result: "held" | "option_missing" | "not_held" };
export function fillFields(root: Document | null, actions: FillAction[], files?: Record<string, FillFile>): Promise<Filled[]>;
