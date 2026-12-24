import { authenticate } from "@/lib/auth-route";

/** Sign up and log in: the backend's token goes into the httpOnly session cookie. */
export async function POST(request: Request): Promise<Response> {
  return authenticate(request, "/api/auth/signup");
}
