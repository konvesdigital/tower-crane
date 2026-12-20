#!/usr/bin/env python3
"""
checkpoint_git.py - the `checkpoint` action's git mechanics across both repos in this folder (the
outer/inner repo split):
  - the OUTER project repo (this folder's own root - project_progress.md, consumers\\,
    change_requests\\, config.local.json)
  - the INNER toolkit\\ repo (this file's own SHARED_ROOT) - only touched if it exists and has
    pending changes.

The doc-editing half of checkpoint (updating project_progress.md's Current Status / Next Up /
Decisions / Work Log) stays a separate step, not handled by this script.

Untracked-file safety: `git add -u` (stage modifications/deletions to files git already tracks)
is always safe and runs automatically. A genuinely untracked file in either repo is surfaced and
must be explicitly resolved (staged via --include/--include-all, or explicitly left alone via
--skip-untracked) before anything is committed. A skipped file that shared_resources\\CATALOG.md
names also stops the run, so a catalog row is never pushed without its entry file.

Leak-scan-first ordering: toolkit\\ is published first, through git_publish.publish(). Its pending
changes (tracked + whichever untracked files get resolved into this round) are staged, then scanned
against origin/main via check_file_surface.py's `--head-sha worktree` mode (the gate), before
anything is committed in either repo. A FAIL unstages toolkit\\ and skips its commit/push for this
run, but does not block the outer repo. Every run also retries a commit whose push failed earlier,
even when nothing new is staged.

last_reviewed_sha self-heal: after a successful toolkit\\ push, this script advances
update_toolkit.py's trust anchor (.last_reviewed_sha) to the new HEAD directly.

Usage:
  <python_launcher> scripts\\checkpoint_git.py --message "<summary>"
      [--include PATH [PATH ...]] [--include-all] [--skip-untracked]
      [--standing-constraints-note "<one-line reason>"]

Exit codes: 0 = fully succeeded (or nothing to do); 1 = a failure occurred partway through
(leak-scan FAIL, unresolved Standing-Constraints disclosure, a commit/push failure) - read the
printed report for what still needs attention; 2 = untracked files need resolving first - nothing
was touched, safe to just re-run with the right flag once decided.

Run from anywhere; resolves both repo roots relative to this script's own location, not the
caller's cwd.
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_lib import get_shared_config
import update_toolkit as ut
import git_publish as gp
from check_shared_resource_hosts import parse_catalog

TOOLKIT_ROOT = Path(__file__).resolve().parent.parent
OUTER_ROOT = TOOLKIT_ROOT.parent


def _git(root, args, check=False):
    return subprocess.run(['git', '-C', str(root)] + args, capture_output=True,
                           encoding='utf-8', errors='replace', check=check)


def _run_child(cmd):
    """Runs a child script and returns (returncode, combined output). The child's output is
    decoded as UTF-8 with replacement (never the Windows locale codec, which fails on UTF-8
    output and leaves the captured text as None), and the child is told to write UTF-8. A
    nonzero exit with no output is reported as an explicit error line, never as empty text."""
    proc = subprocess.run(cmd, capture_output=True, encoding='utf-8', errors='replace',
                          env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    out = (proc.stdout or '') + (proc.stderr or '')
    if proc.returncode != 0 and not out.strip():
        out = '[ERROR] %s exited %d and printed nothing.\n' % (Path(cmd[1]).name, proc.returncode)
    return proc.returncode, out


def is_repo(root):
    return (Path(root) / '.git').exists()


def has_origin(root):
    return 'origin' in _git(root, ['remote']).stdout.split()


def tracked_dirty(root):
    """`git status --porcelain` output, TRACKED changes only (untracked files excluded). Used for
    the end-of-run clean check: a leftover untracked file is often the deliberate, correct outcome
    of --skip-untracked/a partial --include, not a problem to warn about - only a lingering
    tracked-file change (something that should have been committed but wasn't) is."""
    return _git(root, ['status', '--porcelain', '--untracked-files=no']).stdout.strip()


def porcelain_status(root):
    """(tracked_changed, untracked): both are lists of repo-relative paths from `git status
    --porcelain -z`. -z gives NUL-delimited, unquoted paths - the plain LF form wraps a path in
    literal "..." (with backslash-escapes) whenever it contains characters like a space+parens
    combo, a quote, a backslash, or non-ASCII bytes, and a naive line[3:] slice then captures those
    quote characters as part of the path, breaking any later `git add --` on it. A rename emits two
    consecutive NUL-terminated fields (new path, then old path); only the new path is kept,
    matching the LF form's old ' -> '-split behavior."""
    proc = _git(root, ['status', '--porcelain', '-z'])
    fields = proc.stdout.split('\0')
    tracked, untracked = [], []
    i = 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if not entry:
            continue
        code, path = entry[:2], entry[3:]
        if 'R' in code or 'C' in code:
            i += 1  # skip the old-path field a rename/copy carries alongside the new path
        (untracked if code == '??' else tracked).append(path)
    return tracked, untracked


def normalize_include(entry):
    """Git's own untracked listing is always forward-slash and repo-relative, so an --include
    entry written with backslashes or a leading './' is rewritten to that form before matching."""
    entry = entry.replace('\\', '/')
    while entry.startswith('./'):
        entry = entry[2:]
    return entry


def resolve_untracked(untracked, include, include_all, skip_untracked):
    """Splits `untracked` into (to_stage, unresolved) given this invocation's flags. Nothing here
    guesses - a path only becomes to_stage if it was explicitly named or --include-all/
    --skip-untracked was passed; everything else is unresolved and blocks the run."""
    to_stage, unresolved = [], []
    for path in untracked:
        if include_all or path in include:
            to_stage.append(path)
        elif skip_untracked:
            pass  # explicitly, consciously left alone this round
        else:
            unresolved.append(path)
    return to_stage, unresolved


def entries_left_behind(untracked, to_stage):
    """Untracked shared_resources\\ entry files that this round would leave out while CATALOG.md,
    which names them, goes out: the pushed row would point at a file no other machine has."""
    skipped = set(untracked) - set(to_stage)
    catalog = OUTER_ROOT / 'shared_resources' / 'CATALOG.md'
    if 'shared_resources/CATALOG.md' in skipped or not catalog.exists():
        return []
    rows = parse_catalog(catalog.read_text(encoding='utf-8'))
    return sorted(skipped & {f"shared_resources/{row['file']}" for row in rows})


def run_leak_scan(cfg):
    """Fetches origin, then runs check_file_surface.py against origin/main..worktree (staged +
    unstaged content already in toolkit\\'s index/working tree - the caller must have already
    staged anything untracked it wants covered, since a truly untracked file is invisible to `git
    diff` regardless of options). Returns (passed: bool, output: str)."""
    _git(TOOLKIT_ROOT, ['fetch', 'origin'])
    code, out = _run_child(
        [cfg['python_launcher'], str(TOOLKIT_ROOT / 'scripts' / 'check_file_surface.py'),
         '--base-sha', 'origin/main', '--head-sha', 'worktree'])
    return code == 0, out


def run_standing_constraints_check(cfg):
    """AGENTS.md's Standing Constraints section, HEAD vs the current worktree (uncommitted
    changes included). Returns (changed: bool, output: str)."""
    _code, out = _run_child(
        [cfg['python_launcher'], str(TOOLKIT_ROOT / 'scripts' / 'check_standing_constraints.py'),
         '--base', 'HEAD', '--head', 'worktree'])
    return out.lstrip().startswith('[CHANGED]'), out


def publish_repo(label, root, message, to_stage, gate=None):
    """One repo's whole checkpoint, through git_publish.publish(): stage tracked changes + the
    resolved untracked paths, run the gate, commit, fetch, compare with origin, push, classify.
    A run with nothing new to stage still retries an earlier commit whose push failed. Prints one
    status line; returns (ok, result)."""
    print(f"=== {label} ===")
    if not is_repo(root):
        print(f"[ABORT] {root} has no .git - stop and ask the user whether to set one up "
              "now; never skip this silently.")
        return False, None
    if not has_origin(root):
        print(f"[ABORT] {root} has no 'origin' remote configured - stop and ask the user "
              "whether to set one up now; never skip this silently.")
        return False, None

    result = gp.publish(root, message=message, stage_tracked=True, include=to_stage, gate=gate,
                        log=print)
    status = result.status
    if status == 'noop':
        print(f"[SKIPPED] {label}: nothing to commit and nothing waiting to be pushed.")
    elif status == 'committed-pushed':
        print(f"[COMMITTED] {label}.\n[PUSHED] {label}.")
    elif status == 'pushed':
        print(f"[PUSHED] {label}: earlier unpushed commit(s) went out ({result.message})")
    elif status == 'behind':
        print(f"[BEHIND] {label}: {result.message}")
    elif status == 'blocked':
        print(f"[BLOCKED] {label}: {result.message}")
    elif status == 'commit-failed':
        print(f"[FAIL] {label} commit failed: {result.message}")
    elif status in ('unpushed', 'diverged', 'no-branch'):
        print(f"[BLOCKED] {label} not pushed ({result.kind or status}): {result.message}")
        if result.committed:
            print(f"The commit is kept locally; running checkpoint again retries the push. Until "
                  f"it lands, project_progress.md must say 'committed locally only, blocked on: "
                  f"{result.kind or status}' (with the SHA) rather than claiming this is pushed.")
    else:
        print(f"[{status.upper()}] {label}: {result.message}")

    if status in ('committed-pushed', 'pushed') and root == TOOLKIT_ROOT:
        new_head = _git(TOOLKIT_ROOT, ['rev-parse', 'HEAD']).stdout.strip()
        ut.write_last_reviewed(new_head)
        print(f"[last_reviewed_sha] advanced to {new_head[:8]} (self-authored, trust-on-write - "
              "avoids a false 'N commit(s) available' nag about this same push next `update`).")

    dirty = tracked_dirty(root)
    print(f"[CLEAN] {label} (tracked files)." if not dirty else
          f"[WARNING] {label} still has uncommitted TRACKED changes:\n{dirty}")
    return result.ok and not dirty, result


def toolkit_message_and_gate(cfg, message, tracked_changed, to_stage, standing_constraints_note):
    """(commit message, gate, blocked_text). The gate is the leak scan, run on every publish of
    toolkit\\ (staged content plus anything waiting to be pushed, against origin/main). The
    Standing Constraints disclosure check runs here, before anything is staged, when AGENTS.md is
    among this round's changes; an undisclosed change returns blocked_text and nothing is touched."""
    commit_msg = f'Checkpoint: {message}'
    if 'AGENTS.md' in set(tracked_changed) | set(to_stage):
        sc_changed, sc_output = run_standing_constraints_check(cfg)
        print(sc_output)
        if sc_changed and not standing_constraints_note:
            return commit_msg, None, ("AGENTS.md's Standing Constraints section changed and no "
                "--standing-constraints-note was given - nothing staged or committed. Surface the "
                "before/after text above to the user, then re-run with "
                "--standing-constraints-note \"<one-line reason>\".")
        if sc_changed:
            commit_msg += f'\n\nStanding-Constraints-changed: {standing_constraints_note}'

    def gate(_repo):
        print("Running the leak-scan gate BEFORE any commit, in either repo (locked ordering)...")
        ok, output = run_leak_scan(cfg)
        print(output)
        return ok, ("leak-scan gate FAILED - toolkit\\ unstaged, nothing committed. Fix the "
                    "flagged content, then re-run checkpoint.") if not ok else ''
    return commit_msg, gate, None


def main():
    parser = argparse.ArgumentParser(
        description="checkpoint's git mechanics: both repos, leak-scan-first, untracked-file-safe."
    )
    parser.add_argument('--message', required=True, help="One-line checkpoint summary.")
    parser.add_argument('--include', nargs='*', default=[],
                         help="Untracked paths (exact, as printed in an [UNTRACKED] report) to "
                              "stage and commit this round.")
    parser.add_argument('--include-all', action='store_true',
                         help="Stage every currently-untracked file in both repos.")
    parser.add_argument('--skip-untracked', action='store_true',
                         help="Leave every untracked file not named by --include alone this "
                              "round (commit only tracked changes).")
    parser.add_argument('--standing-constraints-note', default=None,
                         help="Required only if AGENTS.md's Standing Constraints section shows "
                              "[CHANGED] - one-line reason, lands as a commit trailer.")
    args = parser.parse_args()
    args.message = re.sub(r'^\s*(checkpoint:\s*)+', '', args.message, flags=re.I)

    _outer_tracked, outer_untracked = porcelain_status(OUTER_ROOT) if is_repo(OUTER_ROOT) else ([], [])
    _toolkit_tracked, toolkit_untracked = (
        porcelain_status(TOOLKIT_ROOT) if TOOLKIT_ROOT.exists() and is_repo(TOOLKIT_ROOT) else ([], []))

    args.include = [normalize_include(p) for p in args.include]

    outer_stage, outer_unresolved = resolve_untracked(
        outer_untracked, args.include, args.include_all, args.skip_untracked)
    toolkit_stage, toolkit_unresolved = resolve_untracked(
        toolkit_untracked, args.include, args.include_all, args.skip_untracked)

    if outer_unresolved or toolkit_unresolved:
        print("[UNTRACKED] untracked file(s) found - nothing has been touched. Decide, per file, "
              "whether each belongs in this checkpoint (a new design doc / script this session "
              "wrote for real) or should be left alone (a scratch/temp file). Re-run with "
              "--include <path...> to stage specific ones and/or --skip-untracked to leave "
              "everything else untouched, or --include-all to stage everything listed below.")
        if outer_unresolved:
            print(f"  outer repo ({OUTER_ROOT}):")
            for p in outer_unresolved:
                print(f"    {p}")
        if toolkit_unresolved:
            print(f"  toolkit\\ ({TOOLKIT_ROOT}):")
            for p in toolkit_unresolved:
                print(f"    {p}")
        listed = set(outer_untracked) | set(toolkit_untracked)
        for p in args.include:
            if p not in listed:
                print(f"[INCLUDE-NO-MATCH] '{p}' matched no untracked file (paths are compared "
                      f"exactly, forward slashes, relative to the repo root).")
        sys.exit(2)

    left_behind = entries_left_behind(outer_untracked, outer_stage)
    if left_behind:
        print("[CATALOG-ENTRY-SKIPPED] shared_resources\\CATALOG.md names untracked file(s) this "
              "run would leave out - nothing has been touched. Re-run with each one added to "
              "--include:")
        for p in left_behind:
            print(f"    {p}")
        sys.exit(2)

    cfg =get_shared_config(TOOLKIT_ROOT)

    # Leak-scan-first: toolkit\\ goes first, so its leak scan (the gate inside its publish) runs
    # before the outer repo commits anything. A blocked toolkit\\ does not stop the outer repo.
    toolkit_ok = True
    if TOOLKIT_ROOT.exists() and is_repo(TOOLKIT_ROOT):
        tk_tracked, _ = porcelain_status(TOOLKIT_ROOT)
        commit_msg, gate, blocked = toolkit_message_and_gate(
            cfg, args.message, tk_tracked, toolkit_stage, args.standing_constraints_note)
        if blocked:
            print("=== toolkit\\ repo ===")
            print(f"[BLOCKED] {blocked}")
            toolkit_ok = False
        else:
            toolkit_ok, _r = publish_repo('toolkit\\ repo', TOOLKIT_ROOT, commit_msg,
                                           toolkit_stage, gate=gate)
    else:
        print("[N/A] toolkit\\ doesn't exist here - nothing to do.")
    print()

    outer_ok, _r = publish_repo('outer repo', OUTER_ROOT, f'Checkpoint: {args.message}',
                                 outer_stage)

    sys.exit(0 if (outer_ok and toolkit_ok) else 1)


if __name__ == '__main__':
    main()
