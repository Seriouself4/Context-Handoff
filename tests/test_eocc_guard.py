"""Tests for skills/context-handoff/scripts/eocc_guard.py."""

from __future__ import annotations

import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

SCRIPTS_DIR = (
    pathlib.Path(__file__).resolve().parent.parent
    / "skills"
    / "context-handoff"
    / "scripts"
)
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import eocc_guard  # noqa: E402


def _write_transcript_lines(path: pathlib.Path, records: list[dict]) -> None:
    lines = [json.dumps(rec) for rec in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestRegimeResolution(unittest.TestCase):
    def test_default_regime_is_60k_45k(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(eocc_guard.resolve_regime(), (60000, 45000, 36000))

    def test_named_presets(self) -> None:
        cases = {
            "60k/45k": (60000, 45000, 36000),
            "48k/36k": (48000, 36000, 28800),
            "32k/24k": (32000, 24000, 19200),
            "50k/40k": (50000, 40000, 32000),
        }
        for preset, expected in cases.items():
            with self.subTest(preset=preset):
                with mock.patch.dict(os.environ, {"EOCC_REGIME": preset}, clear=True):
                    self.assertEqual(eocc_guard.resolve_regime(), expected)

    def test_explicit_env_overrides(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"EOCC_REGIME": "32k/24k", "EOCC_TOTAL_LIMIT": "70000", "EOCC_TOKEN_THRESHOLD": "50000"},
            clear=True,
        ):
            self.assertEqual(eocc_guard.resolve_regime(), (70000, 50000, 40000))


class TestTokenExtractionAndTailRead(unittest.TestCase):
    def test_antigravity_tail_skips_trailing_generic_null_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = pathlib.Path(tmp) / "transcript.jsonl"
            # Pad > 64 KB with old low-token records so tail-read skips them.
            filler = {
                "type": "USER_INPUT",
                "content": "x" * 1000,
                "input_tokens": 500,
            }
            records = [filler for _ in range(75)]
            records.append(
                {
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 40000,
                    "cache_read_tokens": 7000,
                    "output_tokens": 1000,
                }
            )
            # Regression: trailing GENERIC records with null token fields.
            records.append(
                {
                    "type": "GENERIC",
                    "input_tokens": None,
                    "cache_read_tokens": None,
                    "output_tokens": None,
                }
            )
            records.append({"type": "GENERIC", "content": "status"})
            _write_transcript_lines(tpath, records)
            self.assertGreater(tpath.stat().st_size, 65536)
            self.assertEqual(eocc_guard.latest_active_tokens(str(tpath)), 48000)

    def test_claude_and_gemini_token_shapes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            claude_t = pathlib.Path(tmp) / "claude.jsonl"
            _write_transcript_lines(
                claude_t,
                [
                    {
                        "type": "assistant",
                        "message": {
                            "usage": {
                                "input_tokens": 12000,
                                "cache_creation_input_tokens": 3000,
                                "cache_read_input_tokens": 31000,
                                "output_tokens": 500,
                            }
                        },
                    }
                ],
            )
            self.assertEqual(eocc_guard.latest_active_tokens(str(claude_t)), 46500)

            gemini_session = pathlib.Path(tmp) / "gemini_session.json"
            gemini_session.write_text(
                json.dumps(
                    {
                        "messages": [
                            {"type": "user", "content": "hi"},
                            {
                                "type": "gemini",
                                "tokens": {
                                    "input": 20000,
                                    "cached": 25000,
                                    "output": 1000,
                                    "total": 46000,
                                },
                            },
                        ]
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            self.assertEqual(eocc_guard.latest_active_tokens(str(gemini_session)), 46000)

            gemini_usage_meta = pathlib.Path(tmp) / "gemini_meta.json"
            gemini_usage_meta.write_text(
                json.dumps({"usageMetadata": {"totalTokenCount": 49500}}),
                encoding="utf-8",
            )
            self.assertEqual(eocc_guard.latest_active_tokens(str(gemini_usage_meta)), 49500)


class TestEoCCStateMachineAndHostContracts(unittest.TestCase):
    def test_state_transitions_and_plugin_data_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = pathlib.Path(tmp) / "transcript.jsonl"
            plugin_data = pathlib.Path(tmp) / "pdata"
            payload = {
                "hookEventName": "PreInvocation",
                "conversationId": "conv-123",
                "transcriptPath": str(tpath),
            }

            with mock.patch.dict(os.environ, {"PLUGIN_DATA": str(plugin_data)}, clear=True):
                # 1) Below threshold -> idle, {}
                _write_transcript_lines(
                    tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 30000}]
                )
                self.assertEqual(eocc_guard.process_payload(payload), {})

                # 2) Cross soft threshold (45k) -> soft_warned (no metadata by default)
                _write_transcript_lines(
                    tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 46000}]
                )
                soft_out = eocc_guard.process_payload(payload)
                sys_msg = soft_out["injectSteps"][0]["systemMessage"]
                self.assertNotIn("metadata", sys_msg)
                self.assertIn("EoCC Soft Compaction", sys_msg["systemMessage"])
                self.assertIn("46,000", sys_msg["systemMessage"])

                state_file = plugin_data / "eocc-state" / "conv-123.json"
                self.assertTrue(state_file.is_file())
                self.assertEqual(json.loads(state_file.read_text())["state"], "soft_warned")

                # 3) Repeated turn still soft_warned -> {}
                _write_transcript_lines(
                    tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 50000}]
                )
                self.assertEqual(eocc_guard.process_payload(payload), {})

                # 4) Cross hard limit (60k) -> hard_warned (no metadata by default)
                _write_transcript_lines(
                    tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 61000}]
                )
                hard_out = eocc_guard.process_payload(payload)
                hard_msg = hard_out["injectSteps"][0]["systemMessage"]
                self.assertNotIn("metadata", hard_msg)
                self.assertIn("EoCC Hard Limit", hard_msg["systemMessage"])
                self.assertEqual(json.loads(state_file.read_text())["state"], "hard_warned")

                # 5) Repeated turn within +15K step -> suppressed {}
                _write_transcript_lines(
                    tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 68000}]
                )
                self.assertEqual(eocc_guard.process_payload(payload), {})

                # 5b) Continued growth >= +15K above last hard warning -> re-warns
                _write_transcript_lines(
                    tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 76000}]
                )
                rewarn_out = eocc_guard.process_payload(payload)
                rewarn_msg = rewarn_out["injectSteps"][0]["systemMessage"]
                self.assertIn("EoCC Hard Limit", rewarn_msg["systemMessage"])
                self.assertIn("76,000", rewarn_msg["systemMessage"])
                self.assertEqual(
                    json.loads(state_file.read_text())["last_warned_tokens"], 76000
                )

                # 5c) Within +15K of new 76k watermark -> suppressed {}
                self.assertEqual(eocc_guard.process_payload(payload), {})

                # 6) Drop below 0.8 * threshold (36k) -> re-arm to idle
                _write_transcript_lines(
                    tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 35000}]
                )
                self.assertEqual(eocc_guard.process_payload(payload), {})
                self.assertEqual(json.loads(state_file.read_text())["state"], "idle")

                # 7) Rise >= threshold again -> soft warning fires again
                _write_transcript_lines(
                    tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 46000}]
                )
                rearmed_out = eocc_guard.process_payload(payload)
                self.assertIn("injectSteps", rearmed_out)

    def test_hard_rewarn_disable_and_opt_in_user_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = pathlib.Path(tmp) / "transcript.jsonl"
            plugin_data = pathlib.Path(tmp) / "pdata"
            payload = {
                "hookEventName": "PreInvocation",
                "conversationId": "conv-optin",
                "transcriptPath": str(tpath),
            }
            _write_transcript_lines(
                tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 62000}]
            )
            with mock.patch.dict(
                os.environ,
                {
                    "PLUGIN_DATA": str(plugin_data),
                    "EOCC_HARD_REWARN_STEP": "0",
                    "EOCC_AGY_USER_MARKDOWN": "1",
                },
                clear=True,
            ):
                first = eocc_guard.process_payload(payload)
                sys_msg = first["injectSteps"][0]["systemMessage"]
                self.assertIn("EoCC Hard Limit", sys_msg["metadata"]["user_markdown"])
                _write_transcript_lines(
                    tpath, [{"type": "PLANNER_RESPONSE", "input_tokens": 95000}]
                )
                self.assertEqual(eocc_guard.process_payload(payload), {})

    def test_eocc_state_dir_precedence_and_claude_gemini_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = pathlib.Path(tmp) / "custom-state"
            plugin_data = pathlib.Path(tmp) / "pdata"
            tpath = pathlib.Path(tmp) / "claude.jsonl"
            _write_transcript_lines(
                tpath, [{"message": {"usage": {"input_tokens": 47000}}}]
            )

            with mock.patch.dict(
                os.environ,
                {"EOCC_STATE_DIR": str(state_dir), "PLUGIN_DATA": str(plugin_data)},
                clear=True,
            ):
                claude_payload = {
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": "claude-1",
                    "transcript_path": str(tpath),
                }
                c_out = eocc_guard.process_payload(claude_payload)
                self.assertEqual(c_out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
                self.assertIn("47,000", c_out["hookSpecificOutput"]["additionalContext"])
                self.assertTrue((state_dir / "claude-1.json").is_file())
                self.assertFalse((plugin_data / "eocc-state").exists())

                gemini_payload = {
                    "hook_event_name": "BeforeAgent",
                    "session_id": "gemini-1",
                    "transcript_path": str(tpath),
                }
                g_out = eocc_guard.process_payload(gemini_payload)
                self.assertEqual(g_out["hookSpecificOutput"]["hookEventName"], "BeforeAgent")
                self.assertIn("47,000", g_out["hookSpecificOutput"]["additionalContext"])


class TestPreToolUseLCW2Guard(unittest.TestCase):
    def test_small_and_bounded_reads_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            small = pathlib.Path(tmp) / "small.txt"
            small.write_text("hello\nworld\n", encoding="utf-8")
            big = pathlib.Path(tmp) / "big.txt"
            big.write_text("line\n" * 10000, encoding="utf-8")

            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(
                    eocc_guard.process_payload(
                        {
                            "hookEventName": "PreToolUse",
                            "toolCall": {"name": "read_file", "args": {"Path": str(small)}},
                        }
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    eocc_guard.process_payload(
                        {
                            "hookEventName": "PreToolUse",
                            "toolCall": {
                                "name": "read_file",
                                "args": {"Path": str(big), "StartLine": 1, "EndLine": 50},
                            },
                        }
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    eocc_guard.process_payload(
                        {
                            "hook_event_name": "PreToolUse",
                            "session_id": "c1",
                            "tool_name": "Read",
                            "tool_input": {"file_path": str(small)},
                        }
                    ),
                    {},
                )
                self.assertEqual(
                    eocc_guard.process_payload(
                        {
                            "hook_event_name": "BeforeTool",
                            "tool_name": "Read",
                            "tool_input": {"file_path": str(small)},
                        }
                    ),
                    {"decision": "allow"},
                )

    def test_oversized_multiline_text_across_hosts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            big = pathlib.Path(tmp) / "big.log"
            big.write_text(("entry line for testing\n") * 2500, encoding="utf-8")
            self.assertGreater(big.stat().st_size, 32768)

            with mock.patch.dict(os.environ, {}, clear=True):
                # Antigravity -> overwrite StartLine/EndLine
                agy_res = eocc_guard.process_payload(
                    {
                        "hookEventName": "PreToolUse",
                        "toolCall": {"name": "read_file", "args": {"Path": str(big)}},
                    }
                )
                self.assertEqual(agy_res["decision"], "allow")
                self.assertEqual(agy_res["overwrite"]["StartLine"], 1)
                self.assertLessEqual(agy_res["overwrite"]["EndLine"], 200)

                # Claude Code -> updatedInput with offset & limit
                claude_res = eocc_guard.process_payload(
                    {
                        "hook_event_name": "PreToolUse",
                        "session_id": "c1",
                        "tool_name": "Read",
                        "tool_input": {"file_path": str(big)},
                    }
                )
                hook_out = claude_res["hookSpecificOutput"]
                self.assertEqual(hook_out["permissionDecision"], "allow")
                self.assertEqual(hook_out["updatedInput"]["offset"], 1)
                self.assertLessEqual(hook_out["updatedInput"]["limit"], 200)

                # Gemini CLI -> deny with bounded suggestion
                gemini_res = eocc_guard.process_payload(
                    {
                        "hook_event_name": "BeforeTool",
                        "tool_name": "Read",
                        "tool_input": {"file_path": str(big)},
                    }
                )
                self.assertEqual(gemini_res["decision"], "deny")
                self.assertIn("selective_read.py", gemini_res["reason"])

    def test_minified_single_line_and_jsonl_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            minified = pathlib.Path(tmp) / "bundle.jsonl"
            minified.write_text('{"k":"' + ("a" * 40000) + '"}\n', encoding="utf-8")

            with mock.patch.dict(os.environ, {}, clear=True):
                res = eocc_guard.process_payload(
                    {
                        "hookEventName": "PreToolUse",
                        "toolCall": {"name": "read_file", "args": {"Path": str(minified)}},
                    }
                )
                self.assertEqual(res["decision"], "deny")
                self.assertIn("selective_read.py", res["reason"])
                self.assertIn("--transcript-summary", res["reason"])

    def test_pdf_gating_and_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            single_pdf = pathlib.Path(tmp) / "one.pdf"
            single_pdf.write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Page>>endobj\n%%EOF\n")

            multi_pdf = pathlib.Path(tmp) / "multi.pdf"
            multi_pdf.write_bytes(
                b"%PDF-1.4\n1 0 obj<</Type/Pages/Count 3>>endobj\n"
                b"2 0 obj<</Type/Page>>endobj\n3 0 obj<</Type/Page>>endobj\n%%EOF\n"
            )

            oversized_pdf = pathlib.Path(tmp) / "big.pdf"
            oversized_pdf.write_bytes(b"%PDF-1.4\n" + b"0" * 210000)

            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(
                    eocc_guard.process_payload(
                        {
                            "hookEventName": "PreToolUse",
                            "toolCall": {"name": "read_file", "args": {"Path": str(single_pdf)}},
                        }
                    ),
                    {"decision": "allow"},
                )
                for p in (multi_pdf, oversized_pdf):
                    res = eocc_guard.process_payload(
                        {
                            "hookEventName": "PreToolUse",
                            "toolCall": {"name": "read_file", "args": {"Path": str(p)}},
                        }
                    )
                    self.assertEqual(res["decision"], "deny")
                    self.assertIn("selective_read.py", res["reason"])

            with mock.patch.dict(os.environ, {"EOCC_ALLOW_RAW_READ": "1"}, clear=True):
                self.assertEqual(
                    eocc_guard.process_payload(
                        {
                            "hookEventName": "PreToolUse",
                            "toolCall": {"name": "read_file", "args": {"Path": str(oversized_pdf)}},
                        }
                    ),
                    {"decision": "allow"},
                )

    def test_malformed_stdin_fails_open(self) -> None:
        for bad in ("{not valid json", "[]", ""):
            buf = io.StringIO()
            with mock.patch.object(sys, "stdin", io.StringIO(bad)):
                with redirect_stdout(buf):
                    rc = eocc_guard.main([])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue()), {})

            buf_tool = io.StringIO()
            with mock.patch.object(sys, "stdin", io.StringIO(bad)):
                with redirect_stdout(buf_tool):
                    rc_tool = eocc_guard.main(["--event", "PreToolUse"])
            self.assertEqual(rc_tool, 0)
            self.assertEqual(json.loads(buf_tool.getvalue()), {"decision": "allow"})


if __name__ == "__main__":
    unittest.main()
