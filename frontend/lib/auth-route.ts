import "server-only";
import { cookies } from "next/headers";
import { BACKEND_URL, SESSION_COOKIE, SESSION_COOKIE_OPTIONS } from "./server";

/** Send credentials to a backend auth endpoint; on success keep the token in the httpOnly cookie only. */
export async function authenticate(request: Request, backendPath: string): Promise<Response> {
  let upstream: Response;
  try {
    upstream = await fetch(new URL(backendPath, BACKEND_URL), {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: await request.text(),
      cache: "no-store",
    });
  } catch {
    return Response.json(
      { error: { code: "INTERNAL_ERROR", message: "The Twiggy server is not reachable right now. Please try again." } },
      { status: 502 },
    );
  }
  const body: unknown = await upstream.json().catch(() => null);
  if (!upstream.ok) {
    return Response.json(body ?? { error: { code: "INTERNAL_ERROR", message: "Something went wrong." } }, {
      status: upstream.status,
    });
  }
  const token = (body as { token?: string } | null)?.token;
  if (!token) {
    return Response.json({ error: { code: "INTERNAL_ERROR", message: "Something went wrong." } }, { status: 502 });
  }
  (await cookies()).set(SESSION_COOKIE, token, SESSION_COOKIE_OPTIONS);
  return Response.json({ ok: true }); // the token itself never reaches page JavaScript
}
