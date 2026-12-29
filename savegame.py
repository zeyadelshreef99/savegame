#!/usr/bin/env python3
"""Savegame prototype: checkpoint/restore an AI agent's files + memory together.

A checkpoint snapshots the project working tree (tracked files + untracked
non-ignored files + the agent memory file `.lmb/memory.md`) into a shadow
git object store that lives OUTSIDE the project. The user's own `.git`
(HEAD, index, stash) is never touched.

Restore is preview-by-default. `--apply` first takes an automatic safety
checkpoint of the current state, then writes/deletes exactly what the
preview showed — files and memory together, or (on pre-flight failure)
nothing at all.

Stdlib only. Requires `git` on PATH for the object store and ignore rules.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

MEMORY_REL = ".lmb/memory.md"
DEFAULT_MAX_FILE_MB = 25

# Filenames that are never snapshotted by default (secrets stay out).
SECRET_NAME_RE = re.compile(
    r"(^\.env($|\.(?!example$|sample$|template$))"  # .env, .env.local, ...
    r"|\.(pem|key|p12|pfx)$"
    r"|^id_(rsa|dsa|ecdsa|ed25519)(\.|$)"
    r"|(^|[._-])credentials?([._-]|$)"
    r"|\.netrc$)",
    re.IGNORECASE,
)


class SavegameError(Exception):
    pass


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def run_git(args, *, git_dir=None, work_tree=None, index_file=None,
            input_bytes=None, check=True):
    env = dict(os.environ)
    # Never let the user's repo config/hooks interfere with the shadow store.
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    if git_dir is not None:
        env["GIT_DIR"] = str(git_dir)
    if work_tree is not None:
        env["GIT_WORK_TREE"] = str(work_tree)
    if index_file is not None:
        env["GIT_INDEX_FILE"] = str(index_file)
    proc = subprocess.run(
        ["git", *args], input=input_bytes, capture_output=True, env=env)
    if check and proc.returncode != 0:
        raise SavegameError(
            "git %s failed: %s. No files restored. "
            "Check the project and state directory permissions, then retry."
            % (args[0], proc.stderr.decode(errors="replace").strip()))
    return proc


def project_root(start: Path) -> Path:
    """Git top-level if inside a repo, else the directory itself."""
    start = start.resolve()
    proc = subprocess.run(
        ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
        capture_output=True)
    if proc.returncode == 0:
        return Path(proc.stdout.decode().strip()).resolve()
    return start


def is_git_repo(root: Path) -> bool:
    return (root / ".git").exists()


def state_dir_for(root: Path, override: str | None) -> Path:
    if override:
        base = Path(override).expanduser().resolve()
    elif os.environ.get("SAVEGAME_STATE_DIR"):
        base = Path(os.environ["SAVEGAME_STATE_DIR"]).expanduser().resolve()
    elif sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"]) / "savegame"
    else:
        xdg = os.environ.get("XDG_STATE_HOME")
        base = (Path(xdg) if xdg else Path.home() / ".local" / "state") / "savegame"
    digest = hashlib.sha256(str(root).encode()).hexdigest()[:16]
    return base / digest


# --------------------------------------------------------------------------
# file enumeration (the snapshot scope)
# --------------------------------------------------------------------------

def _ls_files(root: Path, *extra: str) -> list[str]:
    proc = run_git(["-C", str(root), "ls-files", "-z", *extra])
    out = proc.stdout.decode(errors="surrogateescape")
    return [p for p in out.split("\0") if p]


def _link_target_inside(rel, target):
    """Relative symlink target staying inside the project (lexical;
    the target need not exist, so dangling links round-trip)."""
    if not target or os.path.isabs(target):
        return False
    parts = list(Path(rel).parent.parts)
    for part in Path(target).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return False
            parts.pop()
        else:
            parts.append(part)
    return True


def _empty_dirs(root):
    """Non-ignored empty directories (git cannot track these)."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"
                       and not (Path(dirpath) / d).is_symlink()]
        if Path(dirpath) == root or any(Path(dirpath).iterdir()):
            continue
        rel = Path(dirpath).relative_to(root).as_posix()
        ignored = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", "--", rel])
        if ignored.returncode != 0:
            found.append(rel)
    return sorted(found)


def enumerate_scope(root: Path, max_bytes: int):
    """Return (in_scope, skipped).

    in_scope: list of dicts {path, size, mode} for regular files that a
    checkpoint would capture right now.
    skipped: list of {path, reason} for everything deliberately left out
    (ignored, secret-looking, oversize, symlink, non-regular).
    """
    skipped: list[dict] = []
    candidates: set[str] = set()

    if is_git_repo(root):
        candidates.update(_ls_files(root))  # tracked (index)
        candidates.update(_ls_files(root, "--others", "--exclude-standard"))
        for p in _ls_files(root, "--others", "--ignored", "--exclude-standard"):
            if p != MEMORY_REL:
                skipped.append({"path": p, "reason": "ignored"})
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in (".git",)]
            for name in filenames:
                rel = Path(dirpath, name).relative_to(root).as_posix()
                candidates.add(rel)

    # Memory always in scope, even if gitignored (design decision).
    if (root / MEMORY_REL).exists() or (root / MEMORY_REL).is_symlink():
        candidates.add(MEMORY_REL)
        skipped = [s for s in skipped if s["path"] != MEMORY_REL]

    in_scope: list[dict] = []
    for rel in sorted(candidates):
        if rel.startswith(".git/") or rel == ".git":
            continue
        path = root / rel
        if rel != MEMORY_REL and SECRET_NAME_RE.search(Path(rel).name):
            skipped.append({"path": rel, "reason": "secret-looking filename"})
            continue
        if path.is_symlink():
            target = os.readlink(path)
            if not _link_target_inside(rel, target):
                skipped.append({"path": rel, "reason":
                                "symlink target outside project (never followed)"})
                continue
            in_scope.append({"path": rel, "mode": "120000",
                             "size": len(os.fsencode(target))})
            continue
        if not path.exists():
            continue  # tracked but deleted: nothing to capture or report
        if not path.is_file():
            skipped.append({"path": rel, "reason": "not a regular file"})
            continue
        if rel != MEMORY_REL and SECRET_NAME_RE.search(Path(rel).name):
            skipped.append({"path": rel, "reason": "secret-looking filename"})
            continue
        size = path.stat().st_size
        if size > max_bytes:
            skipped.append({
                "path": rel,
                "reason": "oversize (%d bytes > %d limit)" % (size, max_bytes),
            })
            continue
        # X_OK on Windows only tests existence, not a POSIX execute bit.
        mode = "100755" if os.name != "nt" and os.access(path, os.X_OK) else "100644"
        in_scope.append({"path": rel, "size": size, "mode": mode})

    known = {e["path"] for e in in_scope}
    for rel in _empty_dirs(root):
        if rel not in known:
            in_scope.append({"path": rel, "mode": "040000", "size": 0})
    in_scope.sort(key=lambda e: e["path"])
    return in_scope, skipped


# --------------------------------------------------------------------------
# shadow store + manifests
# --------------------------------------------------------------------------

class Store:
    def __init__(self, root: Path, state_override: str | None):
        self.root = root
        self.dir = state_dir_for(root, state_override)
        self.git_dir = self.dir / "shadow.git"
        self.manifests = self.dir / "manifests"

    def ensure(self):
        self.manifests.mkdir(parents=True, exist_ok=True)
        if not self.git_dir.exists():
            self.dir.mkdir(parents=True, exist_ok=True)
            run_git(["init", "--bare", "--quiet", str(self.git_dir)])

    def _shadow(self, args, input_bytes=None, index_file=None):
        return run_git(args, git_dir=self.git_dir, work_tree=self.root,
                       index_file=index_file, input_bytes=input_bytes)

    def write_blob(self, data: bytes) -> str:
        proc = self._shadow(["hash-object", "-w", "--stdin"], input_bytes=data)
        return proc.stdout.decode().strip()

    def read_blob(self, sha: str) -> bytes:
        return self._shadow(["cat-file", "blob", sha]).stdout

    def blob_exists(self, sha: str) -> bool:
        proc = run_git(["cat-file", "-e", sha], git_dir=self.git_dir,
                       work_tree=self.root, check=False)
        return proc.returncode == 0

    def write_tree(self, files: list[dict]) -> str:
        with tempfile.NamedTemporaryFile(
                dir=self.dir, prefix="index-", delete=False) as tf:
            index_file = Path(tf.name)
        index_file.unlink()  # git wants to create it
        try:
            if files:
                lines = "".join(
                    "%s %s\t%s\n" % (f["mode"], f["sha"], f["path"])
                    for f in files)
                self._shadow(["update-index", "--index-info"],
                             input_bytes=lines.encode(), index_file=index_file)
            proc = self._shadow(["write-tree"], index_file=index_file)
            return proc.stdout.decode().strip()
        finally:
            index_file.unlink(missing_ok=True)

    def save_manifest(self, manifest: dict):
        path = self.manifests / (manifest["id"] + ".json")
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    def load_manifests(self) -> list[dict]:
        if not self.manifests.exists():
            return []
        out = []
        for p in sorted(self.manifests.glob("*.json")):
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except (ValueError, OSError) as exc:
                raise SavegameError(
                    "corrupt manifest %s: %s. No files restored. "
                    "Check read permissions or recover the manifest from a backup."
                    % (p, exc))
        out.sort(key=lambda m: m["created_at"])
        return out

    def resolve(self, ident: str) -> dict:
        manifests = self.load_manifests()
        exact = [m for m in manifests if m["id"] == ident]
        if exact:
            return exact[0]
        prefix = [m for m in manifests if m["id"].startswith(ident)]
        if len(prefix) == 1:
            return prefix[0]
        if not prefix:
            raise SavegameError(
                "no checkpoint matching %r; nothing written. "
                "Run `list` in this project and copy a checkpoint ID." % ident)
        raise SavegameError(
            "%r is ambiguous: %s; nothing written. "
            "Use the full ID from `list`."
            % (ident, ", ".join(m["id"] for m in prefix)))


# --------------------------------------------------------------------------
# checkpoint / list / restore
# --------------------------------------------------------------------------

def do_checkpoint(store: Store, label: str, max_bytes: int,
                  quiet: bool = False) -> dict:
    store.ensure()
    in_scope, skipped = enumerate_scope(store.root, max_bytes)
    files = []
    for entry in in_scope:
        path = store.root / entry["path"]
        if entry["mode"] == "120000":
            data = os.fsencode(os.readlink(path))
        elif entry["mode"] == "040000":
            data = b""
        else:
            data = path.read_bytes()
        sha = store.write_blob(data)
        files.append({**entry, "sha": sha, "size": len(data)})
    tree = store.write_tree([f for f in files if f["mode"] != "040000"])
    now = datetime.now(timezone.utc)
    ident = now.strftime("%Y%m%d-%H%M%S") + "-" + tree[:6]
    # Avoid id collision for two checkpoints in the same second.
    existing = {m["id"] for m in store.load_manifests()}
    suffix = 2
    base_id = ident
    while ident in existing:
        ident = "%s-%d" % (base_id, suffix)
        suffix += 1
    memory = next((f for f in files if f["path"] == MEMORY_REL), None)
    manifest = {
        "id": ident,
        "created_at": now.isoformat(),
        "label": label,
        "project_root": str(store.root),
        "tree": tree,
        "memory_sha": memory["sha"] if memory else None,
        "files": files,
        "skipped": skipped,
    }
    store.save_manifest(manifest)
    if not quiet:
        print("checkpoint %s  %s" % (ident, label or ""))
        print("  %d files captured%s" % (
            len(files),
            ", memory included" if memory else ", NO memory file (%s absent)" % MEMORY_REL))
        for s in skipped:
            print("  skipped %-40s %s" % (s["path"], s["reason"]))
    return manifest


def current_hashes(store: Store, max_bytes: int):
    in_scope, skipped = enumerate_scope(store.root, max_bytes)
    hashes = {}
    for entry in in_scope:
        path = store.root / entry["path"]
        if entry["mode"] == "120000":
            data = os.fsencode(os.readlink(path))
        elif entry["mode"] == "040000":
            data = b""
        else:
            data = path.read_bytes()
        hashes[entry["path"]] = (entry["mode"], git_blob_sha(data))
    return hashes, skipped


def diff_against(store: Store, manifest: dict, max_bytes: int):
    """(to_write, to_delete, unchanged, skipped_now) vs current worktree."""
    hashes, skipped_now = current_hashes(store, max_bytes)
    wanted = {f["path"]: f for f in manifest["files"]}
    if os.name == "nt":
        # A case-only rename can put the same file on both lists. The
        # deletion would then remove the file we just restored.
        names = {}
        for rel in (*wanted, *hashes):
            previous = names.setdefault(os.path.normcase(rel), rel)
            if previous != rel:
                raise SavegameError(
                    "paths differ only by case: %r and %r; nothing written. "
                    "Resolve the spelling before retrying." % (previous, rel))
    to_write = [f for p, f in sorted(wanted.items())
                if hashes.get(p) != (f.get("mode", "100644"), f["sha"])]
    to_delete = sorted(p for p in hashes if p not in wanted)
    unchanged = sum(1 for p, f in wanted.items()
                    if hashes.get(p) == (f.get("mode", "100644"), f["sha"]))
    return to_write, to_delete, unchanged, skipped_now


def do_list(store: Store, max_bytes: int):
    manifests = store.load_manifests()
    if not manifests:
        print("no checkpoints yet for %s" % store.root)
        return
    for m in manifests:
        to_write, to_delete, _, _ = diff_against(store, m, max_bytes)
        print("%s  %s  %d files  label=%r  (vs now: %d to restore, %d to delete)"
              % (m["id"], m["created_at"][:19], len(m["files"]),
                 m["label"], len(to_write), len(to_delete)))


def _validate_manifest_paths(manifest: dict):
    for f in manifest["files"]:
        p = Path(f["path"])
        if p.anchor or ".." in p.parts:
            raise SavegameError(
                "unsafe path in manifest: %r; nothing written. "
                "Choose a different checkpoint from `list`." % f["path"])


def do_restore(store: Store, ident: str, apply: bool, max_bytes: int):
    manifest = store.resolve(ident)
    _validate_manifest_paths(manifest)
    if manifest.get("project_root") != str(store.root):
        raise SavegameError(
            "checkpoint belongs to %s, not %s; nothing written. "
            "Check --project-dir and run `list` in the original project."
            % (manifest.get("project_root"), store.root))
    to_write, to_delete, unchanged, skipped_now = diff_against(
        store, manifest, max_bytes)

    print("restore %s  label=%r" % (manifest["id"], manifest["label"]))
    for f in to_write:
        exists = (store.root / f["path"]).exists()
        tag = "memory" if f["path"] == MEMORY_REL else ("overwrite" if exists else "recreate")
        print("  %-10s %s" % (tag, f["path"]))
    for p in to_delete:
        tag = "memory" if p == MEMORY_REL else "delete"
        print("  %-10s %s (created after checkpoint, in scope)" % (tag, p))
    print("  %d unchanged, %d out-of-scope paths untouched (ignored/secret/oversize)"
          % (unchanged, len(skipped_now)))

    if not to_write and not to_delete:
        print("already at this checkpoint; nothing to do.")
        return manifest
    if not apply:
        print("preview only — nothing written. Re-run with --apply to execute.")
        return manifest

    # Pre-flight: every blob must be readable, and no parent dir of a
    # target may be a symlink (writing through it could escape the root).
    blobs = {}
    for f in to_write:
        if not store.blob_exists(f["sha"]):
            raise SavegameError(
                "blob %s for %s missing from shadow store; nothing written. "
                "Recover the store from a backup or choose another checkpoint."
                % (f["sha"][:10], f["path"]))
        blobs[f["path"]] = store.read_blob(f["sha"])
        parent = (store.root / f["path"]).parent
        probe = parent
        while probe != store.root and store.root in probe.parents:
            if probe.is_symlink():
                raise SavegameError(
                    "parent %s is a symlink; nothing written. "
                    "Check the directory layout before retrying the preview." % probe)
            probe = probe.parent

    safety = do_checkpoint(
        store, "safety: before restore to %s" % manifest["id"],
        max_bytes, quiet=True)
    print("safety checkpoint %s taken (restore is itself reversible)"
          % safety["id"])

    for f in to_write:
        if f.get('mode') == '120000' and not _link_target_inside(f['path'], os.fsdecode(blobs[f['path']])):
            raise SavegameError('refusing symlink outside project: %s' % f['path'])
    done_write, done_delete = [], []
    try:
        for rel in to_delete:
            dest = store.root / rel
            if dest.is_dir() and not dest.is_symlink():
                dest.rmdir()
            else:
                dest.unlink()
            done_delete.append(rel)
            parent = dest.parent
            while (parent != store.root and parent.is_dir()
                   and not parent.is_symlink() and not any(parent.iterdir())):
                parent.rmdir()
                parent = parent.parent
        for f in to_write:
            dest = store.root / f["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            if f.get("mode") == "040000":
                if dest.is_symlink() or dest.is_file():
                    dest.unlink()
                dest.mkdir(exist_ok=True)
            elif f.get("mode") == "120000":
                if dest.is_dir() and not dest.is_symlink():
                    dest.rmdir()
                elif dest.is_symlink() or dest.exists():
                    dest.unlink()
                dest.symlink_to(os.fsdecode(blobs[f["path"]]))
            else:
                if dest.is_dir() and not dest.is_symlink():
                    dest.rmdir()
                fd, tmp_name = tempfile.mkstemp(
                    dir=dest.parent, prefix=dest.name + ".", suffix=".tmp")
                tmp = Path(tmp_name)
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(blobs[f["path"]])
                    tmp.chmod(0o755 if f.get("mode") == "100755" else 0o644)
                    os.replace(tmp, dest)
                finally:
                    tmp.unlink(missing_ok=True)
            done_write.append(f["path"])
        for f in manifest["files"]:
            if f.get("mode") == "040000":
                (store.root / f["path"]).mkdir(parents=True, exist_ok=True)
    except BaseException as e:
        raise SavegameError(
            "restore failed mid-apply (%s). Written: %s. Deleted: %s. "
            "Your pre-restore state is intact in safety checkpoint %s — "
            "run `restore %s --apply` to go back."
            % (e, done_write or "none", done_delete or "none",
               safety["id"], safety["id"]))
    print("restored: %d written, %d deleted (files + memory together)."
          % (len(done_write), len(done_delete)))
    return manifest


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

class SavegameParser(argparse.ArgumentParser):
    def error(self, message):
        super().error("%s. No command ran. See `%s --help`." % (message, self.prog))


def main(argv=None) -> int:
    parser = SavegameParser(
        prog="savegame",
        description="Save game for AI agents: checkpoint files + memory together.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Example:
  python3 savegame.py checkpoint "before refactor"
  # If the agent breaks something, copy the checkpoint ID from the list:
  python3 savegame.py list
  python3 savegame.py restore <id>          # preview only
  python3 savegame.py restore <id> --apply  # apply after reviewing the preview

Exit codes: 0 success, 1 runtime error, 2 usage error.""")
    parser.add_argument("--project-dir", default=".",
                        help="project folder (default: current directory)")
    parser.add_argument("--state-dir", default=None,
                        help="override state base dir (or set SAVEGAME_STATE_DIR)")
    parser.add_argument("--max-file-size-mb", type=float,
                        default=DEFAULT_MAX_FILE_MB,
                        help="skip files larger than this (default 25)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_cp = sub.add_parser("checkpoint", help="snapshot files + memory now")
    p_cp.add_argument("label", nargs="?", default="")
    sub.add_parser("list", help="list checkpoints and drift vs now")
    p_rs = sub.add_parser("restore", help="preview (default) or apply a restore")
    p_rs.add_argument("id")
    p_rs.add_argument("--apply", action="store_true",
                      help="actually write (default is preview only)")

    args = parser.parse_args(argv)
    root = project_root(Path(args.project_dir))
    if not root.is_dir():
        print("error: %s is not a directory. No command ran. "
              "Use --project-dir with an existing folder." % root, file=sys.stderr)
        return 2
    store = Store(root, args.state_dir)
    max_bytes = int(args.max_file_size_mb * 1024 * 1024)
    try:
        if args.cmd == "checkpoint":
            do_checkpoint(store, args.label, max_bytes)
        elif args.cmd == "list":
            do_list(store, max_bytes)
        elif args.cmd == "restore":
            do_restore(store, args.id, args.apply, max_bytes)
    except SavegameError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # A Windows pipe can use a narrower encoding than the console. Show
    # unrepresentable characters as escapes instead of losing the preview.
    if sys.platform == "win32" and sys.stdout is not None:
        sys.stdout.reconfigure(errors="backslashreplace")
    raise SystemExit(main())
