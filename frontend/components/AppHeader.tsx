"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { cx } from "@/lib/format";
import { Logo } from "./ui";

const LINKS = [
  { href: "/chat", label: "Chat" },
  { href: "/orders", label: "Orders" },
  { href: "/settings", label: "Settings" },
];

/** Top bar for signed-in pages. */
export function AppHeader({ children }: { children?: React.ReactNode }) {
  const path = usePathname();
  const router = useRouter();
  async function logout() {
    await fetch("/session/logout", { method: "POST" });
    router.replace("/login");
    router.refresh();
  }
  return (
    <header className="sticky top-0 z-30 border-b border-line bg-cream">
      <div className="flex h-14 items-center gap-4 px-4 sm:px-6">
        {children}
        <Logo href="/chat" />
        <nav aria-label="Main" className="ml-auto flex items-center gap-1 text-sm">
          {LINKS.map((l) => {
            const active = path === l.href || path.startsWith(l.href + "/");
            return (
              <Link
                key={l.href}
                href={l.href}
                aria-current={active ? "page" : undefined}
                className={cx(
                  "rounded-md px-2.5 py-1.5 font-medium transition-colors",
                  active ? "bg-sand text-ink" : "text-ink-soft hover:bg-sand",
                )}
              >
                {l.label}
              </Link>
            );
          })}
          <button onClick={logout} className="rounded-md px-2.5 py-1.5 font-medium text-ink-soft hover:bg-sand">
            Log out
          </button>
        </nav>
      </div>
    </header>
  );
}
