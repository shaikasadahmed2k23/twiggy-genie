"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import { session, ApiError } from "@/lib/api";
import { Button, Field, Logo, Notice, inputClass } from "./ui";

/** Login or signup form; the session route handler stores the token in an httpOnly cookie. */
export function AuthForm({ mode }: { mode: "login" | "signup" }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const body: Record<string, string> = {
      email: String(form.get("email") ?? "").trim(),
      password: String(form.get("password") ?? ""),
    };
    if (mode === "signup") body.name = String(form.get("name") ?? "").trim() || "Friend";
    setBusy(true);
    setError(null);
    try {
      await session(mode, body);
      const next = new URLSearchParams(window.location.search).get("next");
      const safeNext = next && next.startsWith("/") && !next.startsWith("//") ? next : "/chat";
      window.location.assign(mode === "signup" ? "/onboarding" : safeNext);
    } catch (err) {
      setError(friendly(err));
      setBusy(false);
    }
  }

  const isLogin = mode === "login";
  return (
    <div className="flex min-h-screen flex-col px-5">
      <header className="mx-auto flex h-16 w-full max-w-6xl items-center">
        <Logo />
      </header>
      <main className="mx-auto flex w-full max-w-sm flex-1 flex-col justify-center pb-24">
        <h1 className="font-display text-3xl font-semibold tracking-tight">{isLogin ? "Welcome back" : "Create your account"}</h1>
        <p className="mt-2 text-ink-soft">
          {isLogin ? "Log in to pick up where you left off." : "Two minutes: tell us how you eat, then just ask Genie."}
        </p>
        <form onSubmit={submit} className="mt-8 flex flex-col gap-4" noValidate={false}>
          {!isLogin && (
            <Field label="Your name" htmlFor="name">
              <input id="name" name="name" autoComplete="name" className={inputClass} maxLength={80} />
            </Field>
          )}
          <Field label="Email" htmlFor="email">
            <input id="email" name="email" type="email" required autoComplete="email" className={inputClass} />
          </Field>
          <Field label="Password" htmlFor="password" hint={isLogin ? undefined : "At least 8 characters."}>
            <input
              id="password"
              name="password"
              type="password"
              required
              minLength={isLogin ? 1 : 8}
              autoComplete={isLogin ? "current-password" : "new-password"}
              className={inputClass}
            />
          </Field>
          {error && <Notice>{error}</Notice>}
          <Button type="submit" disabled={busy} className="mt-2 h-11">
            {busy ? (isLogin ? "Logging in…" : "Creating account…") : isLogin ? "Log in" : "Create account"}
          </Button>
        </form>
        <p className="mt-6 text-sm text-ink-soft">
          {isLogin ? "New here? " : "Already have an account? "}
          <Link href={isLogin ? "/signup" : "/login"} className="font-medium text-accent underline-offset-4 hover:underline">
            {isLogin ? "Create an account" : "Log in"}
          </Link>
        </p>
      </main>
    </div>
  );
}

/** A human message for an auth error. */
function friendly(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.code === "INVALID_CREDENTIALS") return "That email and password don't match.";
    if (err.code === "EMAIL_TAKEN") return "An account with this email already exists. Try logging in.";
    if (err.code === "VALIDATION_ERROR") return "Check your email, and use a password of at least 8 characters.";
    return err.message;
  }
  return "Something went wrong. Please try again.";
}
