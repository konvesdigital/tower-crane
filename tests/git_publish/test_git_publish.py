#!/usr/bin/env python3
"""Tests for scripts/git_publish.py. Temporary repos with a local bare remote; nothing touches a
real remote. Run: <python_launcher> tests/git_publish/test_git_publish.py  (exit 0 = all pass)."""

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import git_publish as gp
import config_lib  # noqa: F401 (imported by the wrapper test)

FAILS = []


def check(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  {detail}'))
    if not cond:
        FAILS.append(name)


def git(repo, *args):
    r = subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t'] +
                       list(args), capture_output=True, text=True)
    return r


def commit_file(repo, name, text='x'):
    (Path(repo) / name).write_text(text)
    git(repo, 'add', name)
    git(repo, 'commit', '-m', f'add {name}')


def make_pair(tmp):
    bare = Path(tmp) / 'remote.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(bare)], check=True)
    work = Path(tmp) / 'work'
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(work)], check=True)
    git(work, 'remote', 'add', 'origin', str(bare))
    commit_file(work, 'a.txt')
    git(work, 'push', 'origin', 'main')
    return bare, work


def msgs(code, status_lines=(), text=''):
    trace = ''.join(f'10:00:00.000000 http.c:1 => Recv header: HTTP/1.1 {s}\n' for s in status_lines)
    return gp.classify_push(code, trace + text)


def test_classifier():
    check('classify success', msgs(0)[0] is None)
    check('classify 403 after 401', msgs(128, ['401 Unauthorized', '403 Forbidden'],
          'remote: Permission to x denied to y\n')[0] == 'no-write-access')
    check('classify 401 final', msgs(128, ['401 Unauthorized', '401 Unauthorized'],
          'fatal: Authentication failed for x')[0] == 'credentials')
    check('classify 200 non-ff', msgs(1, ['401 Unauthorized', '200 OK'],
          ' ! [rejected]        main -> main (non-fast-forward)\n')[0] == 'rejected')
    check('classify 200 reason text', 'non-fast-forward' in msgs(1, ['200 OK'],
          ' ! [rejected]        main -> main (non-fast-forward)\n')[1])
    check('classify 503', msgs(128, ['503 Service Unavailable'])[0] == 'server')
    check('classify 422', msgs(128, ['422 Unprocessable'])[0] == 'client-error')
    check('classify no status: ssl', msgs(128, [], 'schannel: failed to receive handshake')[0] == 'network')
    check('classify no credentials', msgs(128, [], 'fatal: could not read Username for '
          "'https://github.com': terminal prompts disabled")[0] == 'sign-in')
    check('classify publickey', msgs(255, [], 'Permission denied (publickey).')[0] == 'sign-in')
    check('classify unknown retries', msgs(7, [], 'something new git invented')[0] == 'network')
    check('trace never in advice', 'Recv header' not in msgs(128, ['403 Forbidden'])[1])


def test_basic(tmp):
    bare, work = make_pair(tmp)
    r = gp.publish(work)
    check('in sync is noop', r.status == 'noop', r)
    (work / 'b.txt').write_text('b')
    r = gp.publish(work, message='add b', paths=['b.txt'])
    check('commit + push', r.status == 'committed-pushed', r)
    check('remote has it', git(bare, 'log', '--oneline').stdout.count('add') == 2)
    check('not a repo', gp.publish(Path(tmp) / 'nope').status == 'not-a-repo')


def test_stranded_retry(tmp):
    bare, work = make_pair(tmp)
    good = str(bare)
    git(work, 'remote', 'set-url', 'origin', str(Path(tmp) / 'missing.git'))
    (work / 'c.txt').write_text('c')
    r = gp.publish(work, message='add c', paths=['c.txt'])
    check('failed push -> unpushed', r.status == 'unpushed' and r.committed, r)
    check('unpushed not ok', not r.ok)
    # the bug that started this: a later run with nothing new to stage must retry
    r = gp.publish(work)
    check('retry still unpushed while remote down', r.status == 'unpushed', r)
    git(work, 'remote', 'set-url', 'origin', good)
    r = gp.publish(work)
    check('retry with nothing staged pushes', r.status == 'pushed', r)
    check('check() now in sync', gp.check(work).status == 'noop')
    check('remote has c', 'add c' in git(bare, 'log', '--oneline').stdout)


def test_check_readonly(tmp):
    bare, work = make_pair(tmp)
    commit_file(work, 'd.txt')
    r = gp.check(work)
    check('check reports ahead', r.status == 'unpushed' and r.ahead == 1, r)
    check('check did not push', 'add d' not in git(bare, 'log', '--oneline').stdout)


def test_behind_and_diverged(tmp):
    bare, work = make_pair(tmp)
    other = Path(tmp) / 'other'
    subprocess.run(['git', 'clone', '-q', str(bare), str(other)], check=True)
    commit_file(other, 'o.txt')
    git(other, 'push', 'origin', 'main')
    r = gp.publish(work)
    check('behind only', r.status == 'behind' and r.ok, r)
    commit_file(work, 'w.txt')
    r = gp.publish(work)
    check('diverged not pushed', r.status == 'diverged' and not r.ok, r)
    check('diverged left remote alone', 'add w' not in git(bare, 'log', '--oneline').stdout)
    r = gp.publish(work, reconcile=lambda repo: True)
    check('reconcile hook', r.status == 'reconciled-pushed', r)


def test_gate(tmp):
    bare, work = make_pair(tmp)
    (work / 'g.txt').write_text('g')
    r = gp.publish(work, message='g', paths=['g.txt'], gate=lambda repo: (False, 'leak'))
    check('gate blocks', r.status == 'blocked', r)
    check('gate unstages', not gp.has_staged(work))
    check('nothing committed', 'add g' not in git(work, 'log', '--oneline').stdout)
    # gate also runs with nothing staged but a stranded commit
    commit_file(work, 'h.txt')
    r = gp.publish(work, gate=lambda repo: (False, 'leak'))
    check('gate blocks stranded push too', r.status == 'blocked', r)
    check('stranded still unpushed', gp.check(work).ahead == 1)


def test_no_remote(tmp):
    work = Path(tmp) / 'solo'
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(work)], check=True)
    (work / 'a.txt').write_text('a')
    r = gp.publish(work, message='a', paths=['a.txt'])
    check('committed-no-remote', r.status == 'committed-no-remote' and r.ok, r)
    check('no-remote when nothing staged', gp.publish(work).status == 'no-remote')


def test_scope_and_deleted(tmp):
    bare, work = make_pair(tmp)
    (work / 'mine.txt').write_text('m')
    (work / 'other.txt').write_text('o')
    r = gp.publish(work, message='mine', paths=['mine.txt', 'does_not_exist.txt'])
    check('scoped commit with a missing path', r.status == 'committed-pushed', r)
    check('unrelated file not swept in', 'other.txt' not in git(work, 'ls-files').stdout)
    (work / 'mine.txt').unlink()
    r = gp.publish(work, message='del', paths=['mine.txt'])
    check('deletion committed', r.status == 'committed-pushed', r)


def test_empty_folder(tmp):
    bare, work = make_pair(tmp)
    (work / 'kept').mkdir()
    (work / 'kept' / 'new.txt').write_text('n')
    (work / 'emptied' / 'sub').mkdir(parents=True)
    (work / 'b.txt').write_text('b')
    r = gp.publish(work, message='add b', paths=['b.txt', 'emptied', 'kept'])
    check('a folder with no files does not fail the commit', r.status == 'committed-pushed', r)
    check('the rest is committed', git(work, 'status', '--porcelain').stdout == '',
          git(work, 'status', '--porcelain').stdout)


NARROW = 'shot 3\u202fPM.txt'  # git C-quotes a name like this unless asked for -z


def test_non_ascii(tmp):
    bare, work = make_pair(tmp)
    git(work, 'config', 'core.quotepath', 'true')
    commit_file(work, NARROW)
    git(work, 'push', 'origin', 'main')
    (work / 'new.txt').write_text('n')
    (work / 'a.txt').write_text('edited')
    r = gp.publish(work, message='inc', stage_tracked=True, include=['new.txt'])
    check('include beside a non-ASCII tracked file', r.status == 'committed-pushed', r)
    check('include leaves nothing behind', git(work, 'status', '--porcelain').stdout == '',
          git(work, 'status', '--porcelain').stdout)
    (work / 'd').mkdir()
    commit_file(work / 'd', 'caf\u00e9.txt')
    (work / 'd' / 'caf\u00e9.txt').write_text('edited')
    (work / 'd' / 'new.txt').write_text('n')
    r = gp.publish(work, message='dir', paths=['d'])
    check('scoped folder holding a non-ASCII name', r.status == 'committed-pushed', r)
    check('folder leaves nothing behind', git(work, 'status', '--porcelain').stdout == '',
          git(work, 'status', '--porcelain').stdout)


def test_nothing_named(tmp):
    bare, work = make_pair(tmp)
    (work / 'a.txt').write_text('edited')
    for label, paths in (('no paths', None), ('empty paths', [])):
        r = gp.publish(work, message='m', paths=paths)
        check(f'{label}: nothing committed', r.status == 'noop' and not r.committed, r)
        check(f'{label}: nothing staged', not gp.has_staged(work))


def test_long_lists(tmp):
    bare, work = make_pair(tmp)
    (work / 'many').mkdir()
    names = [f'many/a_reasonably_long_file_name_for_the_length_test_{i:04d}.txt' for i in range(700)]
    for n in names:
        (work / n).write_text('x')
    r = gp.publish(work, message='many', stage_tracked=True, include=names,
                   gate=lambda repo: (False, 'no'))
    check('long include list: gate unstages', r.status == 'blocked' and not gp.has_staged(work), r)
    r = gp.publish(work, message='many', stage_tracked=True, include=names)
    check('long include list commits', r.status == 'committed-pushed', r)
    for n in names:
        (work / n).unlink()
    r = gp.publish(work, message='gone', paths=['many'])
    check('large folder deletion commits', r.status == 'committed-pushed', r)


def test_add_failure(tmp):
    bare, work = make_pair(tmp)
    (work / 'z.txt').write_text('z')
    (work / '.git' / 'index.lock').write_text('')
    r = gp.publish(work, message='z', paths=['z.txt'])
    check('failed git add is reported', r.status == 'commit-failed' and 'git add' in r.message, r)
    r = gp.publish(work, message='z', stage_tracked=True)
    check('failed git add -u is reported', r.status == 'commit-failed' and not r.ok, r)


def test_ignored_folder(tmp):
    bare, work = make_pair(tmp)
    (work / 'ig').mkdir()
    (work / 'ig' / 'kept.txt').write_text('k')
    (work / '.gitignore').write_text('ig/\n')
    git(work, 'add', '-f', 'ig/kept.txt', '.gitignore')
    git(work, 'commit', '-m', 'tracked inside an ignored folder')
    git(work, 'push', 'origin', 'main')
    (work / 'ig' / 'kept.txt').write_text('edited')
    r = gp.publish(work, message='k', paths=['ig/kept.txt'])
    check('tracked file in an ignored folder', r.status == 'committed-pushed', r)
    (work / 'ig' / 'kept.txt').write_text('again')
    r = gp.publish(work, message='k2', paths=['ig'])
    check('the ignored folder itself', r.status == 'committed-pushed', r)


def test_commit_scoped_wrapper(tmp):
    import config_lib
    bare, work = make_pair(tmp)
    good = str(bare)
    git(work, 'remote', 'set-url', 'origin', str(Path(tmp) / 'missing.git'))
    (work / 'x.txt').write_text('x')
    r = config_lib._commit_scoped(work, ['x.txt'], 'add x')
    check('_commit_scoped reports unpushed', r == 'unpushed', r)
    git(work, 'remote', 'set-url', 'origin', good)
    r = config_lib._commit_scoped(work, ['x.txt'], 'add x')
    check('_commit_scoped retries with nothing dirty', r == 'pushed', r)
    # a file the user pre-staged elsewhere must not ride along in a scoped commit
    (work / 'user.txt').write_text('u')
    git(work, 'add', 'user.txt')
    (work / 'y.txt').write_text('y')
    r = config_lib._commit_scoped(work, ['y.txt'], 'add y')
    check('scoped commit ok with user file staged', r == 'committed-pushed', r)
    check('user pre-staged file left staged, uncommitted',
          'user.txt' not in git(work, 'ls-tree', '-r', '--name-only', 'HEAD').stdout
          and 'user.txt' in git(work, 'diff', '--cached', '--name-only').stdout)


def test_fork_branch(tmp):
    bare, work = make_pair(tmp)
    fork = Path(tmp) / 'fork.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(fork)], check=True)
    git(work, 'remote', 'add', 'fork', str(fork))
    (work / 'f.txt').write_text('f')
    r = gp.publish(work, message='fix', paths=['f.txt'], remote='fork', new_branch='my-fix')
    check('push to fork on a new branch', r.status == 'committed-pushed', r)
    check('fork has the branch', 'my-fix' in git(fork, 'branch').stdout)
    check('origin untouched', 'fix' not in git(bare, 'log', '--oneline', '--all').stdout.replace('add', ''))
    check('duplicate branch name reported', gp.publish(work, remote='fork', new_branch='my-fix').status == 'commit-failed')


def test_check_unpushed(tmp):
    import check_unpushed as cu
    bare, hub = make_pair(tmp)
    (hub / 'change_requests').mkdir()
    (hub / 'notes').mkdir()
    cu.HUB_ROOT = hub
    proj_bare = Path(tmp) / 'proj.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(proj_bare)], check=True)
    proj = Path(tmp) / 'proj'
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(proj)], check=True)
    git(proj, 'remote', 'add', 'origin', str(proj_bare))
    commit_file(proj, 'p.txt')
    git(proj, 'push', 'origin', 'main')
    check('in sync: consumer mode silent', cu.consumer_mode(proj, 'py') == [])
    # an operator-only hub commit alone is not the consumer's business
    commit_file(hub, 'notes/doc.md')
    check('consumer mode ignores unrelated hub commits', cu.consumer_mode(proj, 'py') == [],
          cu.consumer_mode(proj, 'py'))
    # a ticket stacked on top of that unrelated commit: no 1-to-1 match, so no fix command
    commit_file(hub, 'change_requests/t.md')
    lines = cu.consumer_mode(proj, 'py')
    check('mismatch is reported', len(lines) == 1 and 'hub' in lines[0], lines)
    check('mismatch prints no fix command', 'git_publish.py' not in lines[0] and 'Fix:' not in lines[0])
    check('mismatch says nothing is lost and what happens next',
          'Nothing is lost' in lines[0] and 'checkpoint' in lines[0])
    # once the unrelated commit is gone from ahead, the ticket alone is a clean 1-to-1 match
    git(hub, 'push', 'origin', 'main')
    commit_file(hub, 'change_requests/t2.md')
    lines = cu.consumer_mode(proj, 'py')
    check('1-to-1: stranded ticket alone gets a fix command',
          len(lines) == 1 and 'git_publish.py' in lines[0], lines)
    # the consumer's own stranded commit
    commit_file(proj, 'q.txt')
    check('consumer mode reports its own repo too', len(cu.consumer_mode(proj, 'py')) == 2)
    # toolkit-style silence: speak only when a push would be accepted
    git(hub, 'remote', 'set-url', 'origin', str(Path(tmp) / 'gone.git'))
    check('unreachable remote still reports (non-toolkit)',
          cu.report_repo('x', hub, 'py') is not None)
    check('toolkit stays silent when push would not be accepted',
          cu.report_repo('toolkit', hub, 'py', speak_only_if_accepted=True) is None)
    git(hub, 'remote', 'set-url', 'origin', str(bare))
    check('toolkit speaks when push would be accepted',
          cu.report_repo('toolkit', hub, 'py', speak_only_if_accepted=True) is not None)


def main():
    test_classifier()
    for fn in (test_basic, test_stranded_retry, test_check_readonly, test_behind_and_diverged,
               test_gate, test_no_remote, test_scope_and_deleted, test_empty_folder, test_non_ascii, test_nothing_named,
               test_long_lists, test_add_failure, test_ignored_folder, test_commit_scoped_wrapper, test_fork_branch, test_check_unpushed):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                fn(tmp)
            except Exception as e:  # a crash is a failure, not a silent skip
                check(fn.__name__, False, repr(e))
    print(f'\n{len(FAILS)} failure(s)' if FAILS else '\nall passed')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
