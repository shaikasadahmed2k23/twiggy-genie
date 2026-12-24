/** Display helpers: rupees, times, labels. */

const INR = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

/** 1234 -> "₹1,234" (Indian digit grouping). */
export function rupees(amount: number): string {
  return `₹${INR.format(amount)}`;
}

/** 1234 -> "Rs 1,234": the text Genie's server-side gate reads in a typed or clicked confirmation. */
export function rupeesText(amount: number): string {
  return `Rs ${INR.format(amount)}`;
}

/** 14230 ms -> "14.2 s". */
export function seconds(ms: number): string {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/** ISO time -> "7:42 pm". */
export function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
}

/** ISO time -> "24 Dec, 7:42 pm". */
export function dateTime(iso: string): string {
  return new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

/** "tree_nut" -> "Tree nut". */
export function allergenLabel(a: string): string {
  const s = a.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

const STATUS_LABELS: Record<string, string> = {
  PLACED: "Placed",
  ACCEPTED: "Accepted",
  PREPARING: "Preparing",
  OUT_FOR_DELIVERY: "Out for delivery",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};

/** "OUT_FOR_DELIVERY" -> "Out for delivery". */
export function statusLabel(s: string): string {
  return STATUS_LABELS[s] ?? s;
}

/** 1 -> "1 item", 3 -> "3 items". */
export function items(n: number): string {
  return `${n} ${n === 1 ? "item" : "items"}`;
}

/** Join class names, skipping falsy ones. */
export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}
