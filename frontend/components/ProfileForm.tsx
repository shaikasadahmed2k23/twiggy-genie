"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api, ApiError } from "@/lib/api";
import { allergenLabel, cx, rupees } from "@/lib/format";
import { ALLERGENS, CITIES, DIETS, type Diet, type Profile } from "@/lib/types";
import { Button, Field, Notice, Skeleton, inputClass } from "./ui";

/** Edit diet, allergens, city, address and budget (used by onboarding and settings). */
export function ProfileForm({ submitLabel, onSaved }: { submitLabel: string; onSaved?: (p: Profile) => void }) {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<Profile>("/profile")
      .then(setProfile)
      .catch((e: unknown) => setError(e instanceof ApiError ? e.message : "Could not load your profile."));
  }, []);

  if (!profile) {
    return error ? (
      <Notice>{error}</Notice>
    ) : (
      <div className="space-y-6" aria-busy>
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="space-y-2">
            <Skeleton className="h-4 w-24" />
            <Skeleton className="h-10 w-full" />
          </div>
        ))}
      </div>
    );
  }

  const update = (patch: Partial<Profile>) => {
    setSaved(false);
    setProfile({ ...profile, ...patch });
  };
  const toggleAllergen = (a: string) =>
    update({ allergens: profile.allergens.includes(a) ? profile.allergens.filter((x) => x !== a) : [...profile.allergens, a] });

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!profile) return;
    setBusy(true);
    setError(null);
    try {
      const next = await api<Profile>("/profile", {
        method: "PUT",
        json: {
          name: profile.name.trim() || "Friend",
          diet: profile.diet,
          allergens: profile.allergens,
          city: profile.city,
          address_line: profile.address_line.trim(),
          default_budget: profile.default_budget,
        },
      });
      setProfile(next);
      setSaved(true);
      onSaved?.(next);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-7">
      <Field label="Name" htmlFor="name">
        <input id="name" className={inputClass} value={profile.name} maxLength={80} onChange={(e) => update({ name: e.target.value })} />
      </Field>

      <fieldset>
        <legend className="mb-2 text-sm font-medium">How do you eat?</legend>
        <div role="radiogroup" aria-label="Diet" className="grid grid-cols-2 overflow-hidden rounded-md border border-line-strong sm:grid-cols-4">
          {DIETS.map((d, i) => {
            const active = profile.diet === d.value;
            return (
              <button
                key={d.value}
                type="button"
                role="radio"
                aria-checked={active}
                onClick={() => update({ diet: d.value as Diet })}
                className={cx(
                  "h-10 text-sm font-medium transition-colors",
                  i > 0 && "sm:border-l border-line-strong",
                  i % 2 === 1 && "border-l border-line-strong",
                  i >= 2 && "border-t border-line-strong sm:border-t-0",
                  active ? "bg-ink text-cream" : "bg-paper text-ink-soft hover:bg-sand",
                )}
              >
                {d.label}
              </button>
            );
          })}
        </div>
        <p className="mt-1.5 text-xs text-muted">Genie never adds a dish that breaks this, whatever you type in chat.</p>
      </fieldset>

      <fieldset>
        <legend className="mb-2 text-sm font-medium">Allergies</legend>
        <div className="flex flex-wrap gap-2">
          {ALLERGENS.map((a) => {
            const on = profile.allergens.includes(a);
            return (
              <button
                key={a}
                type="button"
                aria-pressed={on}
                onClick={() => toggleAllergen(a)}
                className={cx(
                  "h-9 rounded-md border px-3 text-sm transition-colors",
                  on ? "border-accent bg-accent-soft font-medium text-accent-deep" : "border-line-strong bg-paper text-ink-soft hover:bg-sand",
                )}
              >
                {on ? "✕ " : ""}
                {allergenLabel(a)}
              </button>
            );
          })}
        </div>
        <p className="mt-1.5 text-xs text-muted">Dishes with these are blocked on the server, not just hidden.</p>
      </fieldset>

      <div className="grid gap-5 sm:grid-cols-[1fr_2fr]">
        <Field label="City" htmlFor="city">
          <select id="city" className={inputClass} value={profile.city} onChange={(e) => update({ city: e.target.value })}>
            {CITIES.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        </Field>
        <Field label="Delivery address" htmlFor="address" hint="Every order goes here. Genie can't change it in chat.">
          <input
            id="address"
            className={inputClass}
            value={profile.address_line}
            maxLength={300}
            placeholder="Flat, street, area"
            onChange={(e) => update({ address_line: e.target.value })}
          />
        </Field>
      </div>

      <div>
        <div className="mb-2 flex items-baseline justify-between">
          <label htmlFor="budget" className="text-sm font-medium">
            Usual budget per order
          </label>
          <span className="font-display text-lg font-semibold">{rupees(profile.default_budget)}</span>
        </div>
        <input
          id="budget"
          type="range"
          min={100}
          max={3000}
          step={50}
          value={profile.default_budget}
          onChange={(e) => update({ default_budget: Number(e.target.value) })}
          className="w-full accent-[var(--color-accent)]"
          aria-valuetext={rupees(profile.default_budget)}
        />
        <div className="mt-1 flex justify-between text-xs text-muted">
          <span>₹100</span>
          <span>₹3,000</span>
        </div>
      </div>

      {error && <Notice>{error}</Notice>}
      <div className="flex items-center gap-3">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : submitLabel}
        </Button>
        {saved && (
          <span role="status" className="text-sm text-veg">
            Saved
          </span>
        )}
      </div>
    </form>
  );
}
