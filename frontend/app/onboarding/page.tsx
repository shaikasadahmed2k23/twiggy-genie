"use client";

import { useRouter } from "next/navigation";
import { ProfileForm } from "@/components/ProfileForm";
import { Logo } from "@/components/ui";

/** First-run profile: diet, allergies, city, address, budget. */
export default function OnboardingPage() {
  const router = useRouter();
  return (
    <div className="min-h-screen px-5">
      <header className="mx-auto flex h-16 max-w-2xl items-center">
        <Logo href="/chat" />
      </header>
      <main className="mx-auto max-w-2xl pb-20 pt-6">
        <p className="text-sm font-medium uppercase tracking-[0.14em] text-accent">Step 1 of 1</p>
        <h1 className="mt-2 font-display text-3xl font-semibold tracking-tight sm:text-4xl">How do you like to eat?</h1>
        <p className="mt-2 max-w-lg text-ink-soft">
          Genie uses this on every search and every cart change. You can change it any time in Settings.
        </p>
        <div className="mt-8 rounded-lg border border-line bg-paper p-5 sm:p-7">
          <ProfileForm submitLabel="Save and start chatting" onSaved={() => router.push("/chat")} />
        </div>
      </main>
    </div>
  );
}
