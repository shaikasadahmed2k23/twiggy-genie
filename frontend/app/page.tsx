import Link from "next/link";
import { Logo, Monogram, VegMark } from "@/components/ui";

/** Landing: one line about Genie, one example conversation, one call to action. */
export default function Home() {
  return (
    <div className="mx-auto flex min-h-screen max-w-6xl flex-col px-5 sm:px-8">
      <header className="flex h-16 items-center justify-between">
        <Logo />
        <Link href="/login" className="text-sm font-medium text-ink-soft underline-offset-4 hover:underline">
          Log in
        </Link>
      </header>

      <main className="grid flex-1 items-center gap-12 py-10 lg:grid-cols-[1.05fr_1fr] lg:gap-16">
        <section>
          <p className="mb-5 text-sm font-medium uppercase tracking-[0.14em] text-accent">Food ordering, by conversation</p>
          <h1 className="font-display text-[2.6rem] font-semibold leading-[1.05] tracking-tight sm:text-6xl">
            Say what you&rsquo;re craving. Genie orders it, safely.
          </h1>
          <p className="mt-6 max-w-lg text-lg leading-relaxed text-ink-soft">
            Genie knows your diet and allergies, checks every dish before it reaches your cart, and never places an
            order until you&rsquo;ve seen the bill and said yes.
          </p>
          <Link
            href="/signup"
            className="mt-9 inline-flex h-12 items-center rounded-md bg-accent px-6 text-base font-medium text-white transition-colors hover:bg-accent-deep"
          >
            Start ordering with Genie
          </Link>
        </section>

        <section aria-label="Example conversation" className="rounded-lg border border-line bg-paper p-5 sm:p-6">
          <div className="space-y-5 text-[15px]">
            <div className="ml-auto w-fit max-w-[85%] rounded-lg bg-sand px-4 py-2.5">
              kuch spicy veg, 300 ke andar. no peanuts please
            </div>
            <div className="flex gap-3">
              <Monogram />
              <div className="min-w-0 flex-1 space-y-3">
                <div className="rounded-md border border-dashed border-line-strong bg-cream px-3 py-2 font-mono text-xs text-ink-soft">
                  <div className="flex justify-between gap-3">
                    <span>search_restaurants · spicy veg · ≤₹300</span>
                    <span className="text-veg">ok · 0.4 s</span>
                  </div>
                </div>
                <p className="leading-relaxed">
                  Two spicy veg picks near you, both peanut-free:
                </p>
                <ul className="space-y-2">
                  {[
                    ["Paneer Biryani", "Royal Corner 4", "₹286"],
                    ["Veg Dum Biryani", "Urban Express 28", "₹272"],
                  ].map(([dish, place, price]) => (
                    <li key={dish} className="flex items-center gap-2.5 rounded-md border border-line px-3 py-2">
                      <VegMark type="veg" />
                      <span className="flex-1">
                        {dish} <span className="text-muted">· {place}</span>
                      </span>
                      <span className="font-medium">{price}</span>
                    </li>
                  ))}
                </ul>
                <p className="leading-relaxed">Shall I add the Paneer Biryani and show you the bill?</p>
              </div>
            </div>
          </div>
        </section>
      </main>

      <footer className="flex h-14 items-center text-xs text-muted">
        A demo for India AI Open. Delivery times are simulated.
      </footer>
    </div>
  );
}
