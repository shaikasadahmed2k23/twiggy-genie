import type { Metadata } from "next";
import { OrderDetail } from "@/components/OrdersView";

export const metadata: Metadata = { title: "Order" };

/** One order with live tracking. */
export default async function OrderPage({ params }: PageProps<"/orders/[id]">) {
  const { id } = await params;
  return <OrderDetail id={id} />;
}
