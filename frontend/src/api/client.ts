/** A request the API answered with an error status; a request that never got an answer throws what fetch throws. */
export class ApiError extends Error {
  constructor(
    method: string,
    path: string,
    readonly status: number,
    /** The error's `detail`, when the API sent one as JSON. */
    readonly detail?: unknown,
  ) {
    super(`${method} ${path}: ${status}`);
  }
}

export async function detailOf(response: Response): Promise<unknown> {
  try {
    return ((await response.json()) as { detail?: unknown }).detail;
  } catch {
    return undefined;
  }
}

export async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(method, path, response.status, await detailOf(response));
  return (await response.json()) as T;
}

/** A request whose answer has no body (204). */
export async function requestEmpty(method: string, path: string, body?: unknown): Promise<void> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(method, path, response.status, await detailOf(response));
}
