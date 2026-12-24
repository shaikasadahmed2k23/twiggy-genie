"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { Suggestion } from "@/lib/types";
import { Skeleton } from "./ui";

/** Four starter prompts built by the server from dishes that are safe and open in the user's city. */
export function Suggestions({ onPick }: { onPick: (text: string) => void }) {
  const [items, setItems] = useState<Suggestion[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    api<{ city: string; suggestions: Suggestion[] }>("/suggestions")
      .then((r) => setItems(r.suggestions.slice(0, 4)))
      .catch(() => setFailed(true));
  }, []);
  if (failed) return null;
  if (!items) {
    return (
      <div className="flex flex-wrap justify-center gap-2" aria-busy aria-label="Loading suggestions">
        {["w-36", "w-44", "w-40", "w-32"].map((w) => (
          <Skeleton key={w} className={`h-10 ${w}`} />
        ))}
      </div>
    );
  }
  return (
    <ul className="flex flex-wrap justify-center gap-2" aria-label="Suggestions">
      {items.map((s) => (
        <li key={s.text}>
          <button
            type="button"
            onClick={() => onPick(s.text)}
            className="h-10 rounded-md border border-line-strong bg-paper px-4 text-[15px] text-ink transition-colors hover:border-accent hover:text-accent-deep"
          >
            {s.text}
          </button>
        </li>
      ))}
    </ul>
  );
}
