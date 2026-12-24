import type { Metadata } from "next";
import { ChatApp } from "@/components/ChatApp";

export const metadata: Metadata = { title: "Chat" };

/** Genie chat: conversations, streamed replies with receipts, live cart and tracker. */
export default function ChatPage() {
  return <ChatApp />;
}
