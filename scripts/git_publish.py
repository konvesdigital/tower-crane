#!/usr/bin/env python3
"""
git_publish.py - the one place that commits and pushes. Every function that used to carry its own
git add / commit / push code calls this instead, so they all share one set of steps and one result
vocabulary.

Every run does the same steps, in order:
  1. Stage what the caller scopes (`paths`, `stage_tracked`, `include`) - nothing else is ever added.
  2. Run the caller's `gate` (leak scan, Standing Constraints check, ...) whenever there is
     something to publish. A failed gate unstages what this run staged and stops: status 'blocked'.
  3. Commit if something is staged.
  4. Fetch `origin`, then compare HEAD with `origin/<branch>`: ahead / behind counts.
  5. Ahead only: push. Behind only: nothing to push, say so. Both: diverged - the caller's
     `reconcile` hook may repair it; otherwise report it and push nothing.
  6. Classify a failed push (see classify_push) and keep the commit local.

There is deliberately no "push only" shortcut that skips steps 1-2, and no "nothing staged, so
nothing to do" exit before step 4: a commit whose push failed earlier is found and retried by the
next run, whether or not that run staged anything.

Result statuses (Result.status):
  not-a-repo, noop (nothing staged, nothing ahead), committed-pushed, pushed (nothing new staged;
  earlier unpushed commit(s) went out), reconciled-pushed, committed-no-remote, no-remote (nothing
  staged; no origin), commit-failed, blocked (gate refused), behind (remote has commits we do not;
  nothing of ours to push), diverged, unpushed (a push was tried and failed; the commit is kept
  local and the next run retries - Result.kind says why), no-branch (detached HEAD).
Result.kind, only for 'unpushed': no-write-access, credentials, sign-in, server, client-error,
rejected, network.

Usage:
  <python_launcher> scripts\\git_publish.py --repo PATH [--message "<text>"] [--path P ...]
      [--tracked] [--check] [--remote NAME] [--new-branch NAME]
  --check is read-only: fetches, reports ahead/behind, and asks git for a dry-run push to learn
  whether it would be refused. Nothing is staged, committed or pushed.

Exit codes: 0 = succeeded, or nothing to do, or nothing this repo can push (no remote / behind);
1 = a failure the printed line explains (commit-failed, blocked, diverged, unpushed, no-branch).
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

OK_STATUSES = {'not-a-repo', 'noop', 'committed-pushed', 'pushed', 'reconciled-pushed',
               'committed-no-remote', 'no-remote', 'behind'}

_STATUS_LINE = re.compile(r'Recv header: HTTP/[\d.]+ (\d{3})')
_TRACE_LINE = re.compile(r'^\d\d:\d\d:\d\d\.\d+ ')


class Result:
    def __init__(self, status, message='', kind=None, ahead=0, behind=0, committed=False):
        self.status = status
        self.message = message
        self.kind = kind
        self.ahead = ahead
        self.behind = behind
        self.committed = committed

    @property
    def ok(self):
        return self.status in OK_STATUSES

    def __str__(self):
        text = self.status if not self.kind else f'{self.status} ({self.kind})'
        return f'{text}: {self.message}' if self.message else text

    def __repr__(self):
        return f'Result({self})'


def _git(repo, args, extra_env=None, input=None):
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0'}
    if extra_env:
        env.update(extra_env)
    return subprocess.run(['git', '-C', str(repo)] + args, capture_output=True,
                          encoding='utf-8', errors='replace', env=env, input=input)


def _git_on(repo, args, paths):
    """_git for `add` / `commit` / `reset` on a list of paths, handed over on stdin: a long list on
    the command line overruns the Windows length limit and the process never starts."""
    return _git(repo, args + ['--pathspec-from-file=-', '--pathspec-file-nul'],
                input='\0'.join(paths))


# ---------------------------------------------------------------------------------------------
# Classifying a failed push
# ---------------------------------------------------------------------------------------------

def final_http_status(trace_text):
    """The last HTTP status line in a GIT_TRACE_CURL capture, or None. The first 401 of a trace is
    git's normal anonymous first request, so only the LAST status counts."""
    found = _STATUS_LINE.findall(trace_text or '')
    return int(found[-1]) if found else None


def strip_trace(stderr_text):
    """stderr with git's curl trace lines removed - what is safe and useful to show."""
    return '\n'.join(l for l in (stderr_text or '').splitlines() if not _TRACE_LINE.match(l)).strip()


def _rejection_reason(text):
    for line in text.splitlines():
        if '[rejected]' in line or '[remote rejected]' in line:
            m = re.search(r'\(([^)]*)\)\s*$', line.strip())
            return m.group(1) if m else line.strip()
    remote = [l[len('remote:'):].strip() for l in text.splitlines() if l.startswith('remote:')]
    return ' '.join(remote[:2])


def _headline(text):
    """The most informative single line of git's output: the first fatal:/error: line, else the last."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for l in lines:
        if l.startswith(('fatal:', 'error:')):
            return l
    return lines[-1]


def classify_push(returncode, stderr_text):
    """(kind, advice) for a push. kind is None on success. Order (design: response code first):
      exit 0 -> success; final HTTP status when one exists (403 / 401 / 5xx / other 4xx, prose is
      not read); final 200 with a nonzero exit -> a git-level rejection, reason read from git's
      own short line; no status at all -> possibly transient, retry. A message that matches
      nothing lands in the last case, so a wording change upstream cannot stop retries."""
    if returncode == 0:
        return None, ''
    status = final_http_status(stderr_text)
    text = strip_trace(stderr_text)
    if status == 403:
        return ('no-write-access',
                'no write access to the remote (HTTP 403; could also be a rate limit). The commit is '
                'kept local - use `propose upstream` if you are not the repo owner.')
    if status == 401:
        return ('credentials',
                'credentials missing or rejected, or the repo was not found (HTTP 401). Sign in '
                'to git, then re-run.')
    if status is not None and 500 <= status < 600:
        return ('server', f'the remote returned a server error (HTTP {status}). The commit is kept '
                          'local; the next run retries.')
    if status is not None and status != 200:
        return ('client-error', f'the remote refused the push (HTTP {status}). Commit kept local. '
                                f'{text}'.strip())
    if status == 200:
        reason = _rejection_reason(text) or text or 'no reason printed'
        return ('rejected', f'the remote rejected the push: {reason}. Commit kept local.')
    low = text.lower()
    if 'could not read username' in low or 'permission denied (publickey)' in low:
        return ('sign-in', 'git has no usable login for the remote - sign in or fix the key, then '
                           're-run. The commit is kept local.')
    return ('network', 'push did not complete (network, DNS, SSL, or an unrecognized error) - '
                       'possibly transient. The commit is kept local; the next run retries.'
                       + (f' Git said: {_headline(text)}' if text else ''))


# ---------------------------------------------------------------------------------------------
# Repo state helpers
# ---------------------------------------------------------------------------------------------

def is_repo(repo):
    return (Path(repo) / '.git').exists()


def has_origin(repo, remote='origin'):
    return remote in _git(repo, ['remote']).stdout.split()


def current_branch(repo):
    b = _git(repo, ['rev-parse', '--abbrev-ref', 'HEAD']).stdout.strip()
    return None if (not b or b == 'HEAD') else b


def has_staged(repo, scope=None):
    """True if the index holds anything (restricted to `scope` paths when given)."""
    cmd = ['diff', '--cached', '--quiet']
    if scope is not None:
        if not scope:
            return False
        cmd += ['--'] + list(scope)
    return _git(repo, cmd).returncode != 0


def ahead_behind(repo, branch, remote='origin'):
    """(ahead, behind) of HEAD against origin/<branch> as of the last fetch. A remote branch that
    does not exist yet counts every local commit as ahead."""
    out = _git(repo, ['rev-list', '--left-right', '--count', f'HEAD...{remote}/{branch}'])
    parts = out.stdout.split()
    if out.returncode == 0 and len(parts) == 2:
        return int(parts[0]), int(parts[1])
    total = _git(repo, ['rev-list', '--count', 'HEAD']).stdout.strip()
    return (int(total) if total.isdigit() else 0), 0


def _listed(repo, which, path):
    """Files git lists under `path`, unquoted: `--cached` (tracked) or `--others` (new, not ignored)."""
    flags = ['--others', '--exclude-standard'] if which == '--others' else [which]
    return [f for f in _git(repo, ['ls-files', '-z'] + flags + ['--', path]).stdout.split('\0') if f]


def _addable(repo, paths):
    """(scope, tracked, new) for the caller's `paths`. git stops on a pathspec that matches no file,
    a folder left empty included, so `scope` keeps an entry only if git tracks something there or
    would add something there. `tracked` entries are staged with `add -u` and `new` files by name:
    a plain `add` of a tracked file inside an ignored folder stages it but exits non-zero. No paths
    means nothing: `ls-files` with no pathspec would list the whole repo."""
    scope, tracked, new = [], [], []
    for p in paths:
        has_tracked = bool(_listed(repo, '--cached', p))
        found = _listed(repo, '--others', p)
        if has_tracked:
            tracked.append(p)
        if has_tracked or found:
            scope.append(p)
        new += found
    return scope, tracked, new


def _push(repo, branch, remote='origin'):
    return _git(repo, ['push', remote, branch],
                {'GIT_TRACE_CURL': '1', 'GIT_TRACE_CURL_NO_DATA': '1'})


def normalize_include(entry):
    """Git's own untracked listing is always forward-slash and repo-relative, so an --include
    entry written with backslashes or a leading './' is rewritten to that form before matching."""
    entry = entry.replace('\\', '/')
    while entry.startswith('./'):
        entry = entry[2:]
    return entry


def include_matches(path, entry):
    """True if `entry` names this untracked file itself or a folder that holds it."""
    return path == entry or (bool(entry) and path.startswith(entry.rstrip('/') + '/'))


def resolve_untracked(untracked, include, include_all, skip_untracked):
    """Splits `untracked` into (to_stage, unresolved) given a checkpoint's flags. Nothing here
    guesses - a path only becomes to_stage if it, or a folder holding it, was explicitly named or
    --include-all was passed; with --skip-untracked the rest are left alone, and otherwise they are
    unresolved and block the run."""
    include = [normalize_include(e) for e in include]
    to_stage, unresolved = [], []
    for path in untracked:
        if include_all or any(include_matches(path, e) for e in include):
            to_stage.append(path)
        elif not skip_untracked:
            unresolved.append(path)
    return to_stage, unresolved


# ---------------------------------------------------------------------------------------------
# The one function
# ---------------------------------------------------------------------------------------------

def publish(repo, message=None, paths=None, stage_tracked=False, include=None, gate=None,
            reconcile=None, log=None, remote='origin', new_branch=None):
    """Stage (scoped), gate, commit, fetch, compare, push, classify. Never raises on a git
    failure; one repo's trouble must not abort a batch touching several.

    paths: repo-relative paths to add (scoped; never `-A`). stage_tracked: also `git add -u`.
    include: extra untracked paths to add. message: commit message (required if anything is staged
    by this run). gate(repo) -> (ok, text): run whenever there is something to publish.
    reconcile(repo) -> bool: called on a diverged branch; True means it repaired and pushed.
    log(text): optional one-line progress sink. remote: the remote to push to (default origin; the
    `propose upstream` flow uses its fork). new_branch: create and switch to this branch first
    (status 'commit-failed' if it cannot)."""
    repo = Path(repo)
    say = log or (lambda _t: None)
    if not is_repo(repo):
        return Result('not-a-repo')

    if new_branch:
        made = _git(repo, ['checkout', '-b', new_branch])
        if made.returncode != 0:
            return Result('commit-failed', f'could not create branch {new_branch}: '
                          + (made.stderr.strip() or made.stdout.strip()))

    staged_here = []
    addable, tracked, new = _addable(repo, list(paths or []))
    for args, group in ((['add', '-u'], tracked), (['add'], new + list(include or []))):
        if not group:
            continue
        added = _git_on(repo, args, group)
        if added.returncode != 0:
            return Result('commit-failed', 'git add failed: '
                          + (added.stderr.strip() or added.stdout.strip()))
        staged_here += group
    if stage_tracked:
        added = _git(repo, ['add', '-u'])
        if added.returncode != 0:
            return Result('commit-failed', 'git add -u failed: '
                          + (added.stderr.strip() or added.stdout.strip()))

    # A purely scoped call (paths only) looks at and commits ONLY those paths, so something the
    # user pre-staged elsewhere in the repo is never swept into a tool-authored commit.
    # A deletion already staged (`git rm`) is in neither listing above: nothing to add, but it
    # is part of what these paths commit.
    gone = (_git(repo, ['diff', '--cached', '--name-only', '-z', '--diff-filter=D', '--']
                 + list(paths)).stdout.split('\0') if paths else [])
    scope = (sorted(set(addable) | set(filter(None, gone)))
             if (paths is not None and not stage_tracked and not include) else None)
    # Asked about the caller's own `paths`, not `scope`: `diff` takes no pathspec file.
    staged = has_staged(repo, None if scope is None else list(paths))
    origin = has_origin(repo, remote)
    branch = current_branch(repo)

    ahead = behind = 0
    if origin and branch:
        if _git(repo, ['fetch', remote]).returncode != 0:
            say(f'  [git] {repo}: fetch failed; comparing with the last known origin state.')
        ahead, behind = ahead_behind(repo, branch, remote)

    if not staged and not (origin and ahead):
        if origin and behind:
            return Result('behind', f'{remote} has {behind} commit(s) this clone does not; nothing '
                                    'to push. Run `update` or pull.', ahead=0, behind=behind)
        return Result('noop' if origin else 'no-remote', ahead=ahead, behind=behind)

    if gate is not None:
        ok, text = gate(repo)
        if not ok:
            if staged_here:
                _git_on(repo, ['reset', '-q'], staged_here)
            return Result('blocked', text, ahead=ahead, behind=behind)

    committed = False
    if staged:
        if not message:
            return Result('commit-failed', 'no commit message given')
        commit = (_git_on(repo, ['commit', '-m', message, '--only'], scope) if scope
                  else _git(repo, ['commit', '-m', message]))
        if commit.returncode != 0:
            return Result('commit-failed', (commit.stderr.strip() or commit.stdout.strip()))
        committed = True
        ahead += 1

    if not origin:
        return Result('committed-no-remote' if committed else 'no-remote',
                      f'no {remote} remote configured; committed locally.' if committed else '',
                      committed=committed)
    if not branch:
        return Result('no-branch', 'HEAD is detached; nothing pushed.', committed=committed)

    if behind:
        if reconcile is not None and reconcile(repo):
            return Result('reconciled-pushed', committed=committed)
        return Result('diverged',
                      f'local is {ahead} ahead and {behind} behind {remote}/{branch}; nothing was '
                      'pushed. Bring in the remote\'s commits (`update` or pull), then re-run.',
                      ahead=ahead, behind=behind, committed=committed)

    push = _push(repo, branch, remote)
    if push.returncode == 0:
        return Result('committed-pushed' if committed else 'pushed',
                      f'{ahead} commit(s) pushed.' if not committed else '',
                      ahead=0, committed=committed)
    kind, advice = classify_push(push.returncode, push.stderr)
    return Result('unpushed', advice, kind=kind, ahead=ahead, behind=behind, committed=committed)


def ahead_for_paths(repo, branch, paths, remote='origin'):
    """Number of commits ahead of <remote>/<branch> (as last fetched) that touch `paths`."""
    rng = f'{remote}/{branch}..HEAD'
    out = _git(repo, ['rev-list', '--count', rng, '--'] + list(paths))
    if out.returncode != 0:  # remote branch unknown: every commit touching the paths counts
        out = _git(repo, ['rev-list', '--count', 'HEAD', '--'] + list(paths))
    return int(out.stdout.strip() or 0)


def check(repo, fetch=True, paths=None):
    """Read-only: Result describing whether `repo` holds commits origin does not. 'unpushed' means
    ahead (kind says whether a push would be refused, via `git push --dry-run`); 'behind',
    'diverged', 'noop' (in sync), 'no-remote', 'not-a-repo', 'no-branch'. Stages and commits
    nothing."""
    repo = Path(repo)
    if not is_repo(repo):
        return Result('not-a-repo')
    if not has_origin(repo):
        return Result('no-remote')
    branch = current_branch(repo)
    if not branch:
        return Result('no-branch', 'HEAD is detached.')
    if fetch:
        _git(repo, ['fetch', 'origin'])
    ahead, behind = ahead_behind(repo, branch)
    if paths:
        # Only commits that touch these paths count; the dry-run below still asks about the whole
        # branch, because a push sends every commit on it.
        ahead = ahead_for_paths(repo, branch, paths) if ahead else 0
        behind = 0
    if ahead and behind:
        return Result('diverged', f'{ahead} ahead, {behind} behind origin/{branch}.',
                      ahead=ahead, behind=behind)
    if behind:
        return Result('behind', f'{behind} commit(s) on origin not in this clone.', behind=behind)
    if not ahead:
        return Result('noop')
    dry = _git(repo, ['push', '--dry-run', 'origin', branch],
               {'GIT_TRACE_CURL': '1', 'GIT_TRACE_CURL_NO_DATA': '1'})
    kind, advice = classify_push(dry.returncode, dry.stderr)
    if kind is None:
        return Result('unpushed', f'{ahead} commit(s) not yet pushed; a push would be accepted.',
                      ahead=ahead)
    return Result('unpushed', f'{ahead} commit(s) not yet pushed. {advice}', kind=kind, ahead=ahead)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--repo', required=True)
    ap.add_argument('--message')
    ap.add_argument('--path', action='append', default=[])
    ap.add_argument('--tracked', action='store_true', help='also stage tracked changes (git add -u)')
    ap.add_argument('--check', action='store_true', help='read-only ahead/behind report')
    ap.add_argument('--remote', default='origin', help='remote to push to (default origin)')
    ap.add_argument('--new-branch', help='create and switch to this branch before committing')
    args = ap.parse_args()
    if args.check:
        result = check(args.repo)
    else:
        result = publish(args.repo, message=args.message, paths=args.path,
                         stage_tracked=args.tracked, log=print, remote=args.remote,
                         new_branch=args.new_branch)
    print(f'[{result.status.upper()}] {args.repo}' + (f' - {result}' if result.message else ''))
    return 0 if result.ok or (args.check and result.status in ('unpushed', 'noop')) else 1


if __name__ == '__main__':
    sys.exit(main())
