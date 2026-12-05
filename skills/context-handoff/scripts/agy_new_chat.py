#!/usr/bin/env python3
"""Spawn a new top-level Antigravity conversation pre-seeded with a handoff brief.

Uses Antigravity's local Connect HTTP+JSON ConversationService (`CreateConversation`
and optional `UpdateConversation` to archive the current conversation).
Invoke ONLY when the user explicitly requests opening a new top-level chat.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request
from typing import Any


def read_brief(brief_file: str | None, use_stdin: bool) -> str:
    if brief_file:
        text = pathlib.Path(brief_file).read_text(encoding="utf-8")
    elif use_stdin:
        text = sys.stdin.read()
    else:
        raise ValueError("One of --brief-file or --stdin is required.")
    stripped = text.strip()
    if not stripped:
        raise ValueError("Handoff brief is empty.")
    return stripped


def build_plan(args: argparse.Namespace, brief: str, env: dict[str, str]) -> dict[str, Any]:
    addr = (env.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = (env.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    project_id = (args.project_id or env.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
    conv_id = (env.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()

    if args.environment_id and not project_id:
        raise ValueError("--environment-id requires --project-id or ANTIGRAVITY_PROJECT_ID.")

    create_req: dict[str, Any] = {"prompt": [{"text": brief}]}
    if project_id:
        create_req["projectId"] = project_id
    if args.environment_id:
        create_req["environmentId"] = args.environment_id
    if args.title:
        create_req["title"] = args.title
    if args.model:
        create_req["model"] = args.model
    if args.tag:
        create_req["tags"] = list(args.tag)

    base = f"http://{addr}" if addr else "http://<missing:ANTIGRAVITY_LS_ADDRESS>"
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
        "x-antigravity-csrf-token": "<redacted>" if csrf else "<missing>",
    }

    plan: dict[str, Any] = {
        "dryRun": bool(args.dry_run),
        "endpoint": f"{base}/product.v1.ConversationService/CreateConversation",
        "headers": headers,
        "createRequest": create_req,
    }

    if args.archive_current:
        plan["archiveEndpoint"] = f"{base}/product.v1.ConversationService/UpdateConversation"
        plan["archiveRequest"] = {
            "conversationId": conv_id or "<missing:ANTIGRAVITY_CONVERSATION_ID>",
            "annotations": {"archived": True},
        }

    return plan


def _post_json(url: str, csrf_token: str, body: dict[str, Any]) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf_token,
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Launch a new top-level Antigravity conversation with a handoff brief."
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--brief-file", help="Path to handoff markdown file")
    src.add_argument("--stdin", action="store_true", help="Read handoff brief from stdin")
    parser.add_argument("--title", help="Optional conversation title")
    parser.add_argument(
        "--model",
        help="Optional model tier alias ('flash_lite', 'flash', 'pro') or model ID (CreateConversation defaults to 'flash' if omitted)",
    )
    parser.add_argument("--tag", action="append", default=[], help="Tag to attach (repeatable)")
    parser.add_argument("--project-id", help="Override ANTIGRAVITY_PROJECT_ID")
    parser.add_argument("--environment-id", help="Execution environment ID (requires project ID)")
    parser.add_argument(
        "--archive-current",
        action="store_true",
        help="Archive ANTIGRAVITY_CONVERSATION_ID after creating the new chat",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print redacted HTTP request plan as JSON without sending network requests",
    )
    args = parser.parse_args(argv)

    env = dict(os.environ)
    try:
        brief = read_brief(args.brief_file, args.stdin)
        plan = build_plan(args, brief, env)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(json.dumps(plan, indent=2))
        return 0

    addr = (env.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = (env.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    if not addr or not csrf:
        print(
            "Error: ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN are required when not using --dry-run.",
            file=sys.stderr,
        )
        return 1
    if args.archive_current and not (env.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip():
        print(
            "Error: ANTIGRAVITY_CONVERSATION_ID is required with --archive-current.",
            file=sys.stderr,
        )
        return 1

    try:
        created = _post_json(plan["endpoint"], csrf, plan["createRequest"])
        out: dict[str, Any] = {"created": created}
        if args.archive_current:
            archived = _post_json(plan["archiveEndpoint"], csrf, plan["archiveRequest"])
            out["archived"] = archived
        print(json.dumps(out, indent=2))
        return 0
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        print(f"HTTP {exc.code} error calling ConversationService: {detail}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"Connection error calling ConversationService: {exc.reason}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
