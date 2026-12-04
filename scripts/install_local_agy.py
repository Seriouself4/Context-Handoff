#!/usr/bin/env python3
"""Idempotent local Antigravity plugin cutover and verified rollback tool.

Installs Context Handoff v2 from the repository into `<config_dir>/plugins/context-handoff/`,
creates a SHA-256 verified backup manifest of legacy `AGENTS.md`, `hooks.json`, and
`skills/context-handoff/`, and surgically removes only the migrated EoCC entries.
Never reads or writes `config.json` directly; delegates live plugin activation to
`agy plugin enable context-handoff` when targeting `~/.gemini/config`.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any

PLUGIN_NAME = "context-handoff"
BACKUP_PREFIX = "context-handoff-cutover-"
PLUGIN_COPY_ITEMS = ("plugin.json", "hooks.json", "assets", "rules", "skills", "README.md")
LEGACY_HOOK_KEY = "eocc-context-guard"

_EOCC_SECTION_RE = re.compile(
    r"(?ms)^## Seamless EoCC Relay[^\n]*\n.*?(?=^## |\Z)"
)


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _ignore_copy_patterns(_directory: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        if name == "__pycache__" or name.endswith((".pyc", ".pyo")) or name == ".DS_Store":
            ignored.add(name)
    return ignored


def strip_eocc_rule_section(text: str) -> tuple[str, bool]:
    """Remove only the `## Seamless EoCC Relay ...` section from AGENTS.md text."""
    new_text, count = _EOCC_SECTION_RE.subn("", text)
    if count == 0:
        return text, False
    # Collapse excessive blank lines left at the end while preserving a single trailing newline.
    new_text = re.sub(r"\n{3,}", "\n\n", new_text).rstrip() + "\n"
    return new_text, True


def strip_eocc_hook_key(raw_text: str) -> tuple[str, bool]:
    """Remove only `eocc-context-guard` from a hooks.json document."""
    if not raw_text.strip():
        return raw_text, False
    data = json.loads(raw_text)
    if not isinstance(data, dict) or LEGACY_HOOK_KEY not in data:
        return raw_text, False
    updated = {k: v for k, v in data.items() if k != LEGACY_HOOK_KEY}
    return json.dumps(updated, indent=2) + "\n", True


def _write_text_atomic(target: pathlib.Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _copy_file_atomic(src: pathlib.Path, dst: pathlib.Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _stage_plugin_copy(repo_dir: pathlib.Path, plugin_dir: pathlib.Path) -> list[str]:
    missing = [item for item in PLUGIN_COPY_ITEMS if not (repo_dir / item).exists()]
    if missing:
        raise FileNotFoundError(
            f"Repository {repo_dir} is missing required plugin items: {', '.join(missing)}"
        )

    plugins_root = plugin_dir.parent
    plugins_root.mkdir(parents=True, exist_ok=True)
    staging = plugins_root / f".tmp-{PLUGIN_NAME}-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)

    copied: list[str] = []
    try:
        for item in PLUGIN_COPY_ITEMS:
            src = repo_dir / item
            dst = staging / item
            if src.is_dir():
                shutil.copytree(src, dst, ignore=_ignore_copy_patterns)
            else:
                shutil.copy2(src, dst)
            copied.append(item)

        old_backup = plugins_root / f".old-{PLUGIN_NAME}-{os.getpid()}"
        if old_backup.exists():
            shutil.rmtree(old_backup)
        if plugin_dir.exists():
            os.replace(plugin_dir, old_backup)
        os.replace(staging, plugin_dir)
        if old_backup.exists():
            shutil.rmtree(old_backup)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise

    return copied


def _is_live_config_dir(config_dir: pathlib.Path) -> bool:
    live = (pathlib.Path.home() / ".gemini" / "config").resolve()
    return config_dir.resolve() == live


def _create_backup(
    repo_dir: pathlib.Path, config_dir: pathlib.Path, backup_dir: pathlib.Path
) -> dict[str, Any]:
    backup_dir.mkdir(parents=True, exist_ok=True)
    files_dir = backup_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    items: list[dict[str, Any]] = []
    agents_path = config_dir / "AGENTS.md"
    hooks_path = config_dir / "hooks.json"
    legacy_skill_dir = config_dir / "skills" / PLUGIN_NAME
    plugin_dir = config_dir / "plugins" / PLUGIN_NAME

    if agents_path.is_file():
        b_path = files_dir / "AGENTS.md"
        shutil.copy2(agents_path, b_path)
        items.append(
            {
                "rel_path": "AGENTS.md",
                "backup_rel": "files/AGENTS.md",
                "kind": "file",
                "sha256": sha256_file(b_path),
            }
        )

    if hooks_path.is_file():
        b_path = files_dir / "hooks.json"
        shutil.copy2(hooks_path, b_path)
        items.append(
            {
                "rel_path": "hooks.json",
                "backup_rel": "files/hooks.json",
                "kind": "file",
                "sha256": sha256_file(b_path),
            }
        )

    if legacy_skill_dir.exists():
        for root, dirs, files in os.walk(legacy_skill_dir):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for fname in sorted(files):
                if fname.endswith((".pyc", ".pyo")) or fname == ".DS_Store":
                    continue
                full = pathlib.Path(root) / fname
                rel_from_config = full.relative_to(config_dir).as_posix()
                b_path = files_dir / rel_from_config
                b_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(full, b_path)
                items.append(
                    {
                        "rel_path": rel_from_config,
                        "backup_rel": f"files/{rel_from_config}",
                        "kind": "skill_file",
                        "sha256": sha256_file(b_path),
                    }
                )

    manifest = {
        "schema_version": 1,
        "plugin_name": PLUGIN_NAME,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "repo_dir": str(repo_dir.resolve()),
        "config_dir": str(config_dir.resolve()),
        "plugin_installed_before": plugin_dir.exists(),
        "existed": {
            "AGENTS.md": agents_path.is_file(),
            "hooks.json": hooks_path.is_file(),
            "skills/context-handoff": legacy_skill_dir.exists(),
        },
        "items": items,
    }
    _write_text_atomic(backup_dir / "manifest.json", json.dumps(manifest, indent=2) + "\n")
    return manifest


def find_latest_backup(config_dir: pathlib.Path) -> pathlib.Path:
    backups_root = config_dir / "backups"
    if not backups_root.is_dir():
        raise FileNotFoundError(f"No backups directory found at {backups_root}")
    candidates = sorted(
        (
            p
            for p in backups_root.iterdir()
            if p.is_dir() and p.name.startswith(BACKUP_PREFIX) and (p / "manifest.json").is_file()
        ),
        key=lambda p: p.name,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"No {BACKUP_PREFIX}* backup with manifest.json in {backups_root}")
    return candidates[0]


def verify_backup_manifest(backup_dir: pathlib.Path) -> dict[str, Any]:
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Backup manifest missing: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = manifest.get("items")
    if not isinstance(items, list):
        raise ValueError(f"Invalid manifest items list in {manifest_path}")

    for entry in items:
        backup_rel = entry.get("backup_rel")
        expected_hash = entry.get("sha256")
        if not backup_rel or not expected_hash:
            raise ValueError(f"Malformed manifest entry in {manifest_path}: {entry}")
        b_file = backup_dir / backup_rel
        if not b_file.is_file():
            raise FileNotFoundError(f"Backup file missing for {entry.get('rel_path')}: {b_file}")
        actual_hash = sha256_file(b_file)
        if actual_hash != expected_hash:
            raise ValueError(
                f"SHA-256 mismatch for {backup_rel}: expected {expected_hash}, got {actual_hash}"
            )
    return manifest


def _unique_backup_dir(config_dir: pathlib.Path, backup_dir: pathlib.Path | None) -> pathlib.Path:
    if backup_dir is not None:
        return backup_dir.resolve()
    timestamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backups_root = config_dir / "backups"
    candidate = backups_root / f"{BACKUP_PREFIX}{timestamp}"
    suffix = 1
    while candidate.exists():
        candidate = backups_root / f"{BACKUP_PREFIX}{timestamp}-{suffix}"
        suffix += 1
    return candidate


def run_install(
    repo_dir: pathlib.Path,
    config_dir: pathlib.Path,
    backup_dir: pathlib.Path | None,
    dry_run: bool,
    no_agy_cli: bool,
) -> dict[str, Any]:
    repo_dir = repo_dir.resolve()
    config_dir = config_dir.resolve()
    missing = [item for item in PLUGIN_COPY_ITEMS if not (repo_dir / item).exists()]
    if missing:
        raise FileNotFoundError(
            f"Repository {repo_dir} is missing required plugin items: {', '.join(missing)}"
        )

    resolved_backup = _unique_backup_dir(config_dir, backup_dir)

    plugin_dir = config_dir / "plugins" / PLUGIN_NAME
    agents_path = config_dir / "AGENTS.md"
    hooks_path = config_dir / "hooks.json"
    legacy_skill_dir = config_dir / "skills" / PLUGIN_NAME
    will_enable_cli = _is_live_config_dir(config_dir) and not no_agy_cli

    plan: dict[str, Any] = {
        "mode": "install",
        "dry_run": dry_run,
        "repo_dir": str(repo_dir),
        "config_dir": str(config_dir),
        "backup_dir": str(resolved_backup),
        "plugin_dir": str(plugin_dir),
        "copy_items": list(PLUGIN_COPY_ITEMS),
        "agents_will_strip": False,
        "hooks_will_strip": False,
        "legacy_skill_will_remove": legacy_skill_dir.exists(),
        "agy_plugin_enable": will_enable_cli,
    }

    if agents_path.is_file():
        _, changed = strip_eocc_rule_section(agents_path.read_text(encoding="utf-8"))
        plan["agents_will_strip"] = changed
    if hooks_path.is_file():
        _, changed = strip_eocc_hook_key(hooks_path.read_text(encoding="utf-8"))
        plan["hooks_will_strip"] = changed

    if dry_run:
        return plan

    manifest = _create_backup(repo_dir, config_dir, resolved_backup)
    plan["backed_up_files"] = len(manifest["items"])

    _stage_plugin_copy(repo_dir, plugin_dir)

    if agents_path.is_file():
        updated_agents, changed = strip_eocc_rule_section(agents_path.read_text(encoding="utf-8"))
        if changed:
            _write_text_atomic(agents_path, updated_agents)

    if hooks_path.is_file():
        updated_hooks, changed = strip_eocc_hook_key(hooks_path.read_text(encoding="utf-8"))
        if changed:
            _write_text_atomic(hooks_path, updated_hooks)

    if legacy_skill_dir.exists():
        shutil.rmtree(legacy_skill_dir)

    if will_enable_cli:
        proc = subprocess.run(
            ["agy", "plugin", "enable", PLUGIN_NAME],
            capture_output=True,
            text=True,
            check=False,
        )
        plan["agy_enable_returncode"] = proc.returncode
        plan["agy_enable_stdout"] = proc.stdout.strip()
        plan["agy_enable_stderr"] = proc.stderr.strip()
        if proc.returncode != 0:
            raise RuntimeError(
                f"`agy plugin enable {PLUGIN_NAME}` failed (exit {proc.returncode}): "
                f"{proc.stderr.strip() or proc.stdout.strip()}"
            )

    return plan


def run_rollback(
    config_dir: pathlib.Path,
    rollback_target: str,
    dry_run: bool,
) -> dict[str, Any]:
    config_dir = config_dir.resolve()
    if rollback_target == "__LATEST__":
        backup_dir = find_latest_backup(config_dir)
    else:
        backup_dir = pathlib.Path(rollback_target).resolve()

    manifest = verify_backup_manifest(backup_dir)
    plugin_dir = config_dir / "plugins" / PLUGIN_NAME
    remove_plugin = not bool(manifest.get("plugin_installed_before", False))

    result: dict[str, Any] = {
        "mode": "rollback",
        "dry_run": dry_run,
        "config_dir": str(config_dir),
        "backup_dir": str(backup_dir),
        "verified_files": len(manifest["items"]),
        "checksums_valid": True,
        "restored_paths": [entry["rel_path"] for entry in manifest["items"]],
        "remove_plugin_dir": remove_plugin and plugin_dir.exists(),
    }

    if dry_run:
        return result

    for entry in manifest["items"]:
        src = backup_dir / entry["backup_rel"]
        dst = config_dir / entry["rel_path"]
        _copy_file_atomic(src, dst)

    if remove_plugin and plugin_dir.exists():
        shutil.rmtree(plugin_dir)

    return result


def main(argv: list[str] | None = None) -> int:
    default_repo = pathlib.Path(__file__).resolve().parent.parent
    default_config = pathlib.Path.home() / ".gemini" / "config"

    parser = argparse.ArgumentParser(
        description="Install Context Handoff v2 into local Antigravity config or roll back."
    )
    parser.add_argument(
        "--repo-dir",
        type=pathlib.Path,
        default=default_repo,
        help=f"Source repository directory (default: {default_repo})",
    )
    parser.add_argument(
        "--config-dir",
        type=pathlib.Path,
        default=default_config,
        help=f"Target Antigravity config directory (default: {default_config})",
    )
    parser.add_argument(
        "--backup-dir",
        type=pathlib.Path,
        default=None,
        help="Explicit backup directory path for install mode",
    )
    parser.add_argument(
        "--rollback",
        nargs="?",
        const="__LATEST__",
        default=None,
        metavar="BACKUP_DIR",
        help="Restore from BACKUP_DIR (or latest backup under <config-dir>/backups/)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned changes (in --rollback mode, still verifies SHA-256 checksums)",
    )
    parser.add_argument(
        "--no-agy-cli",
        action="store_true",
        help="Skip invoking `agy plugin enable context-handoff`",
    )
    args = parser.parse_args(argv)

    try:
        if args.rollback is not None:
            summary = run_rollback(args.config_dir, args.rollback, args.dry_run)
        else:
            summary = run_install(
                args.repo_dir,
                args.config_dir,
                args.backup_dir,
                args.dry_run,
                args.no_agy_cli,
            )
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
