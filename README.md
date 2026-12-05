# Context Handoff (EoCC v2)

[![License: CC BY-NC-SA 4.0](https://img.shields.io/badge/License-CC%20BY--NC--SA%204.0-lightgrey.svg)](./LICENSE)
[![CI](https://github.com/Seriouself4/Context-Handoff/actions/workflows/ci.yml/badge.svg)](https://github.com/Seriouself4/Context-Handoff/actions/workflows/ci.yml)
![Python 3.10+ Stdlib](https://img.shields.io/badge/python-3.10%2B%20stdlib-blue.svg)

A zero-dependency Antigravity plugin and portable [agentskills.io](https://agentskills.io) Agent Skill implementing the `arXiv:2611.05306v1` (*"You Don't Need Long Context"*) compaction triad:

1. **Two-Tier `(total_limit, compaction_threshold)` EoCC Guard + Tier-2 Circuit Breaker** (`60K/45K` default, `+15K` hard-limit re-warn step, and `75K` `PreToolUse` circuit breaker denying read/edit/write/`run_command` tools except `.agents/handoffs/latest.md`) via O(1) bounded transcript tail-reads (`<=64 KB`), `$PLUGIN_DATA` atomic state persistence, and cross-agent hook support (Antigravity, Claude Code, Gemini CLI).
2. **LCW2 → LCW1 Oversized Input Protection** via `PreToolUse` gating on unbounded text/JSONL/PDF reads and `selective_read.py` (`<=8,000`-char windowed reads, regex search, transcript summaries, and `pdftotext` page ranges).
3. **Anti-Drift Appendix A & G Compaction Briefs + Host-Adaptive Relay** supporting a Thin `depth=0` Coordinator + Leaf Workers (`research` on `Model="flash"`, leaf `self` phase workers), `Model="pro"` in-tree successor coordinator relays (avoiding `Orchestrator (Carbon)` `hydrogen-high` downgrade), `.agents/handoffs/latest.md` export, and opt-in `agy_new_chat.py --model <id-or-tier>` (`ConversationService/CreateConversation`).

## Package Layout

```text
Context-Handoff/
├── plugin.json                              # Antigravity plugin manifest
├── hooks.json                               # Plugin-root PreInvocation & PreToolUse hooks
├── assets/logo.svg                          # Plugin icon
├── rules/AGENTS.md                          # Bundled EoCC & LCW1 runtime rules
├── scripts/install_local_agy.py             # Idempotent local cutover & verified --rollback
├── skills/context-handoff/
│   ├── SKILL.md                             # Portable agentskills.io skill + brief template
│   ├── references/
│   │   ├── arxiv-2611-05306-regimes.md      # Two-tier EoCC & LCW1 design reference
│   │   └── cross-agent-hooks.md             # Antigravity, Claude Code & Gemini CLI hook snippets
│   └── scripts/
│       ├── eocc_guard.py                    # Two-tier EoCC & LCW2->LCW1 hook engine
│       ├── selective_read.py                # Bounded <=8,000-char reader/search CLI
│       └── agy_new_chat.py                  # Opt-in ConversationService new-chat launcher
├── tests/                                   # Stdlib unittest suite
└── LICENSE                                  # CC-BY-NC-SA-4.0 license
```

## Installation

### Antigravity Plugin

```bash
agy plugin install https://github.com/Seriouself4/Context-Handoff
```

If migrating from an older manual `~/.gemini/config/` hook/skill setup, you can also run the local cutover helper with backup & rollback support:

```bash
# Preview local cutover into ~/.gemini/config/
python3 scripts/install_local_agy.py --dry-run

# Perform cutover (creates SHA-256 backup manifest, installs plugin, strips legacy hooks/rules)
python3 scripts/install_local_agy.py

# Verify or execute rollback
python3 scripts/install_local_agy.py --rollback --dry-run
python3 scripts/install_local_agy.py --rollback
```

### Portable Skill (`gh skill`)

```bash
gh skill install Seriouself4/Context-Handoff context-handoff --agent claude-code
gh skill install Seriouself4/Context-Handoff context-handoff --agent gemini-cli
gh skill install Seriouself4/Context-Handoff context-handoff --agent codex
```

See [cross-agent-hooks.md](./skills/context-handoff/references/cross-agent-hooks.md) for wiring `eocc_guard.py` into Claude Code or Gemini CLI settings.

## CLI Quick Reference

```bash
# Bounded <=8,000-char read & search
python3 skills/context-handoff/scripts/selective_read.py /path/to/large.log --offset 0 --limit 8000
python3 skills/context-handoff/scripts/selective_read.py /path/to/transcript.jsonl --transcript-summary
python3 skills/context-handoff/scripts/selective_read.py /path/to/doc.pdf --pages 1-4 --search "Theorem"

# Preview new top-level Antigravity chat payload (opt-in only; pass --model for depth=0 rollovers)
python3 skills/context-handoff/scripts/agy_new_chat.py --brief-file .agents/handoffs/latest.md --model pro --dry-run
```

### Environment Variables

- `EOCC_REGIME`: `60k/45k` (default), `48k/36k`, `32k/24k`, or custom `<total>/<threshold>`.
- `EOCC_TOTAL_LIMIT` / `EOCC_TOKEN_THRESHOLD`: explicit token limits.
- `EOCC_HARD_REWARN_STEP`: token delta above `total_limit` for hard re-warnings and the Tier-2 `PreToolUse` circuit breaker (default `15000`, i.e. `75K`; `0` disables both re-warning and the Tier-2 circuit breaker).
- `EOCC_ALLOW_PAST_HARD=1`: override the Tier-2 `75K` `PreToolUse` circuit breaker when continuing past hard limit is explicitly required.
- `EOCC_ALLOW_RAW_READ=1`: bypass `PreToolUse` LCW2 read gating when explicitly needed.
- `EOCC_TEXT_MAX_BYTES` (default `32768`) / `EOCC_PDF_MAX_BYTES` (default `204800`).

## Verification

```bash
python3 -m unittest discover -s tests -v
agy plugin validate . --strict --json
gh skill publish . --dry-run
```

## License

Licensed under **Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International (`CC-BY-NC-SA-4.0`)** — see [LICENSE](./LICENSE).

You are free to use, copy, modify, and redistribute this work with attribution under the same license for **non-commercial purposes**. Commercial use or selling is prohibited without separate permission from the author.
