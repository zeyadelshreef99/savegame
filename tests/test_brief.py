"""CLI tests for brief using synthetic, disposable memory files only."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parent.parent / "savegame.py"
OLD = "dec:20261222-aaaaaa"
NEW = "dec:20261223-bbbbbb"
OTHER = "dec:20261223-cccccc"
NEXT = "dec:20261224-dddddd"


def record(ident, title, kind="decision", supersedes=None, body="Text"):
    link = f"- supersedes: {supersedes}\n" if supersedes else ""
    return f"## [{ident}] {title}\n- kind: {kind}\n{link}\n{body}\n\n"


class BriefTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "project"
        self.root.mkdir()
        self.memory = self.root / ".lmb" / "memory.md"
        self.memory.parent.mkdir()
        self.state = Path(self.tmp.name) / "state"

    def brief(self, *args, text=None):
        if text is not None:
            self.memory.write_text(text, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(CLI), "--project-dir", str(self.root),
             "--state-dir", str(self.state), "brief", *args],
            capture_output=True, text=True, encoding="utf-8",
            env={**os.environ, "PYTHONUTF8": "1"})

    def test_active_and_full(self):
        text = "# Project memory\n\n" + record(OLD, "Old decision") + record(
            NEW, "New decision", supersedes=OLD)
        result = self.brief(text=text)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("New decision", result.stdout)
        self.assertNotIn("Old decision", result.stdout)
        result = self.brief("--full")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[superseded]", result.stdout)
        self.assertIn("Old decision", result.stdout)
        self.assertEqual(self.memory.read_text(encoding="utf-8"), text)
        self.assertFalse(self.state.exists())

    def test_conflicting_successors_and_descendants(self):
        parent = record(OLD, "Old")
        left = record(NEW, "First branch", supersedes=OLD)
        right = record(OTHER, "Second branch", supersedes=OLD)
        descendant = record(NEXT, "Branch update", supersedes=NEW)
        for text in (parent + left + right + descendant,
                     parent + right + left + descendant):
            result = self.brief(text=text)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Conflicts (not current truth)", result.stdout)
            for title in ("First branch", "Second branch", "Branch update"):
                self.assertIn(title, result.stdout)
            self.assertEqual(result.stdout.count("[conflict]"), 3)
            self.assertNotIn("[active]", result.stdout)

    def test_merge_resolves_conflicting_successors(self):
        parent = record(OLD, "Old")
        left = record(NEW, "First branch", supersedes=OLD)
        right = record(OTHER, "Second branch", supersedes=OLD)
        merged = record(NEXT, "Merged decision", supersedes=f"{NEW}, {OTHER}")
        for text in (parent + left + right + merged, merged + right + parent + left):
            with self.subTest(text=text):
                result = self.brief(text=text)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("[active] Merged decision", result.stdout)
                self.assertNotIn("[conflict]", result.stdout)
                self.assertNotIn("First branch", result.stdout)
                self.assertNotIn("Second branch", result.stdout)
                result = self.brief("--full")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.count("[superseded]"), 3)
                self.assertIn("[superseded] First branch", result.stdout)
                self.assertIn("[superseded] Second branch", result.stdout)
                self.assertEqual(self.memory.read_text(encoding="utf-8"), text)
                self.assertFalse(self.state.exists())

    def test_merge_must_reach_every_branch(self):
        third = "dec:20261224-eeeeee"
        partial = "dec:20261225-ffffff"
        final = "dec:20261226-123abc"
        text = (record(OLD, "Old")
                + record(NEW, "First branch", supersedes=OLD)
                + record(OTHER, "Second branch", supersedes=OLD)
                + record(NEXT, "Branch update", supersedes=NEW)
                + record(third, "Third branch", supersedes=OLD)
                + record(partial, "Partial merge", supersedes=f"{NEXT},{OTHER}"))
        result = self.brief(text=text)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("[conflict]"), 5)
        self.assertNotIn("[active]", result.stdout)
        text += record(final, "Final merge", supersedes=f"{partial}, {third}")
        result = self.brief(text=text)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[active] Final merge", result.stdout)
        self.assertNotIn("[conflict]", result.stdout)

    def test_repeated_target_does_not_create_a_fork(self):
        text = record(OLD, "Old") + record(
            NEW, "New", supersedes=f"{OLD},  {OLD}")
        result = self.brief(text=text)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[active] New", result.stdout)
        self.assertNotIn("[conflict]", result.stdout)

    def test_invalid_multi_target_links_fail_closed(self):
        parent = record(OLD, "Old")
        for text, diagnostic in (
            (parent + record(NEW, "Missing", supersedes=f"{OLD}, {OTHER}"),
             "no matching record"),
            (parent + record(NEW, "Empty", supersedes=f"{OLD},"), "empty supersedes"),
            (parent + record(NEW, "Empty", supersedes=f",{OLD}"), "empty supersedes"),
            (parent + record(NEW, "Empty", supersedes=f"{OLD}, ,{OLD}"), "empty supersedes"),
            (parent + record(NEW, "Self", supersedes=f"{OLD}, {NEW}"), "cyclic supersedes"),
            (parent + record(NEW, "First", supersedes=f"{OLD}, {OTHER}")
             + record(OTHER, "Second", supersedes=NEW), "cyclic supersedes"),
        ):
            with self.subTest(text=text):
                result = self.brief(text=text)
                self.assertEqual(result.returncode, 1)
                self.assertIn("line ", result.stderr)
                self.assertIn(diagnostic, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.state.exists())

    def test_grouped_metadata_and_unicode(self):
        text = ("# Project memory\n\n"
                + record("fact:20261222-123abc", "事实", "fact")
                + record("note:20261222-123abd", "Note", "note")
                + record("hand:20261222-123abe", "Handoff", "handoff")
                + record("rej:20261222-123abf", "Rejected", "rejected",
                         body="Do not revisit without approval.")
                + "## [dec:20261222-123aba] Decision\n"
                  "- kind: decision\n- rejected: Redis\n"
                  "- revisit-when: demand increases\n\nOptions:\n- SQLite\n")
        result = self.brief(text=text)
        self.assertEqual(result.returncode, 0, result.stderr)
        for heading in ("Decisions", "Facts", "Notes", "Handoffs", "Rejected"):
            self.assertIn("## " + heading, result.stdout)
        self.assertIn("事实", result.stdout)
        self.assertIn("revisit-when: demand increases", result.stdout)
        self.assertIn("- SQLite", result.stdout)

    def test_malformed_header_is_not_folded_into_body(self):
        result = self.brief(text=record(OLD, "Old") + "## [bad] broken\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("line 6", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_missing_link_duplicate_and_cycle_fail_closed(self):
        for text in (
            record(NEW, "Missing", supersedes=OLD),
            record(OLD, "First") + record(OLD, "Duplicate"),
            record(OLD, "Self", supersedes=OLD),
            record(OLD, "First", supersedes=NEW) + record(NEW, "Second", supersedes=OLD),
        ):
            with self.subTest(text=text):
                result = self.brief(text=text)
                self.assertEqual(result.returncode, 1)
                self.assertIn("line ", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_empty_and_missing(self):
        result = self.brief()
        self.assertEqual(result.returncode, 1)
        self.assertIn("no memory file", result.stderr)
        for text in ("", "# Project memory\n"):
            result = self.brief(text=text)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("No memory records", result.stdout)
        self.assertFalse(self.state.exists())

    def test_character_cap(self):
        result = self.brief(text=record(OLD, "Long", body="汉" * 20000))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLessEqual(len(result.stdout), 12000)
        self.assertIn("[truncated]", result.stdout)

    def test_symlink_memory_is_refused(self):
        outside = Path(self.tmp.name) / "outside.md"
        outside.write_text(record(OLD, "Outside"), encoding="utf-8")
        try:
            self.memory.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        result = self.brief()
        self.assertEqual(result.returncode, 1)
        self.assertIn("symlink", result.stderr)
        self.assertNotIn("Outside", result.stdout)

    def test_out_of_order_and_stored_status_ignored(self):
        text = record(NEW, "New", supersedes=OLD) + record(OLD, "Old")
        text = text.replace("- kind: decision", "- kind: decision\n- status: active")
        result = self.brief(text=text)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("New", result.stdout)
        self.assertNotIn("Old", result.stdout)

    def test_malformed_metadata_and_invalid_utf8(self):
        for meta in ("- kind: wrong", "- supersedes: ", "- kind decision",
                     "- kind: note\n- kind: decision"):
            with self.subTest(meta=meta):
                result = self.brief(text=f"## [{OLD}] Old\n{meta}\n")
                self.assertEqual(result.returncode, 1)
                self.assertIn("line ", result.stderr)
                self.assertEqual(result.stdout, "")
        self.memory.write_bytes(b"\xff")
        result = self.brief()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot read", result.stderr)

    def test_symlink_memory_parent_is_refused(self):
        outside = Path(self.tmp.name) / "external"
        outside.mkdir()
        (outside / "memory.md").write_text(record(OLD, "Outside"), encoding="utf-8")
        self.memory.parent.rmdir()
        try:
            self.memory.parent.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        result = self.brief()
        self.assertEqual(result.returncode, 1)
        self.assertIn("symlink", result.stderr)
        self.assertNotIn("Outside", result.stdout)

    def test_restored_memory_drives_brief(self):
        self.memory.write_text(record(OLD, "Before"), encoding="utf-8")
        cmd = [sys.executable, str(CLI), "--project-dir", str(self.root),
               "--state-dir", str(self.state)]
        checkpoint = subprocess.run(cmd + ["checkpoint", "before"],
                                    capture_output=True, text=True)
        self.assertEqual(checkpoint.returncode, 0, checkpoint.stderr)
        ident = checkpoint.stdout.split()[1]
        result = self.brief(text=record(OLD, "Before") + record(
            NEW, "Bad decision", supersedes=OLD))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Bad decision", result.stdout)
        restore = subprocess.run(cmd + ["restore", ident, "--apply"],
                                 capture_output=True, text=True)
        self.assertEqual(restore.returncode, 0, restore.stderr)
        result = self.brief()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Before", result.stdout)
        self.assertNotIn("Bad decision", result.stdout)
