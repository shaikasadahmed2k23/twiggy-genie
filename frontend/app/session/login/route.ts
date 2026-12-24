import { authenticate } from "@/lib/auth-route";

/** Log in: the backend's token goes into the httpOnly session cookie. */
export async function POST(request: Request): Promise<Response> {
  return authenticate(request, "/api/auth/login");
}
