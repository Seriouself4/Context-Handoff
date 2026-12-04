"""Tests for scripts/install_local_agy.py."""

from __future__ import annotations

import io
import json
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

REPO_DIR = pathlib.Path(__file__).resolve().parent.parent
INSTALLER_DIR = REPO_DIR / "scripts"
if str(INSTALLER_DIR) not in sys.path:
    sys.path.insert(0, str(INSTALLER_DIR))

import install_local_agy  # noqa: E402

SAMPLE_AGENTS_MD = """# Global Agent Rules

## Post-Task `AGENTS.md` Promotion
When completing a task where an active `specs/<slug>-gscv.md` has a non-`None` check, promote rules.

## Seamless EoCC Relay (60K Threshold)
- **Upfront Thin-Coordinator:** Delegate early.
- **Root Auto-Offload:** Relay at 60K.
"""

EXPECTED_AGENTS_AFTER_CUTOVER = """# Global Agent Rules

## Post-Task `AGENTS.md` Promotion
When completing a task where an active `specs/<slug>-gscv.md` has a non-`None` check, promote rules.
"""

SAMPLE_HOOKS = {
    "eocc-context-guard": {
        "PreInvocation": [{"command": "python3 ~/.gemini/config/skills/context-handoff/scripts/eocc_guard.py"}]
    },
    "custom-audit": {
        "PostToolUse": [{"command": "echo audit"}]
    },
}


class TestInstallLocalAgy(unittest.TestCase):
    def _seed_temp_config(self, config_dir: pathlib.Path) -> None:
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "AGENTS.md").write_text(SAMPLE_AGENTS_MD, encoding="utf-8")
        (config_dir / "hooks.json").write_text(
            json.dumps(SAMPLE_HOOKS, indent=2) + "\n", encoding="utf-8"
        )
        legacy_skill = config_dir / "skills" / "context-handoff"
        (legacy_skill / "scripts").mkdir(parents=True, exist_ok=True)
        (legacy_skill / "SKILL.md").write_text("legacy v1 skill\n", encoding="utf-8")
        (legacy_skill / "scripts" / "eocc_guard.py").write_text("# legacy\n", encoding="utf-8")

    def test_cutover_idempotency_and_verified_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_dir = pathlib.Path(tmp) / "agy-config"
            self._seed_temp_config(config_dir)

            # 1) Install into temp config dir (--no-agy-cli avoids touching live ~/.gemini).
            out1 = io.StringIO()
            with redirect_stdout(out1):
                rc1 = install_local_agy.main(
                    [
                        "--repo-dir",
                        str(REPO_DIR),
                        "--config-dir",
                        str(config_dir),
                        "--no-agy-cli",
                    ]
                )
            self.assertEqual(rc1, 0)
            res1 = json.loads(out1.getvalue())
            self.assertTrue(res1["agents_will_strip"])
            self.assertTrue(res1["hooks_will_strip"])
            self.assertTrue(res1["legacy_skill_will_remove"])
            self.assertFalse(res1["agy_plugin_enable"])

            plugin_dir = config_dir / "plugins" / "context-handoff"
            self.assertTrue((plugin_dir / "plugin.json").is_file())
            self.assertTrue((plugin_dir / "hooks.json").is_file())
            self.assertTrue((plugin_dir / "rules" / "AGENTS.md").is_file())
            self.assertTrue((plugin_dir / "skills" / "context-handoff" / "SKILL.md").is_file())

            # No __pycache__ or *.pyc in installed plugin tree.
            for p in plugin_dir.rglob("*"):
                self.assertNotEqual(p.name, "__pycache__")
                self.assertFalse(p.name.endswith((".pyc", ".pyo")))

            # Only eocc-context-guard stripped from hooks.json.
            hooks_after = json.loads((config_dir / "hooks.json").read_text(encoding="utf-8"))
            self.assertNotIn("eocc-context-guard", hooks_after)
            self.assertEqual(hooks_after["custom-audit"], SAMPLE_HOOKS["custom-audit"])

            # Only Seamless EoCC Relay stripped from AGENTS.md.
            agents_after = (config_dir / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(agents_after, EXPECTED_AGENTS_AFTER_CUTOVER)

            # Legacy skill removed.
            self.assertFalse((config_dir / "skills" / "context-handoff").exists())

            # 2) Second run is idempotent.
            out2 = io.StringIO()
            with redirect_stdout(out2):
                rc2 = install_local_agy.main(
                    [
                        "--repo-dir",
                        str(REPO_DIR),
                        "--config-dir",
                        str(config_dir),
                        "--no-agy-cli",
                    ]
                )
            self.assertEqual(rc2, 0)
            res2 = json.loads(out2.getvalue())
            self.assertFalse(res2["agents_will_strip"])
            self.assertFalse(res2["hooks_will_strip"])
            self.assertFalse(res2["legacy_skill_will_remove"])
            self.assertNotEqual(res2["backup_dir"], res1["backup_dir"])

            # 3) --rollback --dry-run validates SHA-256 checksums without mutating.
            backup_dir = pathlib.Path(res1["backup_dir"])
            out_dry = io.StringIO()
            with redirect_stdout(out_dry):
                rc_dry = install_local_agy.main(
                    [
                        "--config-dir",
                        str(config_dir),
                        "--rollback",
                        str(backup_dir),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc_dry, 0)
            dry_res = json.loads(out_dry.getvalue())
            self.assertTrue(dry_res["checksums_valid"])
            self.assertTrue(plugin_dir.exists())

            # 4) Tampered backup fails SHA-256 verification even under --dry-run.
            tamper_target = backup_dir / "files" / "AGENTS.md"
            original_backup_bytes = tamper_target.read_bytes()
            tamper_target.write_text("TAMPERED", encoding="utf-8")
            err_tamper = io.StringIO()
            with redirect_stderr(err_tamper):
                rc_tamper = install_local_agy.main(
                    [
                        "--config-dir",
                        str(config_dir),
                        "--rollback",
                        str(backup_dir),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc_tamper, 1)
            self.assertIn("SHA-256 mismatch", err_tamper.getvalue())

            # Restore pristine backup bytes before real rollback.
            tamper_target.write_bytes(original_backup_bytes)

            # 5) Full rollback restores original AGENTS.md, hooks.json, legacy skill, and removes plugin.
            out_rb = io.StringIO()
            with redirect_stdout(out_rb):
                rc_rb = install_local_agy.main(
                    [
                        "--config-dir",
                        str(config_dir),
                        "--rollback",
                        str(backup_dir),
                    ]
                )
            self.assertEqual(rc_rb, 0)
            self.assertEqual((config_dir / "AGENTS.md").read_text(encoding="utf-8"), SAMPLE_AGENTS_MD)
            self.assertEqual(
                json.loads((config_dir / "hooks.json").read_text(encoding="utf-8")),
                SAMPLE_HOOKS,
            )
            self.assertTrue((config_dir / "skills" / "context-handoff" / "SKILL.md").is_file())
            self.assertFalse(plugin_dir.exists())


if __name__ == "__main__":
    unittest.main()
