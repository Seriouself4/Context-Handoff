"""Tests for skills/context-handoff/scripts/agy_new_chat.py."""

from __future__ import annotations

import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

SCRIPTS_DIR = (
    pathlib.Path(__file__).resolve().parent.parent
    / "skills"
    / "context-handoff"
    / "scripts"
)
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agy_new_chat  # noqa: E402


class TestAgyNewChat(unittest.TestCase):
    def test_dry_run_create_and_archive_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brief = pathlib.Path(tmp) / "brief.md"
            brief.write_text("# Context Handoff\nContinue step 5.", encoding="utf-8")

            env = {
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:42424",
                "ANTIGRAVITY_CSRF_TOKEN": "super-secret-csrf",
                "ANTIGRAVITY_PROJECT_ID": "proj-abc",
                "ANTIGRAVITY_CONVERSATION_ID": "conv-old-99",
            }
            out = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with redirect_stdout(out):
                    rc = agy_new_chat.main(
                        [
                            "--brief-file",
                            str(brief),
                            "--title",
                            "Relay Continuation",
                            "--model",
                            "gemini-2.5-pro",
                            "--tag",
                            "handoff",
                            "--tag",
                            "eocc",
                            "--archive-current",
                            "--dry-run",
                        ]
                    )

            self.assertEqual(rc, 0)
            plan = json.loads(out.getvalue())
            self.assertTrue(plan["dryRun"])
            self.assertEqual(
                plan["endpoint"],
                "http://127.0.0.1:42424/product.v1.ConversationService/CreateConversation",
            )
            self.assertEqual(plan["headers"]["x-antigravity-csrf-token"], "<redacted>")
            self.assertNotIn("super-secret-csrf", out.getvalue())
            self.assertEqual(plan["createRequest"]["projectId"], "proj-abc")
            self.assertEqual(plan["createRequest"]["title"], "Relay Continuation")
            self.assertEqual(plan["createRequest"]["model"], "gemini-2.5-pro")
            self.assertEqual(plan["createRequest"]["tags"], ["handoff", "eocc"])
            self.assertEqual(
                plan["createRequest"]["prompt"], [{"text": "# Context Handoff\nContinue step 5."}]
            )
            self.assertEqual(
                plan["archiveEndpoint"],
                "http://127.0.0.1:42424/product.v1.ConversationService/UpdateConversation",
            )
            self.assertEqual(
                plan["archiveRequest"],
                {"conversationId": "conv-old-99", "annotations": {"archived": True}},
            )

    def test_environment_id_requires_project_id(self) -> None:
        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch.object(sys, "stdin", io.StringIO("Handoff body")):
                with redirect_stderr(err):
                    rc = agy_new_chat.main(
                        ["--stdin", "--environment-id", "env-123", "--dry-run"]
                    )
        self.assertEqual(rc, 2)
        self.assertIn("--environment-id requires --project-id", err.getvalue())

    def test_model_tier_alias_pro_passes_through(self) -> None:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch.object(sys, "stdin", io.StringIO("Handoff body")):
                with redirect_stdout(out):
                    rc = agy_new_chat.main(["--stdin", "--model", "pro", "--dry-run"])
        self.assertEqual(rc, 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["createRequest"]["model"], "pro")


if __name__ == "__main__":
    unittest.main()
