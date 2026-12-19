#!/usr/bin/env python3
"""
check_unpushed.py - read-only report of commits that were made but never reached their remote
(a push that failed once and was never retried). Stages, commits and pushes nothing.

Two modes, matching who is asking:

  --hub                 Hub `resume`: the hub's outer repo, toolkit\\, and the repo of every
                        consumer registered on this host.
  --project-root PATH   A consumer's own `resume`: that project's own repo, plus the hub's outer
                        repo but ONLY for commits that touch change_requests\\ or shared_resources\\
                        (what a consumer session sends to the hub: tickets, shared-resource saves).
                        Nothing else about the hub is reported here.

How it decides: a failed push never updates git's record of the remote, so a stranded commit always
shows as ahead of the last-known remote state. That count is a local read - no network. Only when
something is ahead does it ask the remote (`git push --dry-run`, which sends nothing) why the push
would not go, so the message can name the real cause.

Quiet by design: nothing printed for a repo that is in sync, behind, has no remote, or cannot be
reached. toolkit\\ speaks only when a push would be accepted (that is the operator's own clone with
a stranded commit); a clone without write access being ahead is its normal state and stays silent.

Usage:
  <python_launcher> scripts\\check_unpushed.py --hub
  <python_launcher> scripts\\check_unpushed.py --project-root <path>
Always exits 0. Prints `[UNPUSHED]` lines, or "no unpushed commits found".
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_lib import get_shared_config
from registry_lib import parse_registry
import git_publish as gp

SHARED_ROOT = Path(__file__).resolve().parent.parent
HUB_ROOT = SHARED_ROOT.parent
PUBLISH = SHARED_ROOT / 'scripts' / 'git_publish.py'
HUB_BOUND_PATHS = ['change_requests', 'shared_resources']


def _retry_command(launcher, repo):
    return f'{launcher} "{PUBLISH.as_posix()}" --repo "{Path(repo).as_posix()}"'


def report_repo(label, repo, launcher, paths=None, speak_only_if_accepted=False, fix=None):
    """One [UNPUSHED] line for `repo`, or None when there is nothing to say.

    With `paths`, only commits touching those paths are the asker's own. Git cannot push one commit
    out of the middle of a branch: a push sends every commit that is ahead. So detection and fix
    match 1-to-1 only when ALL the commits ahead are the asker's own. When other commits are ahead
    too, the line says so and prints no fix command - running one would publish work the asker
    never made."""
    if paths:
        branch = gp.current_branch(repo)
        if not branch or not gp.has_origin(repo):
            return None
        own = gp.ahead_for_paths(repo, branch, paths)
        if own == 0:
            return None
        total = gp.ahead_behind(repo, branch)[0]
        if total > own:
            return (f"[UNPUSHED] {label}: {own} of your commit(s) have not reached the hub, "
                    f"stuck behind {total - own} other unsent commit(s) there that are not yours. "
                    "Nothing is lost and nothing is needed from you right now: the next time the "
                    "hub is opened and `checkpoint` is run there, everything goes out together. "
                    "Until then the hub cannot see what you sent. No fix command is printed "
                    "because pushing from here would also send commits you did not make.")
    result = gp.check(repo, fetch=False, paths=paths)
    if result.status != 'unpushed':
        return None
    if speak_only_if_accepted and result.kind is not None:
        return None
    n = result.ahead
    what = f"{n} commit(s) not yet pushed"
    if result.kind == 'no-write-access':
        how = "no write access to its remote (HTTP 403)"
    elif result.kind in ('credentials', 'sign-in'):
        how = "git has no usable login for its remote - sign in, then retry"
    elif result.kind == 'rejected':
        how = "its remote has newer commits - pull, then retry"
    elif result.kind in ('network', 'server', 'client-error'):
        how = "the remote could not be reached just now (possibly offline) - retry later"
    else:
        how = "a push would be accepted"
    return f"[UNPUSHED] {label}: {what}; {how}. Fix: {fix or _retry_command(launcher, repo)}"


def hub_mode(launcher):
    lines = []
    for label, repo, only_accepted in (('hub outer repo', HUB_ROOT, False),
                                       ('toolkit\\', SHARED_ROOT, True)):
        if gp.is_repo(repo):
            line = report_repo(label, repo, launcher, speak_only_if_accepted=only_accepted)
            if line:
                lines.append(line)
    cfg = get_shared_config(SHARED_ROOT)
    host_id = cfg.get('host_id')
    consumers_dir = HUB_ROOT / 'consumers'
    if consumers_dir.is_dir():
        for f in sorted(consumers_dir.glob('*.md')):
            c = parse_registry(f)
            if not c or host_id not in c['hosts']:
                continue
            path = c['hosts'][host_id].get('path')
            if path and gp.is_repo(path):
                line = report_repo(f"consumer {c['name']}", path, launcher)
                if line:
                    lines.append(line)
    return lines


def consumer_mode(project_root, launcher):
    lines = []
    if gp.is_repo(project_root):
        line = report_repo('this project', project_root, launcher,
                           fix=f'run `checkpoint` (retries the push)')
        if line:
            lines.append(line)
    if gp.is_repo(HUB_ROOT):
        line = report_repo('hub (tickets / shared resources you sent)', HUB_ROOT, launcher,
                           paths=HUB_BOUND_PATHS)
        if line:
            lines.append(line)
    return lines


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--hub', action='store_true')
    mode.add_argument('--project-root')
    args = ap.parse_args()
    launcher = get_shared_config(SHARED_ROOT)['python_launcher']
    lines = hub_mode(launcher) if args.hub else consumer_mode(
        Path(args.project_root).expanduser().resolve(), launcher)
    print('\n'.join(lines) if lines else "no unpushed commits found")
    return 0


if __name__ == '__main__':
    sys.exit(main())
