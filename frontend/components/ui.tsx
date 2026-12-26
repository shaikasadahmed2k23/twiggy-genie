import Image from "next/image";
import Link from "next/link";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { cx } from "@/lib/format";
import type { VegType } from "@/lib/types";

type Variant = "primary" | "secondary" | "ghost" | "danger";

const VARIANTS: Record<Variant, string> = {
  primary: "bg-accent text-white hover:bg-accent-deep border-accent hover:border-accent-deep",
  secondary: "bg-paper text-ink border-line-strong hover:bg-sand",
  ghost: "bg-transparent text-ink-soft border-transparent hover:bg-sand",
  danger: "bg-paper text-danger border-danger/40 hover:bg-danger-soft",
};

/** The one button style (primary = the single accent). */
export function Button({
  variant = "primary",
  size = "md",
  className,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "sm" | "md" }) {
  return (
    <button
      {...props}
      className={cx(
        "inline-flex items-center justify-center gap-2 rounded-md border font-medium transition-colors",
        "disabled:cursor-not-allowed disabled:opacity-50",
        size === "sm" ? "h-8 px-3 text-sm" : "h-10 px-4 text-[15px]",
        VARIANTS[variant],
        className,
      )}
    />
  );
}

/** Wordmark: "Twiggy" in the display face, "Genie" in the accent. */
export function Logo({ href = "/" }: { href?: string }) {
  return (
    <Link href={href} className="inline-flex shrink-0 items-center" aria-label="Twiggy Genie home">
      <Image src="/logo.png" alt="Twiggy Genie" width={97} height={28} priority className="h-7 w-auto" />
    </Link>
  );
}

/** Genie's avatar: a plain monogram, never a robot. */
export function Monogram({ size = 28 }: { size?: number }) {
  return (
    <span
      aria-hidden
      style={{ width: size, height: size, fontSize: size * 0.5 }}
      className="inline-flex shrink-0 items-center justify-center rounded-full bg-ink font-display font-semibold text-cream"
    >
      G
    </span>
  );
}

/** The Indian food mark: green dot in a square for veg, red triangle for non-veg, amber dot for egg. */
export function VegMark({ type, size = 14 }: { type: VegType; size?: number }) {
  const color = type === "veg" ? "var(--color-veg)" : type === "egg" ? "var(--color-egg)" : "var(--color-nonveg)";
  const label = type === "veg" ? "Vegetarian" : type === "egg" ? "Contains egg" : "Non-vegetarian";
  return (
    <svg width={size} height={size} viewBox="0 0 14 14" role="img" aria-label={label} className="shrink-0">
      <rect x="0.75" y="0.75" width="12.5" height="12.5" rx="1.5" fill="white" stroke={color} strokeWidth="1.5" />
      {type === "nonveg" ? <path d="M7 3.6 L10.4 9.8 H3.6 Z" fill={color} /> : <circle cx="7" cy="7" r="3.1" fill={color} />}
    </svg>
  );
}

/** Small rounded label (allergens, spice, statuses). */
export function Chip({ children, tone = "neutral", className }: { children: ReactNode; tone?: "neutral" | "amber" | "accent" | "veg" | "danger"; className?: string }) {
  const tones = {
    neutral: "border-line bg-sand text-ink-soft",
    amber: "border-amber-line bg-amber-soft text-amber-ink",
    accent: "border-accent/30 bg-accent-soft text-accent-deep",
    veg: "border-veg/30 bg-[#e8f3ea] text-veg",
    danger: "border-danger/30 bg-danger-soft text-danger",
  };
  return (
    <span className={cx("inline-flex items-center gap-1 rounded-sm border px-1.5 py-0.5 text-xs font-medium", tones[tone], className)}>
      {children}
    </span>
  );
}

/** A grey block that stands in for content while it loads. */
export function Skeleton({ className }: { className?: string }) {
  return <span aria-hidden className={cx("block animate-pulse-soft rounded-md bg-sand", className)} />;
}

/** Three breathing dots (screen readers get the label). */
export function TypingDots({ label = "Genie is working" }: { label?: string }) {
  return (
    <span role="status" aria-label={label} className="inline-flex items-center text-muted">
      <span className="typing-dot" />
      <span className="typing-dot" />
      <span className="typing-dot" />
    </span>
  );
}

/** Chilli count for spice level 0-5. */
export function Spice({ level }: { level: number }) {
  if (level <= 0) return <Chip>Mild</Chip>;
  return (
    <Chip tone="danger">
      <span aria-hidden>{"Spice " + "●".repeat(Math.min(level, 5))}</span>
      <span className="sr-only">Spice level {level} of 5</span>
    </Chip>
  );
}

/** Labelled form field wrapper. */
export function Field({ label, hint, htmlFor, children }: { label: string; hint?: string; htmlFor?: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={htmlFor} className="text-sm font-medium text-ink">
        {label}
      </label>
      {children}
      {hint ? <p className="text-xs text-muted">{hint}</p> : null}
    </div>
  );
}

export const inputClass =
  "h-10 w-full rounded-md border border-line-strong bg-paper px-3 text-[15px] text-ink placeholder:text-muted/70 focus-visible:border-accent";

/** Inline error/notice box. */
export function Notice({ tone = "danger", children, action }: { tone?: "danger" | "amber"; children: ReactNode; action?: ReactNode }) {
  return (
    <div
      role={tone === "danger" ? "alert" : "status"}
      className={cx(
        "flex flex-wrap items-center justify-between gap-3 rounded-md border px-3 py-2.5 text-sm",
        tone === "danger" ? "border-danger/30 bg-danger-soft text-danger" : "border-amber-line bg-amber-soft text-amber-ink",
      )}
    >
      <span>{children}</span>
      {action}
    </div>
  );
}
