"""Fixture rebuilds preserve published data until every redaction check succeeds."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "runner"))
import rebuild


class RebuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=REPO, prefix=".rebuild-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.raw_root = self.root / "raw"
        self.raw_root.mkdir()

    def fixture(self, sid="S01", mode="dev"):
        scenario = self.root / "scenarios" / (sid + "-toy")
        scenario.mkdir(parents=True, exist_ok=True)
        (scenario / "scenario.json").write_text(json.dumps({"id": sid}))
        dest = scenario / "fixtures" / "claude-code-toy" / mode
        dest.mkdir(parents=True)
        (dest / "meta.json").write_text(json.dumps({"recorded": "stamp", "attempt": 3,
                                                    "claude_code": "toy"}))
        (dest / "original").write_text("original fixture bytes")
        raw = self.raw_root / f"{sid}-{mode}-stamp"
        raw.mkdir()
        (raw / "ledger.json").write_text(json.dumps({"target": {"name": "toy-target"}}))
        (raw / "prompts.json").write_text('["synthetic prompt"]')
        (raw / "truth.jsonl").write_text("")
        (raw / "frames").mkdir()
        return dest, raw

    def snapshot(self, dest):
        return {p.relative_to(dest).as_posix(): p.read_bytes()
                for p in dest.rglob("*") if p.is_file()}

    def run_rebuild(self):
        self.assertIsNotNone(rebuild, "rebuild helper is missing")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            status = rebuild.rebuild(self.raw_root, root=self.root)
        return status, output.getvalue()

    def test_rebuild_preserves_metadata_and_is_idempotent(self):
        dest, raw = self.fixture()
        self.assertIsNotNone(rebuild, "rebuild helper is missing")
        with patch.object(rebuild.redact, "deny_terms", return_value=[]):
            status, output = self.run_rebuild()
            self.assertEqual(status, 0)
            self.assertIn("changed", output)
            self.assertEqual(json.loads((dest / "meta.json").read_text()),
                             {"recorded": "stamp", "attempt": 3, "claude_code": "toy", "redactor": 2})
            self.assertTrue((raw / "ledger.json").exists())
            before = self.snapshot(dest)
            status, output = self.run_rebuild()
        self.assertEqual(status, 0)
        self.assertIn("unchanged", output)
        self.assertEqual(self.snapshot(dest), before)

    def test_failure_preserves_original_and_continues_to_other_fixtures(self):
        bad, raw = self.fixture("S01")
        good, _ = self.fixture("S02", "eval")
        (raw / "prompts.json").unlink()
        before = self.snapshot(bad)
        self.assertIsNotNone(rebuild, "rebuild helper is missing")
        with patch.object(rebuild.redact, "deny_terms", return_value=[]):
            status, output = self.run_rebuild()
        self.assertEqual(status, 1)
        self.assertIn("failed", output)
        self.assertIn("changed", output)
        self.assertEqual(self.snapshot(bad), before)
        self.assertTrue((good / "frames.jsonl").exists())

    def test_metadata_is_scanned_before_publishing(self):
        dest, _ = self.fixture()
        meta = json.loads((dest / "meta.json").read_text())
        meta["extra"] = "PRIVATE_METADATA_SENTINEL"
        (dest / "meta.json").write_text(json.dumps(meta))
        before = self.snapshot(dest)
        self.assertIsNotNone(rebuild, "rebuild helper is missing")
        with patch.object(rebuild.redact, "deny_terms", return_value=["PRIVATE_METADATA_SENTINEL"]):
            status, output = self.run_rebuild()
        self.assertEqual(status, 1)
        self.assertIn("failed", output)
        self.assertNotIn("PRIVATE_METADATA_SENTINEL", output)
        self.assertEqual(self.snapshot(dest), before)

    def test_build_failure_preserves_original(self):
        dest, _ = self.fixture()
        before = self.snapshot(dest)
        self.assertIsNotNone(rebuild, "rebuild helper is missing")
        with patch.object(rebuild.redact, "build", side_effect=ValueError("bad raw fixture")):
            status, _ = self.run_rebuild()
        self.assertEqual(status, 1)
        self.assertEqual(self.snapshot(dest), before)

    def test_missing_raw_match_preserves_original(self):
        dest, raw = self.fixture()
        raw.rename(raw.with_name("unmatched"))
        before = self.snapshot(dest)
        status, output = self.run_rebuild()
        self.assertEqual(status, 1)
        self.assertIn("failed", output)
        self.assertEqual(self.snapshot(dest), before)

    def test_replacement_failure_restores_original(self):
        dest, _ = self.fixture()
        before = self.snapshot(dest)
        rename = Path.rename
        def fail_install(path, target):
            if path.name == "rebuilt":
                raise OSError("simulated install failure")
            return rename(path, target)
        self.assertIsNotNone(rebuild, "rebuild helper is missing")
        with patch.object(rebuild.redact, "deny_terms", return_value=[]), patch.object(Path, "rename", fail_install):
            status, output = self.run_rebuild()
        self.assertEqual(status, 1)
        self.assertIn("failed", output)
        self.assertEqual(self.snapshot(dest), before)

    def test_failed_rollback_retains_recovery_copy(self):
        dest, _ = self.fixture()
        before = self.snapshot(dest)
        rename = Path.rename
        def fail_install_and_rollback(path, target):
            if path.name in ("rebuilt", "original"):
                raise OSError("simulated filesystem failure")
            return rename(path, target)
        with patch.object(rebuild.redact, "deny_terms", return_value=[]), patch.object(Path, "rename", fail_install_and_rollback):
            status, output = self.run_rebuild()
        self.assertEqual(status, 1)
        backups = list(dest.parent.glob(".dev-rebuild-*/original"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(self.snapshot(backups[0]), before)
        self.assertIn("recovery", output)


if __name__ == "__main__":
    unittest.main()
