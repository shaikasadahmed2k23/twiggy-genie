import { cookies } from "next/headers";
import type { NextRequest } from "next/server";
import { BACKEND_URL, SESSION_COOKIE } from "@/lib/server";

// Genie turns take 15-25 s and order tracking streams for minutes: allow long-running streams.
export const maxDuration = 300;
export const dynamic = "force-dynamic";

/** Request headers worth passing to the backend (never the browser's cookies). */
// x-forwarded-for: Vercel puts the browser's IP first, so the backend's per-IP rate limits see each user, not Vercel.
const FORWARD_REQUEST = ["accept", "content-type", "authorization", "x-forwarded-for"];
/** Response headers worth passing back. */
const FORWARD_RESPONSE = ["content-type", "cache-control", "retry-after", "location"];

/** Forward one /api/* request to the backend, adding the login cookie as a bearer token, streaming the reply. */
async function forward(request: NextRequest, ctx: RouteContext<"/api/[...path]">): Promise<Response> {
  const { path } = await ctx.params;
  if (path.some((p) => p === ".." || p === "." || p.includes("\\"))) {
    return Response.json({ error: { code: "NOT_FOUND", message: "Not found" } }, { status: 404 });
  }
  const target = new URL(`/api/${path.map(encodeURIComponent).join("/")}`, BACKEND_URL);
  target.search = request.nextUrl.search;

  const headers = new Headers();
  for (const name of FORWARD_REQUEST) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (token && !headers.has("authorization")) headers.set("authorization", `Bearer ${token}`);

  const hasBody = !["GET", "HEAD"].includes(request.method);
  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body: hasBody ? await request.arrayBuffer() : undefined,
      redirect: "manual",
      cache: "no-store",
      signal: request.signal, // the browser left: stop reading (the backend still finishes a Genie turn)
    });
  } catch {
    return Response.json(
      { error: { code: "INTERNAL_ERROR", message: "The Twiggy server is not reachable right now. Please try again." } },
      { status: 502 },
    );
  }

  const out = new Headers();
  for (const name of FORWARD_RESPONSE) {
    const value = upstream.headers.get(name);
    if (value) out.set(name, value);
  }
  if (out.get("content-type")?.startsWith("text/event-stream")) {
    out.set("cache-control", "no-cache, no-transform");
    out.set("x-accel-buffering", "no");
  }
  // Pass the body through as a stream: SSE events reach the browser as soon as the backend sends them.
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export { forward as GET, forward as POST, forward as PUT, forward as PATCH, forward as DELETE };
