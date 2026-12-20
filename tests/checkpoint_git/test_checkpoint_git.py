#!/usr/bin/env python3
"""Tests for scripts/checkpoint_git.py's catalog-entry guard and
both checkpoint scripts' handling of new folders. Runs a copy of the scripts inside a
temporary hub with a local bare remote; nothing touches a real remote.
Run: <python_launcher> tests/checkpoint_git/test_checkpoint_git.py  (exit 0 = all pass)."""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / 'scripts'
FAILS = []


def check(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  {detail}'))
    if not cond:
        FAILS.append(name)


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + list(args), capture_output=True, text=True,
                          check=True).stdout


def row(name):
    return f'| {name} | reference | `{name}.md` | | | d | 2026-01-01 | |\n'


HEADER = ('| Name | Kind | File | Category | Tier | Description | Added | Status |\n'
          '|---|---|---|---|---|---|---|---|\n')


def make_hub(tmp):
    bare, hub = Path(tmp) / 'remote.git', Path(tmp) / 'hub'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(bare)], check=True)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(hub)], check=True)
    git(hub, 'config', 'user.name', 't')
    git(hub, 'config', 'user.email', 't@t')
    git(hub, 'remote', 'add', 'origin', str(bare))
    shutil.copytree(SCRIPTS, hub / 'toolkit' / 'scripts',
                    ignore=shutil.ignore_patterns('__pycache__'))
    (hub / 'toolkit' / 'config.local.json').write_text(json.dumps(
        {'shared_root': (hub / 'toolkit').as_posix(), 'python_launcher': sys.executable,
         'host_id': 'TEST'}))
    (hub / '.gitignore').write_text('toolkit/\n__pycache__/\n')
    (hub / 'shared_resources').mkdir()
    (hub / 'shared_resources' / 'CATALOG.md').write_text(HEADER)
    git(hub, 'add', '-A')
    git(hub, 'commit', '-qm', 'init')
    git(hub, 'push', '-q', 'origin', 'main')
    return bare, hub


def run(hub, *args):
    r = subprocess.run([sys.executable, str(hub / 'toolkit' / 'scripts' / 'checkpoint_git.py'),
                        '--message', 'm'] + list(args), capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def test_new_folder(script, extra):
    """Files in a new folder are listed one by one; --include takes a file or the folder."""
    with tempfile.TemporaryDirectory() as tmp:
        bare, hub = make_hub(tmp)
        (hub / 'new' / 'sub').mkdir(parents=True)
        for name in ('new/notes.md', 'new/scratch.txt', 'new/sub/deep.md'):
            (hub / name).write_text('x')
        args = [str(hub / 'toolkit' / 'scripts' / script), '--message', 'm'] + extra(hub)

        def go(*more):
            r = subprocess.run([sys.executable] + args + list(more), capture_output=True, text=True)
            return r.returncode, r.stdout + r.stderr

        def pushed():
            return git(bare, 'ls-tree', '-r', '--name-only', 'main').split()

        code, out = go()
        check(f'{script}: each new file listed', code == 2 and 'new/notes.md' in out
              and 'new/sub/deep.md' in out, out)
        code, out = go('--include', 'new\\notes.md', '--skip-untracked')
        check(f'{script}: one file in a new folder', code == 0 and 'new/notes.md' in pushed()
              and 'new/scratch.txt' not in pushed(), out)
        code, out = go('--include', 'new/')
        check(f'{script}: folder takes the rest', code == 0 and 'new/scratch.txt' in pushed()
              and 'new/sub/deep.md' in pushed(), out)


def main():
    test_new_folder('checkpoint_git.py', lambda hub: [])
    test_new_folder('checkpoint_consumer.py', lambda hub: ['--project-root', str(hub)])
    with tempfile.TemporaryDirectory() as tmp:
        bare, hub = make_hub(tmp)
        (hub / 'shared_resources' / 'CATALOG.md').write_text(HEADER + row('new'))
        (hub / 'shared_resources' / 'new.md').write_text('entry')
        (hub / 'scratch.txt').write_text('x')
        head = git(hub, 'rev-parse', 'HEAD')

        code, out = run(hub, '--skip-untracked')
        check('skipped entry stops the run', code == 2 and 'shared_resources/new.md' in out, out)
        check('nothing committed or staged', git(hub, 'rev-parse', 'HEAD') == head
              and not git(hub, 'diff', '--cached', '--name-only'))
        check('scratch file not named', 'scratch.txt' not in out, out)

        code, out = run(hub, '--skip-untracked', '--include', 'shared_resources/new.md')
        pushed = git(bare, 'ls-tree', '-r', '--name-only', 'main').split()
        check('included entry pushes with its row', code == 0
              and 'shared_resources/new.md' in pushed, out)
        check('scratch file still left alone', 'scratch.txt' not in pushed)

    print(f'{len(FAILS)} failure(s)')
    sys.exit(1 if FAILS else 0)


if __name__ == '__main__':
    main()
