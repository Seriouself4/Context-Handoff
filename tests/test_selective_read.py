"""Tests for skills/context-handoff/scripts/selective_read.py."""

from __future__ import annotations

import io
import json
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

import selective_read  # noqa: E402


def build_synthetic_pdf(pages_text: list[str]) -> bytes:
    """Build a minimal, valid multi-page PDF 1.4 byte stream."""
    objects: list[bytes] = []
    # 1: Catalog, 2: Pages, 3: Font
    kids_refs = []
    page_obj_nums = []
    next_num = 4
    for _ in pages_text:
        page_obj_nums.append(next_num)
        kids_refs.append(f"{next_num} 0 R".encode("ascii"))
        next_num += 2  # page + content stream

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(
        b"<< /Type /Pages /Kids [ "
        + b" ".join(kids_refs)
        + f" ] /Count {len(pages_text)} >>".encode("ascii")
    )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    for idx, text in enumerate(pages_text):
        p_num = page_obj_nums[idx]
        c_num = p_num + 1
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET\n".encode("latin-1")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {c_num} 0 R >>".encode("ascii")
        )
        objects.append(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{i} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


class TestSelectiveRead(unittest.TestCase):
    def test_limit_clamping_and_window_pagination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fpath = pathlib.Path(tmp) / "long.txt"
            fpath.write_text("0123456789" * 1200, encoding="utf-8")  # 12,000 chars

            out1 = io.StringIO()
            with redirect_stdout(out1):
                rc = selective_read.main([str(fpath), "--offset", "0", "--limit", "99999"])
            self.assertEqual(rc, 0)
            lines = out1.getvalue().splitlines()
            self.assertIn("[chars 0..8000 of 12000 | next_offset=8000 | eof=false", lines[0])
            self.assertEqual(len("\n".join(lines[1:])), 8000)

            out2 = io.StringIO()
            with redirect_stdout(out2):
                rc2 = selective_read.main([str(fpath), "--offset", "8000", "--limit", "8000", "--json"])
            self.assertEqual(rc2, 0)
            win2 = json.loads(out2.getvalue())
            self.assertEqual(win2["offset"], 8000)
            self.assertEqual(win2["end"], 12000)
            self.assertIsNone(win2["next_offset"])
            self.assertTrue(win2["eof"])

    def test_search_ignore_case_and_truncation_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fpath = pathlib.Path(tmp) / "search.log"
            rows = [f"row {i}: NeedleValue_{i} " + ("pad" * 120) for i in range(60)]
            fpath.write_text("\n".join(rows) + "\n", encoding="utf-8")

            out = io.StringIO()
            with redirect_stdout(out):
                rc = selective_read.main(
                    [
                        str(fpath),
                        "--search",
                        "needlevalue_\\d+",
                        "--ignore-case",
                        "--context",
                        "200",
                        "--max-matches",
                        "50",
                    ]
                )
            self.assertEqual(rc, 0)
            rendered = out.getvalue()
            self.assertLessEqual(len(rendered), 8001)
            self.assertIn("NeedleValue_0", rendered)
            self.assertIn("truncated", rendered)

    def test_transcript_summary_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = pathlib.Path(tmp) / "transcript.jsonl"
            tpath.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "step_index": 1,
                                "type": "PLANNER_RESPONSE",
                                "input_tokens": 42000,
                                "output_tokens": 300,
                                "tool_calls": [{"name": "read_file"}],
                                "content": "Reading bounded file slice",
                            }
                        ),
                        "raw-non-json-entry",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out = io.StringIO()
            with redirect_stdout(out):
                rc = selective_read.main([str(tpath), "--transcript-summary"])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("[step 1 | PLANNER_RESPONSE | tok=42300]", text)
            self.assertIn("tools=read_file", text)
            self.assertIn("[line 2 | raw] raw-non-json-entry", text)

    def test_multipage_pdf_via_real_pdftotext_and_missing_binary_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = pathlib.Path(tmp) / "sample.pdf"
            pdf_path.write_bytes(
                build_synthetic_pdf(["Page One AlphaMarker", "Page Two BetaMarker"])
            )

            out_p2 = io.StringIO()
            with redirect_stdout(out_p2):
                rc = selective_read.main([str(pdf_path), "--pages", "2-2"])
            self.assertEqual(rc, 0)
            self.assertIn("Page Two BetaMarker", out_p2.getvalue())
            self.assertNotIn("AlphaMarker", out_p2.getvalue())

            out_search = io.StringIO()
            with redirect_stdout(out_search):
                rc_s = selective_read.main([str(pdf_path), "--search", "AlphaMarker"])
            self.assertEqual(rc_s, 0)
            self.assertIn("AlphaMarker", out_search.getvalue())

            # Graceful error when pdftotext is missing.
            err = io.StringIO()
            with mock.patch.object(selective_read, "_find_pdftotext", return_value=None):
                with redirect_stderr(err):
                    rc_missing = selective_read.main([str(pdf_path)])
            self.assertEqual(rc_missing, 2)
            self.assertIn("pdftotext binary not found", err.getvalue())


if __name__ == "__main__":
    unittest.main()
