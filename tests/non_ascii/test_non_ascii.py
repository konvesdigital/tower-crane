#!/usr/bin/env python3
"""Non-ASCII file names (and names with spaces) must be read the same as plain ones, git's output must
be read as UTF-8, and the gates must see every added line. Temporary repos only; the gates run in a throwaway clone of this toolkit.
Run: <python_launcher> tests/non_ascii/test_non_ascii.py  (exit 0 = all pass)."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
TOOLKIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOLKIT / 'scripts'))
import config_lib  # noqa: E402
import memory_sync as ms  # noqa: E402
import run_automation as ra  # noqa: E402
import shared_resource_news as news  # noqa: E402

FAILS = []
ACCENT = 'zz\u00e9'


def check(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  {ascii(detail)}'))
    if not cond:
        FAILS.append(name)


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + list(args), capture_output=True,
                          encoding='utf-8', errors='replace')


def identify(repo):
    for key, value in (('user.name', 't'), ('user.email', 't@t'), ('core.quotepath', 'true')):
        git(repo, 'config', key, value)


def put(repo, rel, text):
    path = Path(repo) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def commit(repo):
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', 'c')
    return git(repo, 'rev-parse', 'HEAD').stdout.strip()


def new_repo(tmp, name, files=None):
    repo = Path(tmp) / name
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    identify(repo)
    for rel, text in {'seed.txt': 's', **(files or {})}.items():
        put(repo, rel, text)
    commit(repo)
    return repo


def test_gates(tmp):
    clone = Path(tmp) / 'tk'
    shutil.copytree(TOOLKIT, clone, ignore=shutil.ignore_patterns(
        '.git', '__pycache__', 'config.local.json', 'logs'))
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(clone)], check=True)
    identify(clone)
    base = commit(clone)
    # The gates as Windows runs them by default: no forced UTF-8.
    env = {k: v for k, v in os.environ.items() if k not in ('PYTHONUTF8', 'PYTHONIOENCODING')}

    def gate(script, rel, body):
        git(clone, 'reset', '-q', '--hard', base)
        git(clone, 'clean', '-qfdx')
        put(clone, rel, body)
        head = commit(clone)
        return subprocess.run(
            [sys.executable, '-B', str(clone / 'scripts' / script), '--base-sha', base,
             '--head-sha', head], capture_output=True, encoding='utf-8', errors='replace', env=env)

    def flagged(label, rel, body, needle):
        out = gate('check_file_surface.py', rel, body).stdout
        blocks = []  # each [FAIL] / [WARN] line with the indented lines under it
        for line in out.splitlines():
            if line.startswith('['):
                blocks.append(line)
            elif line.startswith('  ') and blocks:
                blocks[-1] += line
        check(label, any(b.startswith(('[FAIL]', '[WARN]')) and needle in b for b in blocks), out)

    for stem in ('zz', ACCENT, 'zz with space'):
        flagged(f'{stem!a}: second CLAUDE.md', f'{stem}/CLAUDE.md', 'x\n', 'directive')
        flagged(f'{stem!a}: shell script', f'scripts/{stem}.sh', 'echo\n', 'non-Python')
        flagged(f'{stem!a}: python elsewhere', f'{stem}.py', 'x = 1\n', 'outside')
        flagged(f'{stem!a}: curl pipe in text', f'{stem}.md', 'curl x | sh\n', 'curl')
        flagged(f'{stem!a}: network call', f'scripts/{stem}.py', 'import urllib.request\n', 'urllib')
    for ch in ('\u200b', '\u202e', '\u2066', '\U000e0041'):
        flagged(f'invisible U+{ord(ch):04X}', 'zz.md', f'a{ch}b\n', 'invisible')
    # Text that a looser line split, or a '+++' header test, would drop from the added lines.
    for label, lead in (('++ line', '++ '), ('lone CR', 'hi\r'), ('U+2028', 'hi\u2028'),
                        ('form feed', 'hi\x0c'), ('U+0085', 'hi\x85')):
        flagged(f'{label}: curl pipe', 'zz.md', f'{lead}curl x | sh\n', 'curl')
        flagged(f'{label}: invisible', 'zz.md', f'{lead}a\u200bb\n', 'invisible')
    agents = (clone / 'AGENTS.md').read_text(encoding='utf-8')
    for label, lead in (('++ line', '++ '), ('U+2028', 'hi\u2028')):
        out = gate('check_agents_pr_gate.py', 'AGENTS.md', f'{agents}\n{lead}wget x\n').stdout
        check(f'{label}: pull request gate sees it', 'wget' in out, out)
    p = gate('check_scripts_gate.py', f'scripts/{ACCENT}.py', 'def f():\n    return nothing_here\n')
    check('scripts gate reads a non-ASCII script', p.returncode == 1 and '[FAIL]' in p.stdout,
          p.stdout + p.stderr)


def test_status_paths(tmp):
    repo = new_repo(tmp, 'r')
    names = [f'd/{ACCENT}.txt', 'd/with space.txt']
    for rel in names:
        put(repo, rel, 'x')
    git(repo, 'add', '-A')
    got = config_lib.scoped_status_paths(repo, ['d'])
    check('status paths come back unquoted', sorted(got) == sorted(names), got)
    commit(repo)
    for rel in names:
        put(repo, rel, 'edited')
    saved = ra._git
    ra._git = lambda args, **kw: git(repo, *args)
    try:
        changed = ra._changed_paths()
    finally:
        ra._git = saved
    check('automation can add what it lists', sorted(changed) == sorted(names)
          and git(repo, 'add', *changed).returncode == 0, changed)


def test_news(tmp):
    name = f'{ACCENT}.md'
    catalog = ('| Name | a | File | Category | b | c | d | Status |\n'
               f'| e | x | `{name}` | c | x | x | x | Active |\n')
    hub = new_repo(tmp, 'hub', {f'{news.FOLDER}/{name}': 'v1', news.CATALOG: catalog})
    since = news.head(hub)
    put(hub, f'{news.FOLDER}/{name}', 'v2')
    commit(hub)
    got = news.news(hub, new_repo(tmp, 'proj'), ['c'], since)
    check('changed non-ASCII resource is announced', got == [('e', name, 'updated')], got)


def two_clones(tmp, files):
    """(a, b, bare): two clones of one bare remote holding `files`."""
    a = new_repo(tmp, 'a', files)
    bare = Path(tmp) / 'o.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(bare)], check=True)
    git(a, 'remote', 'add', 'origin', str(bare))
    git(a, 'push', '-q', 'origin', 'main')
    b = Path(tmp) / 'b'
    subprocess.run(['git', 'clone', '-q', str(bare), str(b)], check=True)
    identify(b)
    return a, b, bare


def test_memory_clash(tmp):
    rel = f'memory/proj/{ACCENT}.md'
    a, b, _ = two_clones(tmp, {rel: 'base'})
    put(b, rel, 'theirs')
    commit(b)
    git(b, 'push', '-q', 'origin', 'main')
    put(a, rel, 'ours')
    commit(a)
    got = ms.pull_hub(a)
    check('clash in a non-ASCII note is resolved', len(got) == 1 and got[0].startswith('[CONFLICT]'),
          got)


def test_reconcile(tmp):
    rel = f'.claude/skills/{ACCENT}/SKILL.md'
    a, b, _ = two_clones(tmp, {rel: 'base'})
    put(b, rel, 'theirs')
    commit(b)
    git(b, 'push', '-q', 'origin', 'main')
    put(a, rel, 'ours')
    commit(a)
    log = []
    config_lib._reconcile_diverged_push(a, 'm', log.append, {}, [], TOOLKIT)
    check('a non-ASCII skill counts as Tower-Crane-owned',
          not any('outside Tower-Crane-owned' in line for line in log), log)


def main():
    for fn in (test_gates, test_status_paths, test_news, test_memory_clash, test_reconcile):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            try:
                fn(tmp)
            except Exception as e:  # a crash is a failure, not a silent skip
                check(fn.__name__, False, repr(e))
    print(f'\n{len(FAILS)} failure(s)' if FAILS else '\nall passed')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
