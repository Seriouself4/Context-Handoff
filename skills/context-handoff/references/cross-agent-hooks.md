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
        "matcher": "read_file|view_file",
        "hooks": [
          {
            "type": "command",
            "command": "python3 ./skills/context-handoff/scripts/eocc_guard.py",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

- **EoCC output:** Emits `injectSteps` with `{"systemMessage": {"systemMessage": "..."}}` (re-warning every `+15K` tokens above `total_limit` via `EOCC_HARD_REWARN_STEP`, configurable or `0` to disable). Inline `metadata.user_markdown` is opt-in via `EOCC_AGY_USER_MARKDOWN=1` because Antigravity CLI's current `proto_utils.go` panics on string-valued `metadata` maps.
- **LCW2 output:** Uses `decision: "allow"` + shallow `overwrite: {"StartLine": 1, "EndLine": N}` for multi-line oversized text reads, and `decision: "deny"` for oversized/multi-page PDFs or single-line minified blobs.

## 2. Claude Code (`.claude/settings.json`)

When installed as a standalone skill via `gh skill install ... --agent claude-code`, wire `UserPromptSubmit` and `PreToolUse` (`Read`) in `.claude/settings.json` (or `~/.claude/settings.json`):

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
- **LCW2 output:** `hookSpecificOutput.permissionDecision` (`"allow"` with `updatedInput: {"offset": 1, "limit": N}`, or `"deny"` with `permissionDecisionReason`).

## 3. Gemini CLI (`.gemini/settings.json`)

When installed for Gemini CLI (`gh skill install ... --agent gemini-cli`), wire `BeforeAgent` and `BeforeTool` (`Read` / `read_file`):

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
- **LCW2 output:** `{"decision": "deny", "reason": "..."}` redirecting to bounded `offset`/`limit` or `./scripts/selective_read.py`.

## 4. Codex, Cursor & GitHub Copilot

Hosts installed via `gh skill install` that rely on skills without custom hook wiring still gain the full `SKILL.md` handoff template, host-adaptive relay protocol, and `./scripts/selective_read.py` CLI directly inside the installed skill folder.
