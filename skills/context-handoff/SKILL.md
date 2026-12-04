---
name: context-handoff
description: >-
  Generate compact, drift-free fresh-context handoff briefs and bounded selective-reading workflows
  based on NVIDIA's "You don't need long context" (arXiv:2611.05306). Use when handing off work,
  resetting a long chat, preparing a prompt for next upgrades, or handling EoCC context limits.
license: CC-BY-NC-SA-4.0
---

# Context Handoff

Generate a concise (~300–600 words), forward-looking execution brief so a **fresh-context agent** can continue remaining work or next upgrades without inheriting a bloated conversation transcript.

## Operating Rules

1. **Stop new work immediately:** On an EoCC hard stop or explicit handoff request, do **not** edit code, run builds, or continue exploring in the current context. Only run a quick read-only check if needed to confirm an exact file path.
2. **Write a forward-looking execution brief, not a narrative summary:** Keep only facts needed for remaining work (Appendix A & G of `arXiv:2611.05306v1`). Use tight bullets, exact file paths, and observed outputs instead of pasting large files or diffs.
3. **Prevent multi-compaction drift:** Preserve a **verbatim or near-verbatim** copy of the original task and user steering preferences—or point directly to an immutable `specs/<task-slug>-gscv.md` anchor. Never paraphrase away constraints across chained handoffs.
4. **Separate verified facts from assumptions:** Explicitly mark what was directly observed (commands run, tests passed/failed, file contents read) vs. what remains unverified or assumed.
5. **Use bounded LCW1 retrieval pointers:** Never paste raw logs, transcripts, or multi-page PDFs into the brief. Provide narrow `./scripts/selective_read.py` or `rg` commands instead (see [LCW1 Selective Reading](#lcw1-selective-reading)).

## Host-Adaptive Delivery Matrix

| Trigger / Situation | Antigravity (AGY) | Claude Code / Gemini CLI / Codex |
| :--- | :--- | :--- |
| **Auto EoCC trigger (root turn, work remains)** | Do **not** ask the user to `/clear`. Call `invoke_subagent(TypeName="self", Workspace="inherit", Prompt=<brief>)` immediately. | Do **not** ask the user to reset. Delegate the brief via the native `Task` or subagent tool in the same workspace. |
| **Auto EoCC trigger (subagent turn)** | Return the handoff brief directly to the parent agent as your final message for auto-respawn. | Return the handoff brief directly to the parent agent for respawn. |
| **Explicit user handoff request** | Write `.agents/handoffs/latest.md` and emit **one** zero-edit fenced `markdown` code block. | Write `.agents/handoffs/latest.md` and emit **one** zero-edit fenced `markdown` code block. |
| **User explicitly asks to open a new top-level chat** | Pipe `.agents/handoffs/latest.md` to `./scripts/agy_new_chat.py` (see below). | Tell the user to paste the single fenced `markdown` block into a new session. |

### Opening a New Top-Level Chat (Antigravity Opt-In Only)

Invoke [agy_new_chat.py](./scripts/agy_new_chat.py) **only** when the user explicitly asks to launch or open a new top-level conversation (never for routine mid-task relays). It uses `$ANTIGRAVITY_LS_ADDRESS`, `$ANTIGRAVITY_CSRF_TOKEN`, and `$ANTIGRAVITY_PROJECT_ID`:

```bash
python3 ./scripts/agy_new_chat.py --brief-file .agents/handoffs/latest.md --title "Continue: <task>"
```

Pass `--archive-current` **only** if the user explicitly asks to archive the current chat. Use `--dry-run` to inspect the redacted HTTP request plan without mutating sessions.

## LCW1 Selective Reading

For large logs, prior `transcript.jsonl` files, or multi-page/large PDFs (`>200 KB`), use [selective_read.py](./scripts/selective_read.py) instead of unbounded raw file reads. All outputs are hard-capped at `<=8,000` characters with `[chars X..Y of N | next_offset=Y]` headers:

```bash
# Read bounded window (<=8000 chars)
python3 ./scripts/selective_read.py /path/to/file --offset 0 --limit 8000

# Regex search with compact snippets
python3 ./scripts/selective_read.py /path/to/file --search "ERROR|FAIL" --context 2

# Compact turn-by-turn JSONL transcript index
python3 ./scripts/selective_read.py /path/to/transcript.jsonl --transcript-summary --offset 0 --limit 8000

# Specific PDF page range (requires pdftotext)
python3 ./scripts/selective_read.py /path/to/paper.pdf --pages 1-4 --offset 0 --limit 8000
```

See [arXiv:2611.05306 Regimes](./references/arxiv-2611-05306-regimes.md) for EoCC two-tier threshold tuning (`EOCC_REGIME`, `EOCC_TOTAL_LIMIT`, `EOCC_TOKEN_THRESHOLD`) and `EOCC_ALLOW_RAW_READ=1`, and [Cross-Agent Hooks](./references/cross-agent-hooks.md) for wiring [eocc_guard.py](./scripts/eocc_guard.py) into Antigravity, Claude Code, or Gemini CLI.

## Appendix A & G Handoff Brief Template

Adapt all seven sections below to the remaining work or requested upgrades. Keep every section present unless genuinely empty, and write `.agents/handoffs/latest.md` before emitting the single fenced `markdown` block on explicit user handoffs.

```markdown
# Context Handoff: <Short Project / Upgrade Title>

You are starting in a fresh context to continue this task. The workspace state lives on disk—read only the specific files or bounded slices you need before editing.

## 1. Task Anchor & Steering Preferences (Verbatim / Near-Verbatim)
- **Immutable Spec Anchor (if any):** `<abs path to specs/<task-slug>-gscv.md, or "None">`
- **Objective / Requested Upgrades:** <Preserve the user's original prompt, constraints, and steering preferences verbatim or near-verbatim>
- **Out of Scope / Non-Negotiables:** <Explicitly excluded work, safety boundaries, or constraints>

## 2. Current Occupation & Exact Next Step
- **Where We Stopped:** <Exact milestone/subtask currently in flight>
- **Immediate Next Command or Edit:** `<exact file path, symbol, or shell command to run first>`

## 3. Decomposed Remaining Plan & Completion Protocol
1. <Remaining step 1>
2. <Remaining step 2>
- **Completion / Submission Protocol:** <Exact tests, validators, dry runs, or reply format required to declare done>

## 4. Verified Facts vs. Unverified Assumptions
- **Verified (directly observed):**
  - <Exact command output, exit code, file/schema behavior, or environment fact>
- **Unverified / Assumptions:**
  - <Anything inferred, pending check, or not yet executed>

## 5. Applied Changes & Verification State
- **Workspace Root:** `<absolute path>`
- `<absolute path>` — <what changed> (`verified: <how>` | `unverified`)

## 6. Dead Ends / Do Not Repeat
- <Failed approach, error encountered, or rejected design and why>

## 7. Selective Retrieval Pointers (LCW1)
- `<python3 ./scripts/selective_read.py <path> --offset 0 --limit 8000 | --search "..." | --transcript-summary>`
- `<rg -n "<pattern>" <path> or exact line range>`
```
