import type { Metadata } from "next";
import { OrdersList } from "@/components/OrdersView";

export const metadata: Metadata = { title: "Orders" };

/** Order history. */
export default function OrdersPage() {
  return <OrdersList />;
}
