#!/usr/bin/env python3
"""
checkpoint_consumer.py - consumer-side "checkpoint" git mechanics for a single connected
project's own repo.

Untracked-file safety: `git add -u` stages tracked modifications automatically (no prompt); a
genuinely untracked file blocks with an `[UNTRACKED]` report until resolved via
--include/--include-all/--skip-untracked.

No 'origin' remote is a soft, normal outcome here: commits locally and skips the push, no error.

Usage:
  <python_launcher> checkpoint_consumer.py --project-root "<this project's absolute root>"
      --message "<summary>" [--include PATH [PATH ...]] [--include-all] [--skip-untracked]

Exit codes: 0 = committed+pushed, committed-with-no-remote-configured, or nothing to do;
1 = a commit/push failure occurred, or the project root has no `.git\\` at all; 2 = untracked
files need resolving first - nothing was touched, safe to just re-run with the right flag once
decided.

Run from anywhere; operates on --project-root, not this script's own location.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config_lib
import git_publish as gp
import memory_sync
from git_publish import resolve_untracked


def _git(root, args):
    return subprocess.run(['git', '-C', str(root)] + args, capture_output=True, encoding='utf-8')


def is_repo(root):
    return (Path(root) / '.git').exists()



def tracked_dirty(root):
    """`git status --porcelain`, TRACKED changes only - a leftover untracked file is often the
    deliberate, correct outcome of --skip-untracked/a partial --include, not a problem to warn
    about; only a lingering tracked-file change is."""
    return _git(root, ['status', '--porcelain', '--untracked-files=no']).stdout.strip()


def porcelain_status(root):
    """(tracked, untracked): both lists of repo-relative paths from `git status --porcelain -z`.
    -z gives NUL-delimited, unquoted paths - the plain LF form wraps a path in literal "..."
    (with backslash-escapes) whenever it contains characters like a space+parens combo, a quote, a
    backslash, or non-ASCII bytes, and a naive line[3:] slice then captures those quote characters
    as part of the path, breaking any later `git add --` on it. A rename emits two consecutive
    NUL-terminated fields (new path, then old path); only the new path is kept, matching the LF
    form's old ' -> '-split behavior."""
    proc = _git(root, ['status', '--porcelain', '-z', '--untracked-files=all'])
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


def save_to_hub(root):
    """Send this project's memory and shared resources waiting in the hub, so saving them never
    needs a hub session. False when something was left unsent."""
    toolkit = Path(__file__).resolve().parent.parent
    try:
        config = config_lib.get_shared_config(toolkit)
        if not memory_sync.switched_on(config):
            return True
        sent, messages = memory_sync.save_from_project(toolkit.parent, config['host_id'],
                                                       memory_sync.claude_dir(), root)
    except Exception as e:  # noqa: BLE001 - the project's own checkpoint has already happened
        print(f'[HUB-BLOCKED] memory and shared resources not sent: {type(e).__name__}: {e}')
        return False
    for line in messages:
        print(line)
    failed = any(m.startswith(('[NOT-PUSHED]', '[PULL-BLOCKED]', '[FAILED]')) for m in messages)
    if failed:
        print('[HUB-BLOCKED] memory or shared resources are still only on this machine; running '
              'checkpoint again retries.')
    elif sent:
        print('[HUB-PUSHED] memory and shared resources sent.')
    return not failed


def main():
    parser = argparse.ArgumentParser(
        description="checkpoint's git mechanics for a connected project's own repo: "
                     "untracked-file-safe, soft no-remote handling."
    )
    parser.add_argument('--project-root', required=True, help="This project's absolute root.")
    parser.add_argument('--message', required=True, help="One-line checkpoint summary.")
    parser.add_argument('--include', nargs='*', default=[],
                         help="Untracked files (as printed in an [UNTRACKED] report) or folders to "
                              "stage and commit this round.")
    parser.add_argument('--include-all', action='store_true',
                         help="Stage every currently-untracked file.")
    parser.add_argument('--skip-untracked', action='store_true',
                         help="Leave every untracked file not named by --include alone this "
                              "round (commit only tracked changes).")
    args = parser.parse_args()
    args.message = re.sub(r'^\s*(checkpoint:\s*)+', '', args.message, flags=re.I)

    root = Path(args.project_root).resolve()

    if not is_repo(root):
        print(f"[ABORT] {root} has no .git - stop and ask the user whether to set one up now; "
              "never skip this silently.")
        sys.exit(1)

    tracked, untracked = porcelain_status(root)
    to_stage, unresolved = resolve_untracked(
        untracked, args.include, args.include_all, args.skip_untracked)

    if unresolved:
        print("[UNTRACKED] untracked file(s) found - nothing has been touched. Decide, per file, "
              "whether each belongs in this checkpoint (a real new file this session wrote) or "
              "should be left alone (a scratch/temp file). Re-run with --include <path...> to "
              "stage specific ones and/or --skip-untracked to leave everything else untouched, or "
              "--include-all to stage everything listed below.")
        for p in unresolved:
            print(f"    {p}")
        sys.exit(2)

    result = gp.publish(root, message=f'Checkpoint: {args.message}', stage_tracked=True,
                        include=to_stage, log=print)
    status = result.status
    if status == 'noop':
        print("[CLEAN] nothing to commit and nothing waiting to be pushed.")
    elif status == 'committed-pushed':
        print("[COMMITTED]\n[PUSHED].")
    elif status == 'pushed':
        print(f"[PUSHED] earlier unpushed commit(s) went out ({result.message})")
    elif status == 'committed-no-remote':
        print("[COMMITTED-NO-REMOTE] no 'origin' remote configured - committed locally, push "
              "skipped. A local-only project is a normal, everyday state, not an error.")
    elif status == 'no-remote':
        print("[CLEAN] nothing to commit; no 'origin' remote configured (a normal state).")
    elif status == 'behind':
        print(f"[BEHIND] {result.message}")
    elif status == 'commit-failed':
        print(f"[FAIL] commit failed: {result.message}")
    else:
        print(f"[BLOCKED] not pushed ({result.kind or status}): {result.message}")
        if result.committed:
            print("The commit is kept locally; running checkpoint again retries the push.")

    hub_ok = save_to_hub(root)

    dirty = tracked_dirty(root)
    print("[CLEAN] working tree (tracked files)." if not dirty else
          f"[WARNING] still uncommitted TRACKED changes:\n{dirty}")
    sys.exit(0 if (result.ok and hub_ok and not dirty) else 1)


if __name__ == '__main__':
    main()
