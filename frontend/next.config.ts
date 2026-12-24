import type { NextConfig } from "next";

/** Where the FastAPI backend lives. Server-side only: never exposed to the browser. */
const BACKEND_URL = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(/\/+$/, "");

const nextConfig: NextConfig = {
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  // External MCP clients (Claude Desktop, Cursor) talk to /mcp on this domain; it is passed straight
  // through. /api/* is handled by app/api/[...path]/route.ts, which adds the login cookie as a bearer token.
  async rewrites() {
    return [
      { source: "/mcp", destination: `${BACKEND_URL}/mcp` },
      { source: "/mcp/:path*", destination: `${BACKEND_URL}/mcp/:path*` },
    ];
  },
};

export default nextConfig;
