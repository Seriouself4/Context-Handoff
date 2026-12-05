#!/usr/bin/env python3
"""Two-tier EoCC context guard and LCW2->LCW1 PreToolUse read guard.

Zero external dependencies (Python 3.10+ stdlib only). Fails open ("{}" + exit 0)
on malformed payloads or I/O errors to keep the agent loop unblocked.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shlex
import sys
import time
from typing import Any

DEFAULT_TOTAL_LIMIT = 60000
DEFAULT_THRESHOLD = 45000
DEFAULT_HARD_REWARN_STEP = 15000

REGIME_PRESETS: dict[str, tuple[int, int]] = {
    "60k/45k": (60000, 45000),
    "48k/36k": (48000, 36000),
    "32k/24k": (32000, 24000),
}

_REGIME_RE = re.compile(r"^\s*(\d+)\s*([kK]?)\s*/\s*(\d+)\s*([kK]?)\s*$")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page(?![A-Za-z0-9_])")
_PDF_COUNT_RE = re.compile(rb"/Count\s+(\d+)")

READ_TOOLS = {"read_file", "view_file", "Read"}
_READ_TOOLS = frozenset({"read_file", "view_file", "read"})
_TIER2_WRITE_TOOLS = frozenset({"write_file", "write_to_file", "write"})
_TIER2_BLOCKED_TOOLS = (
    _READ_TOOLS
    | _TIER2_WRITE_TOOLS
    | frozenset(
        {
            "edit_file",
            "edit",
            "replace_file_content",
            "multi_replace_file_content",
            "replace",
            "run_command",
            "bash",
            "run_shell_command",
        }
    )
)
TEXT_HEAD_BYTES = 16384
MAX_SAFE_LINES = 200
MAX_SAFE_CHARS = 8000


def _parse_positive_int(raw: str | None) -> int | None:
    if not raw:
        return None
    try:
        val = int(raw.strip())
        return val if val > 0 else None
    except ValueError:
        return None


def resolve_regime() -> tuple[int, int, int]:
    """Resolve (total_limit, compaction_threshold, reset_below) from env."""
    total_limit = DEFAULT_TOTAL_LIMIT
    threshold = DEFAULT_THRESHOLD

    regime_raw = (os.environ.get("EOCC_REGIME") or "").strip().lower()
    if regime_raw:
        if regime_raw in REGIME_PRESETS:
            total_limit, threshold = REGIME_PRESETS[regime_raw]
        else:
            m = _REGIME_RE.match(regime_raw)
            if m:
                t_val = int(m.group(1)) * (1000 if m.group(2) else 1)
                c_val = int(m.group(3)) * (1000 if m.group(4) else 1)
                if t_val > 0 and c_val > 0:
                    total_limit, threshold = t_val, c_val

    env_total = _parse_positive_int(os.environ.get("EOCC_TOTAL_LIMIT"))
    env_thresh = _parse_positive_int(os.environ.get("EOCC_TOKEN_THRESHOLD"))

    if env_total is not None:
        total_limit = env_total
    if env_thresh is not None:
        threshold = env_thresh
        if env_total is None:
            total_limit = max(total_limit, int(threshold * 4 / 3))

    if threshold > total_limit:
        threshold = total_limit

    reset_below = int(threshold * 0.8)
    return total_limit, threshold, reset_below


def _sum_usage_dict(usage: dict[str, Any]) -> int:
    """Sum token counts from Antigravity, Claude Code, or Gemini CLI usage dicts."""
    # Gemini CLI `tokens` object includes `total` alongside components.
    if "total" in usage and isinstance(usage.get("total"), (int, float)):
        tot = int(usage["total"] or 0)
        if tot > 0:
            return tot
    if "totalTokenCount" in usage and isinstance(usage.get("totalTokenCount"), (int, float)):
        tot = int(usage["totalTokenCount"] or 0)
        if tot > 0:
            return tot

    keys = (
        "input_tokens",
        "cache_read_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "output_tokens",
        "inputTokens",
        "cacheReadTokens",
        "outputTokens",
        "input",
        "cached",
        "thoughts",
        "output",
        "tool",
        "promptTokenCount",
        "candidatesTokenCount",
        "thoughtsTokenCount",
    )
    total = 0
    for k in keys:
        val = usage.get(k)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            total += int(val)
    return total


def _extract_tokens_from_obj(obj: Any) -> int:
    if not isinstance(obj, dict):
        return 0

    # Antigravity PLANNER_RESPONSE records have top-level additive token fields.
    if any(k in obj for k in ("input_tokens", "cache_read_tokens", "output_tokens")):
        top_total = (
            int(obj.get("input_tokens") or 0)
            + int(obj.get("cache_read_tokens") or 0)
            + int(obj.get("output_tokens") or 0)
        )
        if top_total > 0:
            return top_total

    # Claude Code transcript: message.usage or top-level usage.
    msg = obj.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("usage"), dict):
        tot = _sum_usage_dict(msg["usage"])
        if tot > 0:
            return tot

    for container_key in ("usage", "tokens", "usageMetadata"):
        sub = obj.get(container_key)
        if isinstance(sub, dict):
            tot = _sum_usage_dict(sub)
            if tot > 0:
                return tot

    # Gemini CLI session JSON may contain a `messages` array.
    messages = obj.get("messages")
    if isinstance(messages, list):
        for item in reversed(messages):
            tot = _extract_tokens_from_obj(item)
            if tot > 0:
                return tot

    return 0


def _regex_fallback_tokens(tail_text: str) -> int:
    """Fallback for pretty-printed JSON tails (e.g., Gemini CLI session files)."""
    # Scan JSON blocks for tokens / usageMetadata / usage in reverse order.
    block_pattern = re.compile(
        r'"(?:tokens|usageMetadata|usage)"\s*:\s*\{([^{}]*)\}', re.DOTALL
    )
    matches = list(block_pattern.finditer(tail_text))
    for m in reversed(matches):
        try:
            parsed = json.loads("{" + m.group(1) + "}")
        except json.JSONDecodeError:
            continue
        tot = _sum_usage_dict(parsed)
        if tot > 0:
            return tot

    # Last-resort single-field scan on truncated tail.
    for pat in (
        r'"totalTokenCount"\s*:\s*(\d+)',
        r'"total"\s*:\s*(\d+)',
        r'"input_tokens"\s*:\s*(\d+)',
    ):
        found = re.findall(pat, tail_text)
        for raw in reversed(found):
            val = int(raw)
            if val > 0:
                return val
    return 0


def latest_active_tokens(transcript_path: str, tail_bytes: int = 65536) -> int:
    """O(1) bounded tail-read returning the latest positive active token total."""
    if not transcript_path or not os.path.isfile(transcript_path):
        return 0
    try:
        size = os.path.getsize(transcript_path)
        if size <= 0:
            return 0
        with open(transcript_path, "rb") as fh:
            if size > tail_bytes:
                fh.seek(size - tail_bytes)
                raw = fh.read(tail_bytes)
                nl = raw.find(b"\n")
                if nl != -1:
                    raw = raw[nl + 1 :]
            else:
                raw = fh.read(tail_bytes)
    except OSError:
        return 0

    text = raw.decode("utf-8", errors="ignore")
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if not stripped or not stripped.startswith("{"):
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        tot = _extract_tokens_from_obj(obj)
        if tot > 0:
            return tot

    if size <= tail_bytes:
        try:
            whole = json.loads(text)
            tot = _extract_tokens_from_obj(whole)
            if tot > 0:
                return tot
        except json.JSONDecodeError:
            pass

    return _regex_fallback_tokens(text)


def resolve_state_dir() -> pathlib.Path:
    candidates: list[pathlib.Path] = []
    env_dir = (os.environ.get("EOCC_STATE_DIR") or "").strip()
    if env_dir:
        candidates.append(pathlib.Path(env_dir))
    plugin_data = (os.environ.get("PLUGIN_DATA") or "").strip()
    if plugin_data:
        candidates.append(pathlib.Path(plugin_data) / "eocc-state")
    candidates.append(pathlib.Path.home() / ".cache" / "context-handoff" / "eocc-state")
    candidates.append(pathlib.Path("/tmp") / "context-handoff-eocc-state")

    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            return cand
        except OSError:
            continue
    return pathlib.Path("/tmp")


def _state_file(state_dir: pathlib.Path, conv_id: str) -> pathlib.Path:
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", conv_id)[:120] or "default"
    return state_dir / f"{safe_id}.json"


def _resolve_hard_rewarn_step() -> int:
    """Resolve token delta before re-warning in `hard_warned` state (0 disables)."""
    raw = os.environ.get("EOCC_HARD_REWARN_STEP")
    if raw is None or not raw.strip():
        return DEFAULT_HARD_REWARN_STEP
    try:
        val = int(raw.strip())
        return val if val > 0 else 0
    except ValueError:
        return DEFAULT_HARD_REWARN_STEP


def _read_state_json(path: pathlib.Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return None


def _read_state_record(path: pathlib.Path) -> tuple[str, int]:
    data = _read_state_json(path)
    if data is not None:
        try:
            state = data.get("state")
            if state in ("idle", "soft_warned", "hard_warned"):
                raw_warned = data.get("last_warned_tokens")
                if raw_warned is None:
                    raw_warned = data.get("tokens")
                warned_tokens = int(raw_warned) if isinstance(raw_warned, (int, float)) else 0
                return state, max(0, warned_tokens)
        except (AttributeError, ValueError, TypeError):
            pass
    return "idle", 0


def _read_state(path: pathlib.Path) -> str:
    state, _ = _read_state_record(path)
    return state


def _write_state_atomic(
    path: pathlib.Path,
    state: str,
    tokens: int,
    threshold: int,
    total_limit: int,
    last_warned_tokens: int | None = None,
) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    payload = {
        "state": state,
        "tokens": tokens,
        "last_warned_tokens": tokens if last_warned_tokens is None else last_warned_tokens,
        "threshold": threshold,
        "total_limit": total_limit,
        "updated_at": round(time.time(), 3),
    }
    try:
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def detect_host(payload: dict[str, Any], requested: str) -> str:
    if requested in ("agy", "claude", "gemini"):
        return requested
    hook_snake = str(payload.get("hook_event_name") or "")
    if hook_snake in ("BeforeAgent", "BeforeTool") or os.environ.get("GEMINI_PROJECT_DIR"):
        return "gemini"
    if hook_snake in ("UserPromptSubmit",) or "session_id" in payload or os.environ.get("CLAUDE_PROJECT_DIR"):
        if "toolCall" not in payload and "conversationId" not in payload:
            return "claude"
    if "conversationId" in payload or "transcriptPath" in payload or "toolCall" in payload:
        return "agy"
    if "hook_event_name" in payload:
        return "claude"
    return "agy"


def _is_pre_tool_event(payload: dict[str, Any]) -> bool:
    ev = str(payload.get("hookEventName") or payload.get("hook_event_name") or "")
    if ev in ("PreToolUse", "BeforeTool"):
        return True
    return "toolCall" in payload or "tool_name" in payload


def _is_pre_invocation_event(payload: dict[str, Any]) -> bool:
    ev = str(payload.get("hookEventName") or payload.get("hook_event_name") or "")
    if ev in ("PreInvocation", "UserPromptSubmit", "BeforeAgent"):
        return True
    return not _is_pre_tool_event(payload)


def _format_eocc_output(
    host: str, payload: dict[str, Any], tier: str, tokens: int, threshold: int, total_limit: int
) -> dict[str, Any]:
    if tier == "hard":
        step = _resolve_hard_rewarn_step()
        tier2_note = (
            f" Continuing past +{step:,} ({total_limit + step:,}) triggers the Tier-2 PreToolUse circuit breaker."
            if step > 0
            else ""
        )
        badge = (
            f"> **EoCC Hard Limit** `{tokens:,} / {total_limit:,}` tokens — "
            "pause new edits and relay via `context-handoff`."
        )
        msg = (
            f"[EoCC Hard Limit: {tokens:,} tokens >= {total_limit:,} total limit (soft {threshold:,})] "
            "If you are ready to deliver the final answer with no more tool calls, finish directly. "
            "Otherwise, stop new edits/exploration immediately and compile a compact `context-handoff` brief (~300-600 words): "
            "(1) Root/coordinator: do NOT ask the user to /clear—call "
            '`invoke_subagent(TypeName="self", Model="pro", Workspace="inherit", Prompt=<compact handoff brief>)` '
            "(or native `Task`/subagent tool on non-AGY hosts) and stop root tool calls immediately "
            '(`Model="pro"` prevents `Orchestrator (Carbon)` downgrade to `hydrogen-high`).'
            f"{tier2_note} "
            "(2) Subagent: return the handoff brief directly to your parent agent as your final message for auto-respawn."
        )
    else:
        badge = (
            f"> **EoCC Soft Threshold** `{tokens:,} / {threshold:,}` tokens "
            f"(limit `{total_limit:,}`) — wrap current step or relay via `context-handoff`."
        )
        msg = (
            f"[EoCC Soft Compaction: {tokens:,} tokens >= {threshold:,} threshold (hard limit {total_limit:,})] "
            "Wrap up only the immediate in-flight step if nearly complete; otherwise pause new multi-step work "
            "and prepare a compact `context-handoff` brief (~300-600 words) to relay cleanly to a fresh subagent "
            '(`invoke_subagent(TypeName="self", Model="pro", Workspace="inherit")` on root AGY, `Task`/subagent on other hosts, '
            "or return brief to parent if you are a subagent). "
            'Coordinators: delegate code reads (`research`, `Model="flash"`) and leaf phase edits '
            '(`self`, `Workspace="inherit"`, `<=200`-word replies) to stay under 45K, or relay cleanly before 60K.'
        )

    if host == "agy":
        # Note: Antigravity CLI's PreInvocation hook runner currently panics in
        # proto_utils.go when systemMessage.metadata contains string map entries
        # ("type mismatch: cannot convert string to message"), silently dropping
        # the entire injectSteps payload. Keep metadata omitted by default and
        # opt-in via EOCC_AGY_USER_MARKDOWN=1 once fixed upstream.
        sys_msg: dict[str, Any] = {"systemMessage": msg}
        if os.environ.get("EOCC_AGY_USER_MARKDOWN") == "1":
            sys_msg["metadata"] = {"user_markdown": badge}
        return {"injectSteps": [{"systemMessage": sys_msg}]}

    event_name = str(
        payload.get("hook_event_name")
        or ("BeforeAgent" if host == "gemini" else "UserPromptSubmit")
    )
    return {
        "hookSpecificOutput": {
            "hookEventName": event_name,
            "additionalContext": msg,
        }
    }


def _handle_pre_invocation(payload: dict[str, Any], host: str) -> dict[str, Any]:
    conv_id = str(
        payload.get("conversationId")
        or payload.get("session_id")
        or payload.get("sessionId")
        or ""
    ).strip()
    transcript = str(
        payload.get("transcriptPath") or payload.get("transcript_path") or ""
    ).strip()
    if not conv_id or not transcript:
        return {}

    total_limit, threshold, reset_below = resolve_regime()
    tokens = latest_active_tokens(transcript)

    state_dir = resolve_state_dir()
    state_path = _state_file(state_dir, conv_id)
    prev_state, prev_warned_tokens = _read_state_record(state_path)

    if tokens < reset_below:
        if prev_state != "idle":
            _write_state_atomic(
                state_path, "idle", tokens, threshold, total_limit, last_warned_tokens=0
            )
        return {}

    if tokens >= total_limit:
        rewarn_step = _resolve_hard_rewarn_step()
        should_warn = prev_state != "hard_warned" or (
            rewarn_step > 0 and tokens >= prev_warned_tokens + rewarn_step
        )
        if should_warn:
            _write_state_atomic(
                state_path, "hard_warned", tokens, threshold, total_limit, last_warned_tokens=tokens
            )
            return _format_eocc_output(host, payload, "hard", tokens, threshold, total_limit)
        return {}

    if tokens >= threshold:
        if prev_state == "idle":
            _write_state_atomic(
                state_path, "soft_warned", tokens, threshold, total_limit, last_warned_tokens=tokens
            )
            return _format_eocc_output(host, payload, "soft", tokens, threshold, total_limit)
        return {}

    return {}


def _selective_read_path(payload: dict[str, Any] | None = None) -> str:
    return str(pathlib.Path(__file__).resolve().with_name("selective_read.py"))


def _is_handoff_latest_path(raw_path: str, payload: dict[str, Any]) -> bool:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False
    candidate = raw_path.strip()
    base = ""
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        base = cwd.strip()
    else:
        workspaces = payload.get("workspacePaths")
        if isinstance(workspaces, list):
            for ws in workspaces:
                if isinstance(ws, str) and ws.strip():
                    base = ws.strip()
                    break
    if not os.path.isabs(candidate) and base:
        candidate = os.path.join(base, candidate)
    norm = os.path.normpath(candidate)
    parts = pathlib.Path(norm).parts
    return len(parts) >= 3 and parts[-3:] == (".agents", "handoffs", "latest.md")


def _resolve_pre_tool_tokens(payload: dict[str, Any]) -> int:
    conversation_id = (
        payload.get("conversationId")
        or payload.get("conversation_id")
        or payload.get("session_id")
    )
    transcript_path = payload.get("transcriptPath") or payload.get("transcript_path")
    state_dir = resolve_state_dir()
    record = (
        _read_state_json(_state_file(state_dir, str(conversation_id)))
        if conversation_id
        else None
    )
    raw_tokens = record.get("tokens") if isinstance(record, dict) else None
    state_tokens = (
        int(raw_tokens)
        if isinstance(raw_tokens, (int, float)) and not isinstance(raw_tokens, bool)
        else None
    )
    total_limit, _, _ = resolve_regime()
    step = _resolve_hard_rewarn_step()
    tier2_limit = total_limit + step

    if state_tokens is not None:
        if state_tokens >= tier2_limit:
            return state_tokens
        if isinstance(record, dict) and record.get("state") == "hard_warned" and transcript_path:
            tail = latest_active_tokens(str(transcript_path))
            return max(state_tokens, tail or 0)
        return state_tokens

    if transcript_path:
        return latest_active_tokens(str(transcript_path)) or 0
    return 0


def _allow_tool(host: str) -> dict[str, Any]:
    if host == "claude":
        return {}
    return {"decision": "allow"}


def _deny_tool(host: str, reason: str) -> dict[str, Any]:
    if host == "claude":
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    return {"decision": "deny", "reason": reason}


def _is_pdf_multipage_or_oversized(path: str, size: int, pdf_max_bytes: int) -> tuple[bool, str]:
    if size > pdf_max_bytes:
        return True, f"size {size:,} bytes exceeds {pdf_max_bytes:,}-byte PDF limit"
    try:
        with open(path, "rb") as fh:
            data = fh.read(pdf_max_bytes + 1)
    except OSError:
        return False, ""

    page_objs = len(_PDF_PAGE_RE.findall(data))
    counts = [int(c) for c in _PDF_COUNT_RE.findall(data)]
    max_count = max(counts, default=0)
    if page_objs > 1 or max_count > 1:
        pages_hint = max(page_objs, max_count)
        return True, f"multi-page PDF (~{pages_hint} pages)"
    return False, ""


def _inspect_text_bounds(path: str) -> tuple[bool, int]:
    """Return (is_giant_single_line, safe_end_line) from the first 16 KB."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(TEXT_HEAD_BYTES)
    except OSError:
        return False, MAX_SAFE_LINES

    if not head:
        return False, 1

    raw_lines = head.splitlines(keepends=True)
    if len(raw_lines[0]) > MAX_SAFE_CHARS:
        return True, 1

    total_chars = 0
    safe_lines = 0
    for raw_line in raw_lines[:MAX_SAFE_LINES]:
        line_chars = len(raw_line.decode("utf-8", errors="replace"))
        if safe_lines > 0 and total_chars + line_chars > MAX_SAFE_CHARS:
            break
        total_chars += line_chars
        safe_lines += 1
        if total_chars >= MAX_SAFE_CHARS:
            break

    return False, max(1, safe_lines)


def _handle_pre_tool_use(payload: dict[str, Any], host: str) -> dict[str, Any]:
    if "toolCall" in payload and isinstance(payload.get("toolCall"), dict):
        tool_call = payload["toolCall"]
        tool_name = str(tool_call.get("name") or "").strip().lower()
        tool_args = tool_call.get("args") or {}
    else:
        tool_name = str(payload.get("tool_name") or "").strip().lower()
        tool_args = payload.get("tool_input") or {}

    if not isinstance(tool_args, dict):
        tool_args = {}

    # Step A: Tier-2 Circuit Breaker (before LCW1 read checks).
    if tool_name in _TIER2_BLOCKED_TOOLS and os.environ.get("EOCC_ALLOW_PAST_HARD") != "1":
        hard_rewarn_step = _resolve_hard_rewarn_step()
        if hard_rewarn_step > 0:
            total_limit, _, _ = resolve_regime()
            tier2_limit = total_limit + hard_rewarn_step
            tokens = _resolve_pre_tool_tokens(payload)
            if tokens >= tier2_limit:
                raw_target = next(
                    (
                        tool_args.get(k)
                        for k in ("Path", "AbsolutePath", "TargetFile", "file_path", "path")
                        if tool_args.get(k)
                    ),
                    None,
                )
                if (
                    tool_name in _TIER2_WRITE_TOOLS
                    and raw_target
                    and _is_handoff_latest_path(str(raw_target), payload)
                ):
                    return _allow_tool(host)
                reason = (
                    f"EoCC Tier-2 circuit breaker blocked '{tool_name}' at {tokens:,} tokens "
                    f"(>= {tier2_limit:,} = {total_limit:,} hard limit + {hard_rewarn_step:,} grace). "
                    "Stop editing/reading/running commands and relay immediately: root/coordinator calls "
                    'invoke_subagent(TypeName="self", Model="pro", Workspace="inherit", Prompt=<handoff brief>) '
                    "and stops; subagents return a compact handoff brief to their parent; or write "
                    ".agents/handoffs/latest.md for explicit user handoff. (Emergency override: EOCC_ALLOW_PAST_HARD=1)"
                )
                return _deny_tool(host, reason)

    # Step B: Only read tools proceed to LCW1 read checks.
    if tool_name not in _READ_TOOLS:
        return _allow_tool(host)

    if os.environ.get("EOCC_ALLOW_RAW_READ") == "1":
        return _allow_tool(host)

    raw_path = (
        tool_args.get("Path")
        or tool_args.get("AbsolutePath")
        or tool_args.get("file_path")
        or tool_args.get("path")
        or ""
    )
    if not isinstance(raw_path, str) or not raw_path.strip():
        return _allow_tool(host)

    path = raw_path.strip()
    cwd = payload.get("cwd")
    if not os.path.isabs(path) and isinstance(cwd, str) and cwd.strip():
        path = os.path.normpath(os.path.join(cwd.strip(), path))

    if not os.path.isfile(path):
        return _allow_tool(host)

    try:
        size = os.path.getsize(path)
    except OSError:
        return _allow_tool(host)

    sel_read = shlex.quote(_selective_read_path(payload))
    quoted_target = shlex.quote(str(path))

    if path.lower().endswith(".pdf"):
        pdf_max = _parse_positive_int(os.environ.get("EOCC_PDF_MAX_BYTES")) or 204800
        oversized, why = _is_pdf_multipage_or_oversized(path, size, pdf_max)
        if not oversized:
            return _allow_tool(host)
        reason = (
            f"LCW2->LCW1 guard blocked raw PDF read on {path} ({size:,} bytes). "
            "Do not bypass with pdftotext in shell. "
            f"Run: python3 {sel_read} {quoted_target} --pages 1-5 --offset 0 --limit 8000 "
            '(or add --search "<term>"). Override only if explicitly required: EOCC_ALLOW_RAW_READ=1.'
        )
        return _deny_tool(host, reason)

    if host == "agy":
        has_bounds = any(
            tool_args.get(k) is not None for k in ("StartLine", "EndLine", "ByteOffset")
        )
    else:
        has_bounds = any(tool_args.get(k) is not None for k in ("offset", "limit"))

    if has_bounds:
        return _allow_tool(host)

    text_max = _parse_positive_int(os.environ.get("EOCC_TEXT_MAX_BYTES")) or 32768
    if size <= text_max:
        return _allow_tool(host)

    giant_single_line, safe_end_line = _inspect_text_bounds(path)
    if giant_single_line:
        reason = (
            f"LCW2->LCW1 guard blocked unbounded read on minified/single-line/JSONL file {path} ({size:,} bytes). "
            f"Run: python3 {sel_read} {quoted_target} --transcript-summary or "
            f'python3 {sel_read} {quoted_target} --search "<pattern>" --limit 8000. '
            "Override only if explicitly required: EOCC_ALLOW_RAW_READ=1."
        )
        return _deny_tool(host, reason)

    sr = _selective_read_path(payload)
    if host == "agy":
        return {
            "decision": "allow",
            "reason": (
                f"LCW2->LCW1 guard bounded unbounded read ({size:,} bytes) to lines 1..{safe_end_line} "
                f"(<= {MAX_SAFE_CHARS} chars). Use {sr} for larger windows or regex search."
            ),
            "overwrite": {"StartLine": 1, "EndLine": safe_end_line},
        }

    if host == "claude":
        updated = dict(tool_args)
        updated["offset"] = 1
        updated["limit"] = safe_end_line
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": (
                    f"LCW2->LCW1 guard bounded unbounded Read ({size:,} bytes) to lines 1..{safe_end_line}."
                ),
                "updatedInput": updated,
            }
        }

    # Gemini CLI BeforeTool: suggest bounded offset/limit or selective_read.py.
    reason = (
        f"LCW2->LCW1 guard blocked unbounded Read ({size:,} bytes). "
        f'Retry with offset=1, limit={safe_end_line} or run: python3 {sr} "{path}" --offset 0 --limit 8000 '
        f'(or --search "<pattern>"). Set EOCC_ALLOW_RAW_READ=1 to bypass.'
    )
    return _deny_tool(host, reason)


def process_payload(
    payload: dict[str, Any], host_arg: str = "auto", event_arg: str = "auto"
) -> dict[str, Any]:
    host = detect_host(payload, host_arg)
    if event_arg == "PreToolUse" or (event_arg == "auto" and _is_pre_tool_event(payload)):
        return _handle_pre_tool_use(payload, host)
    if event_arg == "PreInvocation" or (
        event_arg == "auto" and _is_pre_invocation_event(payload)
    ):
        return _handle_pre_invocation(payload, host)
    return {}


def _fail_open_output(raw_stdin: str, event_arg: str, host_arg: str) -> dict[str, Any]:
    if host_arg == "claude":
        return {}
    if event_arg == "PreToolUse":
        return {"decision": "allow"}
    if event_arg == "auto" and any(
        marker in raw_stdin for marker in ('"PreToolUse"', '"BeforeTool"', '"toolCall"')
    ):
        return {"decision": "allow"}
    return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EoCC context & LCW2->LCW1 read guard")
    parser.add_argument(
        "--host",
        choices=("auto", "agy", "claude", "gemini"),
        default="auto",
        help="Target host hook contract",
    )
    parser.add_argument(
        "--event",
        choices=("auto", "PreInvocation", "PreToolUse"),
        default="auto",
        help="Explicit lifecycle event hint for fail-open defaults",
    )
    args, _ = parser.parse_known_args(argv)

    raw = ""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            print(json.dumps(_fail_open_output(raw, args.event, args.host)))
            return 0
    except Exception:
        print(json.dumps(_fail_open_output(raw, args.event, args.host)))
        return 0

    try:
        result = process_payload(payload, args.host, args.event)
        print(json.dumps(result))
    except Exception:
        print(json.dumps(_fail_open_output(raw, args.event, args.host)))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("{}")
        raise SystemExit(0)
