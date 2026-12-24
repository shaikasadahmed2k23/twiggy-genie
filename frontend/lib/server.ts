import "server-only";

/** The FastAPI backend's origin (server-side only). */
export const BACKEND_URL = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(/\/+$/, "");

/** The httpOnly cookie that holds the web login token. */
export { SESSION_COOKIE } from "./session-cookie";

/** Cookie options for the login token: httpOnly, never readable by page JavaScript. */
export const SESSION_COOKIE_OPTIONS = {
  httpOnly: true,
  sameSite: "lax" as const,
  secure: process.env.NODE_ENV === "production",
  path: "/",
  maxAge: 60 * 60 * 24 * 30,
};
