# Context Handoff & EoCC Rules

## Seamless EoCC Relay (`60K/45K` Two-Tier Regime)
- **Thin `depth=0` Coordinator (`<45K`) + Leaf Phase Workers:** Read only spec/plan headings in root, route read-only codebase lookups to `research` (`Model="flash"`), and delegate phase edits or build-test debugging to leaf `self` workers (`Workspace="inherit"`, `<=200`-word completion replies, no sub-orchestration).
- **Soft Compaction (`45K` default):** When the EoCC guard triggers the soft threshold, finish only the immediate in-flight step if nearly done, or compile a compact `context-handoff` brief (~300–600 words) and relay cleanly before context quality degrades.
- **Hard Stop (`60K` default):** When the EoCC guard triggers the hard limit, stop new edits/exploration immediately and relay:
  - **Root / Successor Coordinator Relay (`>=60K`):** Do **not** ask the user to `/clear`—call `invoke_subagent(TypeName="self", Model="pro", Workspace="inherit", Prompt=<brief>)` so `Orchestrator (Carbon)` parents do not downgrade successor coordinators to `hydrogen-high`, then stop root tool calls immediately.
  - **Subagent:** Return the `context-handoff` brief directly to your parent agent as your final message for auto-respawn.
- **Tier-2 Circuit Breaker (`75K` default):** At `total_limit + hard_rewarn_step` (`75K` default; unless `EOCC_ALLOW_PAST_HARD=1` or `EOCC_HARD_REWARN_STEP=0`), `PreToolUse` denies `read_file`/`view_file`, `edit_file`/`replace_file_content`/`multi_replace_file_content`, `write_file`/`write_to_file` (except `.agents/handoffs/latest.md`), and `run_command`, while leaving `invoke_subagent`, `send_message`, `update_steps`, and `ask_question` unblocked.
- **Subagent Respawn Cap:** If a subagent returns a `Context Handoff` instead of a completed result, immediately spawn a fresh `self` subagent (`Workspace="inherit"`, `Model="pro"` if coordinating) with that brief without asking the user (cap at 5 relays per task; if still incomplete, report progress and ask how to proceed).

## Selective Reading Discipline (LCW1)
- For large logs, `transcript.jsonl` files, or multi-page/large PDFs (`>200 KB`), use `skills/context-handoff/scripts/selective_read.py` with bounded `<=8,000`-char chunks (`--offset`, `--limit`) or targeted regex search (`--search`, `--transcript-summary`) instead of unbounded raw file reads.
- Do **not** bypass blocked PDFs via shell `pdftotext`; run `python3 skills/context-handoff/scripts/selective_read.py <path> --pages 1-5 --offset 0 --limit 8000`.
- Keep normal code edits and bounded `StartLine`/`EndLine` reads directly on `read_file`; only set `EOCC_ALLOW_RAW_READ=1` if an unguarded raw read is explicitly required.

## Handoff & New-Chat Boundaries
- On explicit user handoff requests, always write `.agents/handoffs/latest.md` and emit **one** zero-edit fenced `markdown` code block.
- Invoke `skills/context-handoff/scripts/agy_new_chat.py` (`ConversationService/CreateConversation`) **only** when the user explicitly asks to open or launch a new top-level chat; pass `--model <model-id-or-tier>` (e.g. `--model pro`) for explicit `depth=0` rollovers since `CreateConversation` defaults to `"flash"`, and pass `--archive-current` only if the user explicitly requests archiving the current chat.
