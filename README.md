# Context Handoff (EoCC v2)

A zero-dependency Antigravity plugin and portable [agentskills.io](https://agentskills.io) Agent Skill implementing the `arXiv:2611.05306v1` (*"You Don't Need Long Context"*) compaction triad:

1. **Two-Tier `(total_limit, compaction_threshold)` EoCC Guard** (`60K/45K` default) via O(1) bounded transcript tail-reads (`<=64 KB`), `$PLUGIN_DATA` atomic state persistence, inline Antigravity `metadata.user_markdown` badges, and cross-agent hook support (Antigravity, Claude Code, Gemini CLI).
2. **LCW2 → LCW1 Oversized Input Protection** via `PreToolUse` gating on unbounded text/JSONL/PDF reads and `selective_read.py` (`<=8,000`-char windowed reads, regex search, transcript summaries, and `pdftotext` page ranges).
3. **Anti-Drift Appendix A & G Compaction Briefs + Host-Adaptive Relay** supporting in-turn subagent offload, `.agents/handoffs/latest.md` export, and opt-in `agy_new_chat.py` (`ConversationService/CreateConversation`).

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
└── tests/                                   # Stdlib unittest suite
```

## Installation

### Antigravity (Local Cutover or Plugin Install)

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
gh skill install ./Context-Handoff --from-local --agent claude-code
gh skill install ./Context-Handoff --from-local --agent gemini-cli
```

See [cross-agent-hooks.md](./skills/context-handoff/references/cross-agent-hooks.md) for wiring `eocc_guard.py` into Claude Code or Gemini CLI settings.

## CLI Quick Reference

```bash
# Bounded <=8,000-char read & search
python3 skills/context-handoff/scripts/selective_read.py /path/to/large.log --offset 0 --limit 8000
python3 skills/context-handoff/scripts/selective_read.py /path/to/transcript.jsonl --transcript-summary
python3 skills/context-handoff/scripts/selective_read.py /path/to/doc.pdf --pages 1-4 --search "Theorem"

# Preview new top-level Antigravity chat payload (opt-in only)
python3 skills/context-handoff/scripts/agy_new_chat.py --brief-file .agents/handoffs/latest.md --dry-run
```

### Environment Variables

- `EOCC_REGIME`: `60k/45k` (default), `48k/36k`, `32k/24k`, or custom `<total>/<threshold>`.
- `EOCC_TOTAL_LIMIT` / `EOCC_TOKEN_THRESHOLD`: explicit token limits.
- `EOCC_ALLOW_RAW_READ=1`: bypass `PreToolUse` LCW2 read gating when explicitly needed.
- `EOCC_TEXT_MAX_BYTES` (default `32768`) / `EOCC_PDF_MAX_BYTES` (default `204800`).

## Verification

```bash
python3 -m unittest discover -s tests -v
agy plugin validate . --strict --json
gh skill publish . --dry-run
```

## License

MIT
