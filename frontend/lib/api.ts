/** Browser-side calls to /api/* (the Next route handler adds the login cookie as a bearer token). */

export class ApiError extends Error {
  constructor(
    public code: string,
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

/** Turn a non-2xx response into an ApiError with the backend's {"error": {code, message}} shape. */
export async function toApiError(res: Response): Promise<ApiError> {
  const body = (await res.json().catch(() => null)) as { error?: { code?: string; message?: string } } | null;
  return new ApiError(
    body?.error?.code ?? "INTERNAL_ERROR",
    body?.error?.message ?? "Something went wrong. Please try again.",
    res.status,
  );
}

/** A 401 means the session is gone: clear the cookie and go to the login page. */
export async function handleUnauthorized(): Promise<void> {
  await fetch("/session/logout", { method: "POST" }).catch(() => undefined);
  if (typeof window !== "undefined" && !window.location.pathname.startsWith("/login")) {
    // A full reload on purpose: drop all page state that belonged to the old session.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign(`/login?next=${encodeURIComponent(window.location.pathname)}`);
  }
}

/** Fetch JSON from /api{path}; throws ApiError on failure. */
export async function api<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, ...rest } = init;
  const res = await fetch(`/api${path}`, {
    ...rest,
    headers: { ...(json !== undefined ? { "content-type": "application/json" } : {}), ...rest.headers },
    body: json !== undefined ? JSON.stringify(json) : rest.body,
  });
  if (res.status === 401) {
    await handleUnauthorized();
    throw await toApiError(res);
  }
  if (!res.ok) throw await toApiError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** POST credentials to a /session/* route handler (it sets the httpOnly cookie). */
export async function session(path: "login" | "signup", body: unknown): Promise<void> {
  const res = await fetch(`/session/${path}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await toApiError(res);
}
