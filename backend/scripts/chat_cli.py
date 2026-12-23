"""Chat with Genie from the terminal, against a running server.

Usage (from backend/):
    ../.venv/Scripts/python scripts/chat_cli.py --email you@example.com          # asks for the password
    ../.venv/Scripts/python scripts/chat_cli.py --signup --email new@example.com
    TWIGGY_TOKEN=tg_... ../.venv/Scripts/python scripts/chat_cli.py              # an existing web token
Options: --base-url (default http://localhost:8000), --conversation <id> to continue one.
In the chat: /new starts a new conversation, /quit (or Ctrl+C) exits.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from typing import Any

import httpx2


def login(base: str, email: str, signup: bool) -> str:
    """Log in (or sign up) and return the web token."""
    password = getpass.getpass("Password: ")
    path = "/api/auth/signup" if signup else "/api/auth/login"
    r = httpx2.post(f"{base}{path}", json={"email": email, "password": password}, timeout=30)
    if r.status_code >= 400:
        sys.exit(f"{path} failed: {r.status_code} {r.text}")
    return str(r.json()["token"])


def show(event: str, data: dict[str, Any]) -> None:
    """Print one SSE event."""
    if event == "text_delta":
        print(data["text"], end="", flush=True)
    elif event == "tool_start":
        print(f"\n  [{data['name']}] {json.dumps(data['args'], ensure_ascii=False)}", flush=True)
    elif event == "tool_end":
        status = "ok" if data["ok"] else ("BLOCKED " if data.get("blocked") else "") + str(data["error_code"])
        print(f"  [{data['name']}] {status} {data['latency_ms']} ms: {data['summary']}", flush=True)
    elif event == "preview":
        lines = ", ".join(f"{i['quantity']} x {i['name']}" for i in data["items"])
        print(f"  [preview] {lines} | total Rs {data['total']} | ETA {data['eta_minutes']} min", flush=True)
    elif event == "order":
        print(f"  [order] {data['id']} {data['status']}, total Rs {data['total']}", flush=True)
    elif event == "done":
        u = data["usage"]
        print(f"\n  ({u['llm_provider']} {u['llm_model']}, {u['tokens_in']} in / {u['tokens_out']} out, "
              f"${u['cost_usd']}, {u['latency_ms']} ms, {u['tool_calls']} tools)")
    elif event == "error":
        print(f"\n  [error] {data['code']}: {data['message']}")


def chat(base: str, token: str, conversation_id: str | None, message: str) -> str | None:
    """Send one message, print the streamed events, return the conversation id."""
    body: dict[str, Any] = {"message": message}
    if conversation_id:
        body["conversation_id"] = conversation_id
    headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
    with httpx2.stream("POST", f"{base}/api/chat", json=body, headers=headers, timeout=120) as r:
        if r.status_code != 200:
            r.read()
            print(f"  [error] HTTP {r.status_code}: {r.text}")
            return conversation_id
        event = None
        for line in r.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: ") and event:
                data = json.loads(line[6:])
                if event == "conversation":
                    conversation_id = data["conversation_id"]
                show(event, data)
    return conversation_id


def main() -> None:
    """Parse arguments, authenticate, and run the chat loop."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default=os.environ.get("TWIGGY_BASE_URL", "http://localhost:8000"))
    parser.add_argument("--email")
    parser.add_argument("--signup", action="store_true")
    parser.add_argument("--conversation")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    token = os.environ.get("TWIGGY_TOKEN") or (login(base, args.email, args.signup) if args.email else None)
    if not token:
        sys.exit("Give --email (and the password when asked) or set TWIGGY_TOKEN to a web login token.")
    conversation_id = args.conversation
    print("Genie is ready. /new for a new conversation, /quit to exit.")
    while True:
        try:
            message = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if message in ("/quit", "/exit"):
            return
        if message == "/new":
            conversation_id = None
            print("  (new conversation)")
            continue
        if message:
            print("genie> ", end="", flush=True)
            conversation_id = chat(base, token, conversation_id, message)


if __name__ == "__main__":
    main()
