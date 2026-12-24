"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { dateTime } from "@/lib/format";
import type { McpTokenInfo, McpTokenIssued } from "@/lib/types";
import { Page } from "./OrdersView";
import { ProfileForm } from "./ProfileForm";
import { Button, Chip, Notice, Skeleton } from "./ui";

/** Settings: profile, and MCP tokens for connecting another AI assistant. */
export function SettingsView() {
  return (
    <Page title="Settings">
      <div className="space-y-10">
        <section aria-labelledby="profile-h" className="rounded-lg border border-line bg-paper p-5 sm:p-7">
          <h2 id="profile-h" className="mb-5 font-display text-xl font-semibold">
            Food profile
          </h2>
          <ProfileForm submitLabel="Save changes" />
        </section>
        <ConnectAssistant />
        <div className="sm:hidden">
          <Button variant="secondary" className="w-full" onClick={() => void logout()}>
            Log out
          </Button>
        </div>
      </div>
    </Page>
  );
}

/** Create, list and revoke MCP tokens; show the MCP URL and copyable client configs. */
function ConnectAssistant() {
  const [tokens, setTokens] = useState<McpTokenInfo[] | null>(null);
  const [issued, setIssued] = useState<McpTokenIssued | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [origin, setOrigin] = useState("");

  const load = useCallback(() => {
    api<McpTokenInfo[]>("/mcp/tokens")
      .then(setTokens)
      .catch((e: unknown) => setError(e instanceof ApiError ? e.message : "Could not load tokens."));
  }, []);
  useEffect(() => {
    setOrigin(window.location.origin); // eslint-disable-line react-hooks/set-state-in-effect -- browser-only value
    load();
  }, [load]);

  async function create() {
    setBusy(true);
    setError(null);
    try {
      setIssued(await api<McpTokenIssued>("/mcp/token", { method: "POST" }));
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create a token.");
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id: string) {
    setError(null);
    try {
      await api(`/mcp/tokens/${id}`, { method: "DELETE" });
      if (issued?.id === id) setIssued(null);
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not revoke the token.");
    }
  }

  const url = `${origin}/mcp`;
  const token = issued?.token ?? "<your token>";
  const claude = JSON.stringify(
    { mcpServers: { "twiggy-genie": { command: "npx", args: ["-y", "mcp-remote", url, "--header", `Authorization: Bearer ${token}`] } } },
    null,
    2,
  );
  const cursor = JSON.stringify({ mcpServers: { "twiggy-genie": { url, headers: { Authorization: `Bearer ${token}` } } } }, null, 2);
  // Genie mints its own 1-hour tokens server-side for chat; only show tokens made here (30 days).
  const active = tokens?.filter((t) => t.active && !isGenieToken(t)) ?? [];

  return (
    <section aria-labelledby="mcp-h" className="rounded-lg border border-line bg-paper p-5 sm:p-7">
      <h2 id="mcp-h" className="font-display text-xl font-semibold">
        Connect your AI assistant
      </h2>
      <p className="mt-1 max-w-2xl text-ink-soft">
        Order from Claude Desktop, Cursor or any MCP client. It gets the same tools as Genie, with the same safety checks:
        your diet, allergies and address always apply.
      </p>

      <div className="mt-5">
        <p className="text-sm font-medium">MCP URL</p>
        <CopyRow value={url} label="Copy MCP URL" />
      </div>

      <div className="mt-6 flex flex-wrap items-center gap-3">
        <Button onClick={create} disabled={busy}>
          {busy ? "Creating…" : "Create a token"}
        </Button>
        <span className="text-sm text-muted">Tokens last 30 days. Revoke any you no longer use.</span>
      </div>

      {issued && (
        <div className="mt-4 rounded-md border border-amber-line bg-amber-soft p-4">
          <p className="text-sm font-medium text-amber-ink">Copy this token now. It won&rsquo;t be shown again.</p>
          <CopyRow value={issued.token} label="Copy token" />
        </div>
      )}
      {error && (
        <div className="mt-4">
          <Notice>{error}</Notice>
        </div>
      )}

      <div className="mt-6">
        <p className="mb-2 text-sm font-medium">Your tokens</p>
        {tokens === null ? (
          <Skeleton className="h-12 w-full" />
        ) : active.length === 0 ? (
          <p className="text-sm text-muted">No active tokens.</p>
        ) : (
          <ul className="divide-y divide-line rounded-md border border-line">
            {active.map((t) => (
              <li key={t.id} className="flex flex-wrap items-center gap-3 px-3 py-2.5 text-sm">
                <span className="font-mono">{t.id.slice(0, 8)}</span>
                <span className="text-muted">created {dateTime(t.created_at)}</span>
                {t.expires_at && <Chip>expires {dateTime(t.expires_at)}</Chip>}
                <Button size="sm" variant="danger" className="ml-auto" onClick={() => revoke(t.id)} aria-label={`Revoke token ${t.id.slice(0, 8)}`}>
                  Revoke
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="mt-8 grid gap-5 lg:grid-cols-2">
        <ConfigBlock title="Claude Desktop" hint="claude_desktop_config.json (needs Node for mcp-remote)" value={claude} />
        <ConfigBlock title="Cursor" hint=".cursor/mcp.json" value={cursor} />
      </div>
    </section>
  );
}

/** Genie's own short-lived chat token (lifetime of 2 hours or less), not one the user created. */
function isGenieToken(t: McpTokenInfo): boolean {
  if (!t.expires_at) return false;
  return new Date(t.expires_at).getTime() - new Date(t.created_at).getTime() <= 2 * 3600_000;
}

/** Forget the session and go to the login page. */
async function logout() {
  await fetch("/session/logout", { method: "POST" });
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.assign("/login");
}

/** A value with a copy button. */
function CopyRow({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="mt-1.5 flex items-center gap-2">
      <code className="min-w-0 flex-1 truncate rounded-md border border-line bg-cream px-3 py-2 font-mono text-sm">{value}</code>
      <Button size="sm" variant="secondary" aria-label={label} onClick={() => copy(value, setCopied)}>
        {copied ? "Copied" : "Copy"}
      </Button>
    </div>
  );
}

/** A copyable config snippet. */
function ConfigBlock({ title, hint, value }: { title: string; hint: string; value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex flex-col">
      <div className="mb-1.5 flex items-baseline justify-between gap-2">
        <p className="text-sm font-medium">
          {title} <span className="font-normal text-muted">· {hint}</span>
        </p>
        <Button size="sm" variant="secondary" aria-label={`Copy ${title} config`} onClick={() => copy(value, setCopied)}>
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
      <pre className="flex-1 overflow-x-auto rounded-md border border-line bg-cream p-3 font-mono text-xs leading-relaxed">{value}</pre>
    </div>
  );
}

/** Copy to the clipboard and flash "Copied". */
function copy(value: string, setCopied: (v: boolean) => void) {
  void navigator.clipboard?.writeText(value).then(() => {
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  });
}
