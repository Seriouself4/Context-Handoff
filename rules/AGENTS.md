# Context Handoff & EoCC Rules

## Seamless EoCC Relay (`60K/45K` Two-Tier Regime)
- **Upfront Thin-Coordinator:** For multi-file or multi-stage builds likely to exceed 45K–60K active tokens, keep the root context thin by delegating heavy exploration and implementation early to a `self` subagent (`Workspace="inherit"`).
- **Soft Compaction (`45K` default):** When the EoCC guard triggers the soft threshold, finish only the immediate in-flight step if nearly done, or compile a compact `context-handoff` brief (~300–600 words) and relay cleanly before context quality degrades.
- **Hard Stop (`60K` default):** When the EoCC guard triggers the hard limit, stop new edits/exploration immediately and relay:
  - **Root conversation:** Do **not** ask the user to `/clear`—pass a compact `context-handoff` brief directly via `invoke_subagent(TypeName="self", Workspace="inherit")` so a fresh context finishes seamlessly in the same workspace.
  - **Subagent:** Return the `context-handoff` brief directly to your parent agent as your final message for auto-respawn.
- **Subagent Respawn Cap:** If a subagent returns a `Context Handoff` instead of a completed result, immediately spawn a fresh `self` subagent (`Workspace="inherit"`) with that brief without asking the user (cap at 5 relays per task; if still incomplete, report progress and ask how to proceed).

## Selective Reading Discipline (LCW1)
- For large logs, `transcript.jsonl` files, or multi-page/large PDFs (`>200 KB`), use `skills/context-handoff/scripts/selective_read.py` with bounded `<=8,000`-char chunks (`--offset`, `--limit`) or targeted regex search (`--search`, `--transcript-summary`) instead of unbounded raw file reads.
- Keep normal code edits and bounded `StartLine`/`EndLine` reads directly on `read_file`; only set `EOCC_ALLOW_RAW_READ=1` if an unguarded raw read is explicitly required.

## Handoff & New-Chat Boundaries
- On explicit user handoff requests, always write `.agents/handoffs/latest.md` and emit **one** zero-edit fenced `markdown` code block.
- Invoke `skills/context-handoff/scripts/agy_new_chat.py` (`ConversationService/CreateConversation`) **only** when the user explicitly asks to open or launch a new top-level chat, and pass `--archive-current` only if the user explicitly requests archiving the current chat.
