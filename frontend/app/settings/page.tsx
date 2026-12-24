import type { Metadata } from "next";
import { SettingsView } from "@/components/SettingsView";

export const metadata: Metadata = { title: "Settings" };

/** Profile and MCP connection settings. */
export default function SettingsPage() {
  return <SettingsView />;
}
