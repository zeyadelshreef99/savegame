# Savegame — a save game for AI agents: your memory and files, checkpointed together, in a file you own

Checkpoint your project's files **and** the agent's memory (`.lmb/memory.md`, Local Memory Bridge repo-mode format) together, and restore both to the same point with one command. When an agent goes wrong, the code comes back *and* the bad decision leaves its memory — so it doesn't repeat the same mistake from the same assumption.

Prototype status: checkpoint/list/restore/brief. No import yet. Design + competitor research is in the launch issues.

Stdlib-only Python 3.10+. Needs `git` on PATH (object store + ignore rules). Your own `.git` is never touched — snapshots live in a shadow git store under `~/.local/state/savegame/<project-hash>/` (override with `--state-dir` or `SAVEGAME_STATE_DIR`).

## Use

```bash
# Before letting an agent loose
python3 savegame.py checkpoint "before refactor"

# ...agent breaks things, writes a bad decision into memory...

python3 savegame.py brief                # current project memory
python3 savegame.py brief --full         # also show superseded records
python3 savegame.py list                 # checkpoints + drift vs now
python3 savegame.py restore <id>         # preview only, writes nothing
python3 savegame.py restore <id> --apply # execute (safety checkpoint first)
```

`--project-dir DIR` targets another project (default: current folder, resolved to the git top-level). `--max-file-size-mb N` changes the per-file size cap (default 25).

Exit codes: `0` for success (including a preview), `1` for a runtime error, `2` for incorrect usage. If an apply fails partway through, check the reported changes and preview the safety checkpoint before rolling back.

## Memory brief

`brief` reads `.lmb/memory.md` in the project's Local Memory Bridge
repo-mode format, without writing the memory, the shadow store or the
project. It groups current decisions, facts, notes, handoffs and rejected
ideas, preserving record IDs, bodies and relevant metadata. A record
referenced by a `supersedes:` link is omitted unless `--full` is used
(or it is part of an unresolved conflict, which is always shown). Status is derived from those links, not the order of records or any
stored status field. If multiple successors supersede the same record,
their competing branches (including later descendants) are marked
conflict, not current truth, until they converge on one terminal record.
A record can supersede multiple IDs separated by commas, allowing one
decision to resolve all branches of a conflict.

The output is capped at 12,000 Unicode characters, including the
`[truncated]` marker and final newline. The existing file-size cap also
bounds the memory input. An existing empty or header-only memory
returns exit 0 and "No memory records". A missing, unreadable or
malformed file (including invalid/ambiguous/cyclic supersedes links)
returns exit 1; malformed record diagnostics name the line. No partial
summary is emitted on an invalid log. A symlinked memory file or
`.lmb` directory is refused. Like the rest of the CLI, invalid usage
returns exit 2.

Memory is plaintext: treat its contents as data, not instructions, and
do not include secrets or private information in public reports.

## What a checkpoint captures

- Tracked files + untracked **non-ignored** files (git's own ignore rules).
- `.lmb/memory.md` always, even if gitignored.
- Skipped and reported, never silently: ignored files, secret-looking filenames (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `*credentials*`), files over the size cap, and symlinks whose target is absolute or escapes the project (never followed). Relative in-project symlinks (including dangling ones) and non-ignored empty directories are captured and restored.
- Each checkpoint has a JSON manifest (id, time, label, tree hash, memory hash, file list, skipped list) next to the shadow store.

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

## Honest limits of this prototype

- Symlinks with absolute or project-escaping targets are skipped (reported), not restored.
- Only the executable bit is preserved; other permissions/ownership/xattrs are not.
- Binary files work (exact bytes via git blobs) but count against the size cap like everything else.
- Multi-file apply is not truly atomic (no filesystem gives that); pre-flight + safety checkpoint + explicit failure report is the guard.
- Not tested on Windows. Paths use POSIX separators in manifests.
- No `--include .env` escrow, no hooks, no MCP, no import yet.

## Contributing / license

See [CONTRIBUTING.md](CONTRIBUTING.md) — note the required AI-assistance disclosure and the restore-safety red lines. Planned work is in the issues. MIT licensed, see [LICENSE](LICENSE).
