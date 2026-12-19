// The types of code_fill.js, for the frontend's test of the panel's « Joindre ici ».
export function attachFile(
  applicationId: number, tabId: number, slot: string, index: number, label: string, fetch?: unknown,
  browser?: unknown, known?: { tabs: unknown },
): Promise<"attached" | "refused" | "file_not_served" | "not_held">;
