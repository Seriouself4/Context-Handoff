# Cross-Agent Hook Wiring (`eocc_guard.py`)

`scripts/eocc_guard.py` auto-detects or explicitly selects (`--host auto|agy|claude|gemini`) the host stdin/stdout hook schema while running the same zero-dependency EoCC and LCW2->LCW1 engine.

## 1. Antigravity (Plugin Root `hooks.json`)

Antigravity native plugins read `hooks.json` at the plugin root (`$PLUGIN_ROOT/hooks.json`) and run commands with `cwd` set to the plugin directory:

```json
{
  "eocc-context-guard": {
    "PreInvocation": [
      {
        "type": "command",
        "command": "python3 ./skills/context-handoff/scripts/eocc_guard.py",
        "timeout": 5
      }
    ],
    "PreToolUse": [
      {
        "matcher": "read_file|view_file|edit_file|replace_file_content|multi_replace_file_content|write_file|write_to_file|run_command",
        "hooks": [
          {
            "type": "command",
            "command": "python3 ./skills/context-handoff/scripts/eocc_guard.py --event PreToolUse",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

- **EoCC output (`PreInvocation`):** Emits `injectSteps` with `{"systemMessage": {"systemMessage": "..."}}` (re-warning every `+15K` tokens above `total_limit` via `EOCC_HARD_REWARN_STEP`, configurable or `0` to disable). `systemMessage.metadata` is omitted by default (opt-in via `EOCC_AGY_USER_MARKDOWN=1`) because Antigravity CLI's current `proto_utils.go` panics on string-valued `metadata` maps.
- **Tier-2 circuit breaker (`PreToolUse`):** Once active tokens reach `total_limit + hard_rewarn_step` (`75K` default; disabled when `EOCC_HARD_REWARN_STEP=0`, overridden with `EOCC_ALLOW_PAST_HARD=1`), denies `read_file`/`view_file`, `edit_file`/`replace_file_content`/`multi_replace_file_content`, `write_file`/`write_to_file` (except `.agents/handoffs/latest.md`), and `run_command`, while leaving `invoke_subagent`, `send_message`, `update_steps`, and `ask_question` unblocked.
- **LCW2->LCW1 output (`PreToolUse`):** Uses `decision: "allow"` + shallow `overwrite: {"StartLine": 1, "EndLine": N}` for multi-line oversized text reads, and `decision: "deny"` for oversized/multi-page PDFs or single-line minified/JSONL blobs with runnable commands:
  - PDFs: `python3 .../selective_read.py "<path>" --pages 1-5 --offset 0 --limit 8000` (or `--search "<pattern>"`)
  - JSONL / minified blobs: `python3 .../selective_read.py "<path>" --offset 0 --limit 8000 --transcript-summary` (for `.jsonl`) or `--search "<pattern>"`

## 2. Claude Code (`.claude/settings.json`)

When installed as a standalone skill via `gh skill install ... --agent claude-code`, wire `UserPromptSubmit` and `PreToolUse` (`Read`, or `Read|Edit|MultiEdit|Write|Bash` for full Tier-2 circuit-breaker parity) in `.claude/settings.json` (or `~/.claude/settings.json`):

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 .claude/skills/context-handoff/scripts/eocc_guard.py --host claude",
            "timeout": 5
          }
        ]
      }
    ],
    "PreToolUse": [
      {
        "matcher": "Read",
        "hooks": [
          {
            "type": "command",
            "command": "python3 .claude/skills/context-handoff/scripts/eocc_guard.py --host claude",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

- **EoCC output:** `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "..."}}`.
- **LCW2 & Tier-2 parity:** `hookSpecificOutput.permissionDecision` (`"allow"` with `updatedInput: {"offset": 1, "limit": N}`, or `"deny"` with `permissionDecisionReason`). Expanding the `PreToolUse` matcher to `Read|Edit|MultiEdit|Write|Bash` enforces the same `75K` Tier-2 circuit breaker (`.agents/handoffs/latest.md` write exemption, `EOCC_ALLOW_PAST_HARD=1` / `EOCC_HARD_REWARN_STEP=0`) and runnable `selective_read.py` PDF/JSONL denial commands.

## 3. Gemini CLI (`.gemini/settings.json`)

When installed for Gemini CLI (`gh skill install ... --agent gemini-cli`), wire `BeforeAgent` and `BeforeTool` (`Read|read_file`, or include `Edit|edit_file|Write|write_file|Bash|run_command` for Tier-2 circuit-breaker parity):

```json
{
  "hooks": {
    "BeforeAgent": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 .gemini/skills/context-handoff/scripts/eocc_guard.py --host gemini",
            "timeout": 5
          }
        ]
      }
    ],
    "BeforeTool": [
      {
        "matcher": "Read|read_file",
        "hooks": [
          {
            "type": "command",
            "command": "python3 .gemini/skills/context-handoff/scripts/eocc_guard.py --host gemini",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

- **EoCC output:** `{"hookSpecificOutput": {"hookEventName": "BeforeAgent", "additionalContext": "..."}}`.
- **LCW2 & Tier-2 parity:** `{"decision": "deny", "reason": "..."}` redirecting to bounded `offset`/`limit` or runnable `selective_read.py` (`--pages 1-5 --offset 0 --limit 8000` for PDFs, `--offset 0 --limit 8000 --transcript-summary` for JSONL), and enforcing the Tier-2 circuit breaker (`75K` default, `.agents/handoffs/latest.md` exemption, `EOCC_ALLOW_PAST_HARD=1` / `EOCC_HARD_REWARN_STEP=0`) when matched on edit/write/shell tools.

## 4. Codex, Cursor & GitHub Copilot

Hosts installed via `gh skill install` that rely on skills without custom hook wiring still gain the full `SKILL.md` handoff template, host-adaptive relay protocol, and `./scripts/selective_read.py` CLI directly inside the installed skill folder.
