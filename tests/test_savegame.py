"""Tests for the Savegame checkpoint/restore prototype.

Every test builds a throwaway git project + throwaway state dir.
No real user repo is ever touched.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import savegame  # noqa: E402

MEMORY_V1 = """# Project memory

## [dec:20261222-aaaaaa] Session cache: SQLite chosen
- kind: decision
- rejected: Redis

Single server; caching stays in SQLite.
"""
MEMORY_BAD = MEMORY_V1 + """
## [dec:20261222-bbbbbb] Switch everything to Redis
- kind: decision

Agent's bad idea.
"""


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True,
                   capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t",
                        "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


class SavegameTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "project"
        self.root.mkdir()
        git(self.root, "init", "--quiet")
        (self.root / ".gitignore").write_text("ignored.txt\nbuild/\n.lmb/\n")
        (self.root / "app.py").write_text("print('v1')\n")
        (self.root / "keep.txt").write_text("keep\n")
        (self.root / "ignored.txt").write_text("ignored v1\n")
        (self.root / ".env").write_text("SECRET=test-value\n")
        (self.root / ".lmb").mkdir()
        (self.root / ".lmb" / "memory.md").write_text(MEMORY_V1)
        git(self.root, "add", ".gitignore", "app.py", "keep.txt")
        git(self.root, "commit", "--quiet", "-m", "init")
        self.store = savegame.Store(self.root, str(base / "state"))
        self.max_bytes = 25 * 1024 * 1024

    def tearDown(self):
        self.tmp.cleanup()

    def checkpoint(self, label="cp", max_bytes=None):
        with redirect_stdout(io.StringIO()):
            return savegame.do_checkpoint(
                self.store, label, max_bytes or self.max_bytes)

    def restore(self, ident, apply=False, max_bytes=None):
        buf = io.StringIO()
        with redirect_stdout(buf):
            savegame.do_restore(
                self.store, ident, apply, max_bytes or self.max_bytes)
        return buf.getvalue()

    # -- core round trip --------------------------------------------------
    def test_restore_undoes_modify_delete_add_and_memory(self):
        cp = self.checkpoint("before agent")
        # Agent wrecks things:
        (self.root / "app.py").write_text("print('broken')\n")
        (self.root / "keep.txt").unlink()
        (self.root / "new_file.py").write_text("agent made this\n")
        (self.root / ".lmb" / "memory.md").write_text(MEMORY_BAD)

        out = self.restore(cp["id"], apply=True)

        self.assertEqual((self.root / "app.py").read_text(), "print('v1')\n")
        self.assertEqual((self.root / "keep.txt").read_text(), "keep\n")
        self.assertFalse((self.root / "new_file.py").exists())
        memory = (self.root / ".lmb" / "memory.md").read_text()
        self.assertEqual(memory, MEMORY_V1)
        self.assertNotIn("Redis\n\nAgent", memory)
        self.assertIn("safety checkpoint", out)

    def test_memory_included_even_when_gitignored(self):
        # .lmb/ is in .gitignore in setUp, yet memory must be captured.
        cp = self.checkpoint()
        paths = [f["path"] for f in cp["files"]]
        self.assertIn(".lmb/memory.md", paths)
        self.assertIsNotNone(cp["memory_sha"])

    def test_ignored_and_secret_untouched(self):
        cp = self.checkpoint()
        skipped = {s["path"]: s["reason"] for s in cp["skipped"]}
        self.assertEqual(skipped.get("ignored.txt"), "ignored")
        self.assertIn("secret", skipped.get(".env", ""))
        # Change them after checkpoint; restore must not touch them.
        (self.root / "ignored.txt").write_text("ignored v2\n")
        (self.root / ".env").write_text("SECRET=changed-value\n")
        (self.root / "app.py").write_text("broken\n")
        self.restore(cp["id"], apply=True)
        self.assertEqual((self.root / "ignored.txt").read_text(), "ignored v2\n")
        self.assertEqual((self.root / ".env").read_text(), "SECRET=changed-value\n")
        self.assertEqual((self.root / "app.py").read_text(), "print('v1')\n")

    def test_preview_changes_nothing(self):
        cp = self.checkpoint()
        (self.root / "app.py").write_text("broken\n")
        (self.root / "extra.py").write_text("x\n")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()
                  and ".git" not in p.parts}
        out = self.restore(cp["id"], apply=False)
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()
                 and ".git" not in p.parts}
        self.assertEqual(before, after)
        self.assertIn("preview only", out)
        self.assertIn("extra.py", out)       # deletion shown in preview
        self.assertIn("app.py", out)
        # No safety checkpoint created by a preview.
        labels = [m["label"] for m in self.store.load_manifests()]
        self.assertFalse(any("safety" in l for l in labels))

    def test_safety_checkpoint_created_and_reversible(self):
        cp = self.checkpoint("good")
        (self.root / "app.py").write_text("agent version\n")
        self.restore(cp["id"], apply=True)
        manifests = self.store.load_manifests()
        safety = [m for m in manifests if m["label"].startswith("safety:")]
        self.assertEqual(len(safety), 1)
        # Restoring the safety checkpoint brings the agent version back.
        self.restore(safety[0]["id"], apply=True)
        self.assertEqual((self.root / "app.py").read_text(), "agent version\n")

    def test_oversize_file_skipped_and_reported(self):
        (self.root / "big.bin").write_bytes(b"x" * 2048)
        buf = io.StringIO()
        with redirect_stdout(buf):
            cp = savegame.do_checkpoint(self.store, "cp", max_bytes=1024)
        skipped = {s["path"]: s["reason"] for s in cp["skipped"]}
        self.assertIn("oversize", skipped.get("big.bin", ""))
        self.assertIn("big.bin", buf.getvalue())
        self.assertNotIn("big.bin", [f["path"] for f in cp["files"]])
        # Oversize file is out of scope: restore leaves it alone.
        self.restore(cp["id"], apply=True, max_bytes=1024)
        self.assertTrue((self.root / "big.bin").exists())

    def test_user_git_untouched(self):
        head_before = subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"],
            capture_output=True, text=True).stdout
        status_before = subprocess.run(
            ["git", "-C", str(self.root), "status", "--porcelain"],
            capture_output=True, text=True).stdout
        cp = self.checkpoint()
        (self.root / "app.py").write_text("broken\n")
        self.restore(cp["id"], apply=True)
        head_after = subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"],
            capture_output=True, text=True).stdout
        self.assertEqual(head_before, head_after)
        self.assertEqual(status_before, subprocess.run(
            ["git", "-C", str(self.root), "status", "--porcelain"],
            capture_output=True, text=True).stdout)
        # Shadow store lives outside the project.
        self.assertNotIn(str(self.root), str(self.store.git_dir))

    def test_symlink_skipped_not_followed(self):
        target = self.root / "keep.txt"
        link = self.root / "link.txt"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        cp = self.checkpoint()
        skipped = {s["path"]: s["reason"] for s in cp["skipped"]}
        self.assertIn("symlink", skipped.get("link.txt", ""))
        self.restore(cp["id"], apply=True)
        self.assertTrue(link.is_symlink())  # untouched

    def test_relative_symlinks_round_trip(self):
        (self.root / "real.txt").write_text( "real")
        (self.root / "realdir").mkdir()
        (self.root / "realdir/inner.txt").write_text( "inner")
        (self.root / "link.txt").symlink_to("real.txt")
        (self.root / "dangling.txt").symlink_to("missing.txt")
        (self.root / "dirlink").symlink_to("realdir")
        cp = self.checkpoint()
        for name in ("link.txt", "dangling.txt", "dirlink"):
            (self.root / name).unlink()
        self.restore(cp["id"], apply=True)
        self.assertEqual(os.readlink(self.root / "link.txt"), "real.txt")
        self.assertEqual(os.readlink(self.root / "dangling.txt"), "missing.txt")
        self.assertEqual(os.readlink(self.root / "dirlink"), "realdir")

    def test_empty_dirs_round_trip_and_ignored_skipped(self):
        (self.root / "empty").mkdir()
        (self.root / "nested" / "empty").mkdir(parents=True)
        (self.root / "ignored-empty").mkdir()
        (self.root / ".gitignore").write_text( "ignored-empty/" + chr(10))
        cp = self.checkpoint()
        (self.root / "empty").rmdir()
        (self.root / "nested" / "empty").rmdir()
        (self.root / "ignored-empty").rmdir()
        self.restore(cp["id"], apply=True)
        self.assertTrue((self.root / "empty").is_dir())
        self.assertTrue((self.root / "nested" / "empty").is_dir())
        self.assertFalse((self.root / "ignored-empty").exists())

    def test_link_and_empty_dir_replaced_by_files_restore(self):
        (self.root / "real.txt").write_text( "real")
        (self.root / "link.txt").symlink_to("real.txt")
        (self.root / "empty").mkdir()
        cp = self.checkpoint()
        (self.root / "link.txt").unlink()
        (self.root / "link.txt").write_text( "now a file")
        (self.root / "empty").rmdir()
        (self.root / "empty").write_text( "now a file")
        self.restore(cp["id"], apply=True)
        self.assertEqual(os.readlink(self.root / "link.txt"), "real.txt")
        self.assertTrue((self.root / "empty").is_dir())

    def test_executable_bit_round_trip(self):
        script = self.root / "run.sh"
        script.write_text("#!/bin/sh\necho hi\n")
        script.chmod(0o755)
        cp = self.checkpoint()
        script.chmod(0o644)
        script.write_text("broken\n")
        self.restore(cp["id"], apply=True)
        self.assertTrue(os.access(script, os.X_OK))
        self.assertIn("echo hi", script.read_text())

    def test_list_and_prefix_resolution(self):
        cp = self.checkpoint("listed")
        buf = io.StringIO()
        with redirect_stdout(buf):
            savegame.do_list(self.store, self.max_bytes)
        self.assertIn(cp["id"], buf.getvalue())
        self.assertIn("listed", buf.getvalue())
        # Unique prefix resolves.
        resolved = self.store.resolve(cp["id"][:8])
        self.assertEqual(resolved["id"], cp["id"])
        with self.assertRaises(savegame.SavegameError):
            self.store.resolve("does-not-exist")

    def test_manifest_is_valid_json_with_tree(self):
        cp = self.checkpoint()
        manifest_file = self.store.manifests / (cp["id"] + ".json")
        data = json.loads(manifest_file.read_text())
        self.assertEqual(data["tree"], cp["tree"])
        self.assertTrue(self.store.blob_exists(data["memory_sha"]))


if __name__ == "__main__":
    unittest.main()
