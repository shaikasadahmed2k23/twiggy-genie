import { cookies } from "next/headers";
import { SESSION_COOKIE } from "@/lib/server";

/** Log out: forget the session cookie. */
export async function POST(): Promise<Response> {
  (await cookies()).delete(SESSION_COOKIE);
  return Response.json({ ok: true });
}
