# Savegame — a save game for AI agents: your memory and files, checkpointed together, in a file you own

Checkpoint your project's files **and** the agent's memory (`.lmb/memory.md`, Local Memory Bridge repo-mode format) together, and restore both to the same point with one command. When an agent goes wrong, the code comes back *and* the bad decision leaves its memory — so it doesn't repeat the same mistake from the same assumption.

Prototype status: checkpoint/list/restore only. No import/brief yet. Design + competitor research is in the launch issues.

Stdlib-only Python 3.10+. Needs `git` on PATH (object store + ignore rules). Your own `.git` is never touched. Snapshots live in a separate git store per project under `%LOCALAPPDATA%\savegame` on Windows or `$XDG_STATE_HOME/savegame` (default `~/.local/state/savegame`) elsewhere. To select a different base, including the previous Windows location, use `--state-dir` or `SAVEGAME_STATE_DIR`. The flag takes precedence.

## Use

```bash
# Before letting an agent loose
python3 savegame.py checkpoint "before refactor"

# ...agent breaks things, writes a bad decision into memory...

python3 savegame.py list                 # checkpoints + drift vs now
python3 savegame.py restore <id>         # preview only, writes nothing
python3 savegame.py restore <id> --apply # execute (safety checkpoint first)
```

`--project-dir DIR` targets another project (default: current folder, resolved to the git top-level). `--max-file-size-mb N` changes the per-file size cap (default 25).

Exit codes: `0` for success (including a preview), `1` for a runtime error, `2` for incorrect usage. If an apply fails partway through, check the reported changes and preview the safety checkpoint before rolling back.

## What a checkpoint captures

- Tracked files + untracked **non-ignored** files (git's own ignore rules).
- `.lmb/memory.md` always, even if gitignored.
- Skipped and reported, never silently: ignored files, secret-looking filenames (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `*credentials*`), files over the size cap, and symlinks whose target is absolute or escapes the project (never followed). Relative in-project symlinks (including dangling ones) and non-ignored empty directories are captured and restored.
- Each checkpoint has a JSON manifest (id, time, label, tree hash, memory hash, file list, skipped list) next to the shadow store.
- Manifests use UTF-8 and store project-relative file names with `/` separators. Savegame joins them to the project root using native paths when reading or restoring files.

## Restore safety rules

1. Preview by default; `--apply` is the only way to write.
2. An automatic safety checkpoint is taken before any apply — a restore is itself reversible.
3. Deletion is limited to in-scope files shown in the preview. Ignored, secret, and oversize paths are never touched.
4. Pre-flight checks (all blobs readable, no symlinked parent dirs, checkpoint belongs to this project) abort before anything is written.
5. Files and memory restore together; if apply fails mid-way, the error names what was written/deleted and the safety checkpoint to return to.

## Demo + tests

```bash
python3 demo.py                          # 30-second story, temp project
python3 -m unittest discover -s tests -v # temp projects only
```

### Windows verification

Tested on Windows 11 (build 26300), Python 3.12.9 and Git 2.49.0.windows.1. Checks included a locked file and a case-only rename. If two paths differ only by case, use the checkpoint's spelling before retrying the restore. Symlink restores remain unverified on Windows because the test account lacked permission to create symlinks.

In temporary Git and non-Git projects, preview, apply and undo preserved CRLF and binary data under a 235-character path containing Unicode. Longer paths depend on the host configuration. This machine could not create the test path beyond 260 characters.

## Honest limits of this prototype

- Symlinks with absolute or project-escaping targets are skipped (reported), not restored.
- Only the executable bit is preserved on POSIX. Windows records regular files as `100644`. Other permissions, ownership and xattrs are not captured.
- Binary files work (exact bytes via git blobs) but count against the size cap like everything else.
- Multi-file apply is not truly atomic (no filesystem gives that); pre-flight + safety checkpoint + explicit failure report is the guard.
- No `--include .env` escrow, no hooks, no MCP, no import/brief yet.

## Contributing / license

See [CONTRIBUTING.md](CONTRIBUTING.md) — note the required AI-assistance disclosure and the restore-safety red lines. Planned work is in the issues. MIT licensed, see [LICENSE](LICENSE).
