#!/usr/bin/env python3
"""LCW1 bounded selective reader for large logs, transcripts, and PDFs.

Zero third-party Python dependencies (optional `pdftotext` subprocess for PDFs).
Hard-caps windowed chunks and search outputs to <= 8,000 characters.
"""

from __future__ import annotations

import argparse
import bisect
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any

MAX_LIMIT = 8000
PDFTOTEXT_TIMEOUT_SECS = 15


def clamp_limit(limit: int) -> int:
    return max(1, min(limit, MAX_LIMIT))


def parse_pages(spec: str | None) -> tuple[int, int] | None:
    if not spec:
        return None
    s = spec.strip()
    m = re.match(r"^(\d+)(?:\s*-\s*(\d+))?$", s)
    if not m:
        raise ValueError(f"Invalid --pages specification '{spec}'; expected START-END or N.")
    start = int(m.group(1))
    end = int(m.group(2) or start)
    if start < 1 or end < start:
        raise ValueError(f"Invalid --pages range '{spec}'; expected 1 <= START <= END.")
    return start, end


def _find_pdftotext() -> str | None:
    found = shutil.which("pdftotext")
    if found:
        return found
    fallback = "/usr/bin/pdftotext"
    if os.path.isfile(fallback) and os.access(fallback, os.X_OK):
        return fallback
    return None


def _extract_pdf_text(path: pathlib.Path, pages: tuple[int, int] | None) -> str:
    exe = _find_pdftotext()
    if not exe:
        raise RuntimeError(
            "pdftotext binary not found on PATH or at /usr/bin/pdftotext; install poppler to read PDFs."
        )
    cmd = [exe, "-enc", "UTF-8"]
    if pages is not None:
        cmd.extend(["-f", str(pages[0]), "-l", str(pages[1])])
    cmd.extend([str(path), "-"])
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PDFTOTEXT_TIMEOUT_SECS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"pdftotext timed out after {PDFTOTEXT_TIMEOUT_SECS}s on {path}") from exc

    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"pdftotext failed on {path}: {err}")
    return proc.stdout


def _summarize_transcript(path: pathlib.Path) -> str:
    lines_out: list[str] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, raw in enumerate(fh, start=1):
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                lines_out.append(f"[line {idx} | raw] {stripped[:160]}")
                continue

            if not isinstance(obj, dict):
                lines_out.append(f"[line {idx}] {str(obj)[:160]}")
                continue

            step = obj.get("step_index", idx)
            rec_type = obj.get("type") or obj.get("role") or obj.get("source") or "RECORD"

            tokens = 0
            if any(k in obj for k in ("input_tokens", "cache_read_tokens", "output_tokens")):
                tokens = (
                    int(obj.get("input_tokens") or 0)
                    + int(obj.get("cache_read_tokens") or 0)
                    + int(obj.get("output_tokens") or 0)
                )

            parts: list[str] = []
            tool_calls = obj.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                names = [
                    str(tc.get("name") or tc.get("function", {}).get("name") or "?")
                    for tc in tool_calls
                    if isinstance(tc, dict)
                ]
                if names:
                    parts.append("tools=" + ",".join(names[:6]))

            content = obj.get("content") or obj.get("text") or ""
            if isinstance(content, list):
                content = " ".join(
                    str(item.get("text", "")) if isinstance(item, dict) else str(item)
                    for item in content
                )
            if isinstance(content, str) and content.strip():
                compact = " ".join(content.split())
                parts.append(compact[:160] + ("..." if len(compact) > 160 else ""))

            tok_label = f" | tok={tokens}" if tokens > 0 else ""
            body = " | ".join(parts) if parts else "(empty)"
            lines_out.append(f"[step {step} | {rec_type}{tok_label}] {body}")

    return "\n".join(lines_out) + ("\n" if lines_out else "")


def load_text_source(
    path: pathlib.Path, pages: tuple[int, int] | None, transcript_summary: bool
) -> str:
    if transcript_summary:
        return _summarize_transcript(path)
    if path.suffix.lower() == ".pdf":
        return _extract_pdf_text(path, pages)
    return path.read_text(encoding="utf-8", errors="replace")


def read_window(
    content: str, source: pathlib.Path, offset: int, limit: int
) -> dict[str, Any]:
    total = len(content)
    clamped_limit = clamp_limit(limit)
    start = max(0, min(offset, total))
    end = min(start + clamped_limit, total)
    eof = end >= total
    next_off = "EOF" if eof else str(end)
    header = (
        f"[chars {start}..{end} of {total} | next_offset={next_off} "
        f"| eof={'true' if eof else 'false'} | source={source}]"
    )
    return {
        "source": str(source),
        "offset": start,
        "end": end,
        "total_chars": total,
        "next_offset": None if eof else end,
        "eof": eof,
        "header": header,
        "content": content[start:end],
    }


def _line_starts(content: str) -> list[int]:
    starts = [0]
    for m in re.finditer(r"\n", content):
        starts.append(m.end())
    return starts


def search_content(
    content: str,
    source: pathlib.Path,
    pattern: str,
    ignore_case: bool = False,
    context: int = 80,
    max_matches: int = 20,
) -> dict[str, Any]:
    flags = re.MULTILINE | (re.IGNORECASE if ignore_case else 0)
    try:
        regex = re.compile(pattern, flags)
    except re.error as exc:
        raise ValueError(f"Invalid regex '{pattern}': {exc}") from exc

    starts = _line_starts(content)
    lines = content.splitlines()
    matches: list[dict[str, Any]] = []
    total_found = 0
    truncated = False

    header = f"[search={pattern!r} | source={source} | total_chars={len(content)}]"
    rendered_blocks: list[str] = [header]
    running_len = len(header) + 1
    cap = MAX_LIMIT - 120  # Reserve room for truncation notice if triggered.

    for m in regex.finditer(content):
        total_found += 1
        if len(matches) >= max(1, max_matches):
            truncated = True
            break

        char_off = m.start()
        line_idx = bisect.bisect_right(starts, char_off) - 1
        line_num = line_idx + 1

        ctx = max(0, context)
        if ctx <= 5 and lines:
            # Small --context values behave cleanly as +/- N lines; larger values as char window.
            lo = max(0, line_idx - ctx)
            hi = min(len(lines), line_idx + ctx + 1)
            snippet = "\n".join(lines[lo:hi])
        else:
            s_lo = max(0, m.start() - ctx)
            s_hi = min(len(content), m.end() + ctx)
            snippet = content[s_lo:s_hi]

        if len(snippet) > 600:
            snippet = snippet[:600] + "..."

        block = f"[match {len(matches) + 1} | line={line_num} | char={char_off}]\n{snippet}"
        if running_len + len(block) + 2 > cap:
            truncated = True
            break

        matches.append(
            {
                "index": len(matches) + 1,
                "line": line_num,
                "char_offset": char_off,
                "match": m.group(0),
                "snippet": snippet,
            }
        )
        rendered_blocks.append(block)
        running_len += len(block) + 2

    if truncated:
        rendered_blocks.append(
            f"[truncated at <= {MAX_LIMIT} chars; narrow --search or use --offset/--pages]"
        )
    elif not matches:
        rendered_blocks.append("[0 matches]")

    rendered = "\n".join(rendered_blocks)[:MAX_LIMIT]
    return {
        "source": str(source),
        "pattern": pattern,
        "matches_shown": len(matches),
        "truncated": truncated,
        "matches": matches,
        "rendered": rendered,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bounded LCW1 reader (<=8000 chars) for text, JSONL transcripts, and PDFs."
    )
    parser.add_argument("path", help="File path to read or search")
    parser.add_argument("--offset", type=int, default=0, help="Starting char offset (default 0)")
    parser.add_argument(
        "--limit",
        type=int,
        default=MAX_LIMIT,
        help=f"Max chars to return, hard-clamped to [1, {MAX_LIMIT}]",
    )
    parser.add_argument("--search", default=None, help="Regex search pattern")
    parser.add_argument("--ignore-case", action="store_true", help="Case-insensitive regex search")
    parser.add_argument(
        "--context",
        type=int,
        default=80,
        help="Context around search match (<=5: lines; >5: chars; default 80)",
    )
    parser.add_argument("--max-matches", type=int, default=20, help="Max search matches (default 20)")
    parser.add_argument("--pages", default=None, help="PDF page range START-END (1-indexed)")
    parser.add_argument(
        "--transcript-summary",
        action="store_true",
        help="Render compact turn-by-turn summary from a JSONL transcript",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    target = pathlib.Path(args.path).resolve()
    if not target.is_file():
        print(f"Error: file not found: {target}", file=sys.stderr)
        return 2

    try:
        pages = parse_pages(args.pages)
        content = load_text_source(target, pages, args.transcript_summary)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.search is not None:
        try:
            res = search_content(
                content,
                target,
                args.search,
                ignore_case=args.ignore_case,
                context=args.context,
                max_matches=args.max_matches,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            payload = dict(res)
            payload.pop("rendered", None)
            out = json.dumps(payload, indent=2)
            if len(out) > MAX_LIMIT:
                # Trim matches to keep JSON strictly <= 8000 chars.
                while payload["matches"] and len(json.dumps(payload, indent=2)) > MAX_LIMIT:
                    payload["matches"].pop()
                    payload["matches_shown"] = len(payload["matches"])
                    payload["truncated"] = True
                out = json.dumps(payload, indent=2)
            print(out)
        else:
            print(res["rendered"])
        return 0

    win = read_window(content, target, args.offset, args.limit)
    if args.json:
        print(json.dumps(win, indent=2))
    else:
        print(win["header"])
        if win["content"]:
            print(win["content"], end="" if win["content"].endswith("\n") else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
