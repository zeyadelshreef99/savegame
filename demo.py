#!/usr/bin/env python3
"""30-second Savegame demo, in a throwaway temp project.

Story: checkpoint -> agent breaks files + writes a bad decision into
memory -> tests red -> one restore -> files and memory back, tests green,
bad decision gone from memory.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAVEGAME = [sys.executable, str(HERE / "savegame.py")]


def run(cmd, cwd, env, check=True):
    print("$ " + " ".join(str(c) for c in cmd))
    proc = subprocess.run(cmd, cwd=cwd, env=env, text=True,
                          capture_output=True)
    if proc.stdout.strip():
        print(proc.stdout.rstrip())
    if proc.returncode != 0 and check:
        print(proc.stderr, file=sys.stderr)
        raise SystemExit("demo step failed: %s" % cmd)
    return proc


def main():
    with tempfile.TemporaryDirectory(prefix="savegame-demo-") as tmp:
        root = Path(tmp) / "clinic-booking"
        root.mkdir()
        env = {**os.environ, "SAVEGAME_STATE_DIR": str(Path(tmp) / "state"),
               "GIT_AUTHOR_NAME": "demo", "GIT_AUTHOR_EMAIL": "demo@demo",
               "GIT_COMMITTER_NAME": "demo", "GIT_COMMITTER_EMAIL": "demo@demo"}
        run(["git", "init", "--quiet"], root, env)
        (root / ".gitignore").write_text(".lmb/\n__pycache__/\n")
        (root / "cache.py").write_text(
            "BACKEND = 'sqlite'\n\ndef get(key):\n    return BACKEND + ':' + key\n")
        (root / "test_cache.py").write_text(
            "from cache import get\nassert get('k') == 'sqlite:k'\nprint('tests green')\n")
        (root / ".lmb").mkdir()
        (root / ".lmb" / "memory.md").write_text(
            "# Project memory\n\n"
            "## [dec:20261222-aaaaaa] Session cache: SQLite chosen\n"
            "- kind: decision\n- rejected: Redis\n\n"
            "Single server; caching stays in SQLite.\n")
        run(["git", "add", "-A"], root, env)
        run(["git", "commit", "--quiet", "-m", "init"], root, env)

        print("\n--- 1. checkpoint before the agent runs ---")
        out = run(SAVEGAME + ["checkpoint", "before agent"], root, env)
        cp_id = out.stdout.split()[1]

        print("\n--- 2. agent breaks files and memory ---")
        (root / "cache.py").write_text("BACKEND = 'redis'\n")  # get() deleted
        (root / "half_done.py").write_text("# agent left this behind\n")
        with open(root / ".lmb" / "memory.md", "a") as fh:
            fh.write("\n## [dec:20261222-bbbbbb] Switch everything to Redis\n"
                     "- kind: decision\n\nAgent's bad idea.\n")
        proc = run([sys.executable, "test_cache.py"], root, env, check=False)
        print("tests now: %s" % ("RED" if proc.returncode else "green"))
        assert proc.returncode != 0

        print("\n--- 3. restore preview (writes nothing) ---")
        run(SAVEGAME + ["restore", cp_id], root, env)

        print("\n--- 4. restore --apply: files + memory together ---")
        run(SAVEGAME + ["restore", cp_id, "--apply"], root, env)

        print("\n--- 5. verify ---")
        run([sys.executable, "test_cache.py"], root, env)
        memory = (root / ".lmb" / "memory.md").read_text()
        assert "Switch everything to Redis" not in memory, "bad decision still in memory"
        assert not (root / "half_done.py").exists()
        print("memory: bad Redis decision gone, SQLite decision intact")
        print("\nDEMO OK: one restore brought back files AND memory.")


if __name__ == "__main__":
    main()
