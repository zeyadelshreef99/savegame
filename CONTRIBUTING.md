# Contributing

Savegame is a prototype. Small, well-tested changes are very welcome; large rewrites are not, yet. If you want to build something big, open an issue first so we can agree on scope before you spend the time.

## Setup

- Python 3.10+ (standard library only — no dependencies, and please keep it that way; a new dependency needs a strong reason in the PR).
- `git` on PATH (the shadow object store and ignore rules use it).

## Running the tests and demo

```bash
python3 -m unittest discover -s tests -v   # all tests, temp projects only
python3 demo.py                            # 30-second end-to-end story
```

Every test runs in a temporary directory; nothing touches a real repo. New behavior needs a test. Bug fixes need a regression test that fails before the fix.

## AI assistance disclosure (required)

AI-assisted contributions are welcome, but they must be disclosed in the PR description: which tool/model helped, and what you personally verified (tests run, manual checks, edge cases tried). Undisclosed AI-generated code will be closed without review. The same rule applies to issues: if an AI drafted it, say so.

## Start small

- Prefer issues labelled `good first issue` for your first PR.
- One change per PR. Keep diffs reviewable.
- Match the existing style: stdlib only, explicit error messages that tell the user what happened and what to do next, no silent failures.
- Honest claims only: do not document or announce behavior that is not implemented and tested. If something is untested (e.g. Windows), say so plainly.

## Restore safety is a red line

This tool exists to undo damage; a restore that deletes user work once kills it. These rules are non-negotiable, and PRs that weaken any of them will not be merged:

1. **Preview by default.** `restore` writes nothing without `--apply`.
2. **Safety checkpoint first.** Every apply takes an automatic safety checkpoint of the current state before writing, so a restore is itself reversible.
3. **Deletion is scoped.** Only in-scope files shown in the preview may be deleted. Ignored, secret-looking, oversize, and out-of-project paths are never touched.
4. **Pre-flight before writing.** All blobs readable, no symlinked parent dirs, checkpoint belongs to this project — any failure aborts before anything is written.
5. **Files and memory together.** No half-restored states; if apply fails mid-way, the error must name what was written/deleted and the safety checkpoint id to return to.
6. **The user's `.git` is never touched** — HEAD, index, and stash included. Snapshots live in the shadow store outside the project.
7. **Secrets stay out.** Secret-looking filenames are skipped and reported by default, never silently captured.

If your change touches `enumerate_scope`, `diff_against`, or `do_restore`, add tests proving the relevant rule still holds, and call it out explicitly in the PR description.

## Reporting bugs

Include: OS and Python version, `git --version`, the exact command, what you expected, what happened, and the checkpoint manifest if the bug involves a restore (redact file contents/paths you consider private). A minimal reproduction in a temp folder is worth more than a long description.
