#!/usr/bin/env python3
"""Tests for scripts/memory_sync.py. Two temporary hub clones and two temporary Claude folders
stand in for two machines; nothing touches real memory or a real remote.
Run: <python_launcher> tests/memory_sync/test_memory_sync.py  (exit 0 = all pass)."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import memory_sync as ms

FAILS = []
NOTE = '---\nname: {0}\ndescription: d\nmetadata: \n  type: user\n---\n\n{1}\n'


def check(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  {detail}'))
    if not cond:
        FAILS.append(name)


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + list(args), capture_output=True, text=True)


class Machine:
    def __init__(self, tmp, host, bare):
        self.host = host
        self.hub = Path(tmp) / host / 'hub'
        self.claude = Path(tmp) / host / 'claude'
        self.folder = self.claude / 'projects' / 'p' / 'memory'
        self.folder.mkdir(parents=True)
        subprocess.run(['git', 'clone', '-q', str(bare), str(self.hub)], capture_output=True)
        git(self.hub, 'config', 'user.name', 't')
        git(self.hub, 'config', 'user.email', 't@t')

    def save(self, name, body, hook=None, age=0):
        path = self.folder / f'{name}.md'
        path.write_text(NOTE.format(name, body), encoding='utf-8')
        os.utime(path, (time.time() + age, time.time() + age))
        index = self.folder / ms.INDEX
        lines = [l for l in self.index().splitlines() if f'({name}.md)' not in l]
        index.write_text('\n'.join(lines + [f'- [{name}]({name}.md) - {hook or body}']) + '\n',
                         encoding='utf-8')

    def delete(self, name):
        (self.folder / f'{name}.md').unlink()
        lines = [l for l in self.index().splitlines() if f'({name}.md)' not in l]
        (self.folder / ms.INDEX).write_text(''.join(l + '\n' for l in lines), encoding='utf-8')

    def index(self):
        path = self.folder / ms.INDEX
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def read(self, name):
        path = self.folder / f'{name}.md'
        return path.read_text(encoding='utf-8') if path.exists() else None

    def sync(self, **kw):
        return ms.run_sync(self.hub, self.host, self.claude, {'proj': self.folder}, **kw)


def has(messages, tag, name=''):
    return any(m.startswith(tag) and name in m for m in messages)


def make_pair(tmp):
    bare = Path(tmp) / 'remote.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(bare)], check=True)
    seed = Path(tmp) / 'seed'
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(seed)], check=True)
    (seed / 'a.txt').write_text('a')
    git(seed, 'add', 'a.txt')
    git(seed, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'seed')
    git(seed, 'push', '-q', str(bare), 'main')
    return bare, Machine(tmp, 'ONE', bare), Machine(tmp, 'TWO', bare)


def test_copy_and_merge(tmp):
    bare, one, two = make_pair(tmp)
    one.save('alpha', 'from one')
    two.save('beta', 'from two')
    m1, m2 = one.sync(), two.sync()
    one.sync()
    check('first sync merges both ways', one.read('beta') and two.read('alpha'), (m1, m2))
    check('index holds both', all(f'({n}.md)' in one.index() and f'({n}.md)' in two.index()
                                  for n in ('alpha', 'beta')), one.index())
    check('saved-by stamp', 'tc_saved_host: ONE' in two.read('alpha')
          and 'tc_saved_host: TWO' in one.read('beta'), two.read('alpha'))
    check('second run is quiet', one.sync() == [] and two.sync() == [])

    two.save('alpha', 'edited on two')  # the rewrite drops the stamp
    two.sync()
    one.sync()
    check('edit travels, stamp restored', 'edited on two' in one.read('alpha')
          and 'tc_saved_host: ONE' in one.read('alpha'), one.read('alpha'))
    check('index line updated', 'edited on two' in one.index(), one.index())

    one.delete('beta')
    m1 = one.sync()
    two.sync()
    check('deletion travels', two.read('beta') is None and '(beta.md)' not in two.index(),
          (m1, two.index()))


def test_conflicts(tmp):
    bare, one, two = make_pair(tmp)
    one.save('alpha', 'start')
    one.save('gamma', 'start')
    one.sync()
    two.sync()
    one.save('alpha', 'older text', age=-500)
    two.save('alpha', 'newer text', age=500)
    two.sync()
    m = one.sync()
    check('newer wins', 'newer text' in one.read('alpha') and has(m, '[CONFLICT]'), m)
    kept = list((one.hub / 'memory' / '_conflicts' / 'proj').glob('*alpha.md'))
    check('older kept in hub', kept and 'older text' in kept[0].read_text(), kept)
    check('no conflict markers', '<<<<<<<' not in one.read('alpha') + one.index())

    one.delete('gamma')
    two.save('gamma', 'still wanted')
    two.sync()
    m = one.sync()
    check('edit beats delete', 'still wanted' in (one.read('gamma') or '') and has(m, '[KEPT]'), m)


def test_held_deletions(tmp):
    bare, one, two = make_pair(tmp)
    one.save('alpha', 'a')
    one.save('beta', 'b')
    one.sync()
    two.sync()
    for f in one.folder.iterdir():
        f.unlink()
    m = one.sync()
    two.sync()
    check('emptied folder deletes nothing', has(m, '[HELD]') and two.read('alpha'), m)
    check('held again next run', has(one.sync(), '[HELD]'))
    m = one.sync(confirm_deletions=True)
    two.sync()
    check('confirmed deletion travels', two.read('alpha') is None, m)

    one.save('keep', 'k')
    one.save('moved', 'm')
    one.sync()
    other = one.claude / 'projects' / 'other' / 'memory'
    other.mkdir(parents=True)
    (other / 'moved.md').write_text(one.read('moved'), encoding='utf-8')
    one.delete('moved')
    m = one.sync()
    check('note found elsewhere is held', has(m, '[HELD]', 'moved'), m)

    two.sync()
    (two.claude / '.claude.json').write_text('{"memoryMoveYes": true}')
    two.delete('keep')
    m = two.sync()
    check('cloud memory holds deletions', has(m, '[HELD]', 'keep'), m)


def test_git_clash_and_offline(tmp):
    bare, one, two = make_pair(tmp)
    one.save('alpha', 'start')
    one.sync()
    two.sync()
    git(two.hub, 'remote', 'set-url', 'origin', str(Path(tmp) / 'missing.git'))
    two.save('alpha', 'offline on two')
    two.save('delta', 'd')
    m = two.sync()
    check('offline is reported', has(m, '[OFFLINE]') and has(m, '[NOT-PUSHED]'), m)
    time.sleep(1.1)
    one.save('alpha', 'later on one')
    one.sync()
    git(two.hub, 'remote', 'set-url', 'origin', str(bare))
    m = two.sync()
    check('stranded commit reconciled', has(m, '[CONFLICT]') and not has(m, '[NOT-PUSHED]')
          and not has(m, '[PULL-BLOCKED]'), m)
    check('newer commit wins', 'later on one' in two.read('alpha'), two.read('alpha'))
    one.sync()
    check('both converge', one.read('delta') is not None
          and ms.strip_stamp(one.read('alpha')) == ms.strip_stamp(two.read('alpha')))


def test_push_race(tmp):
    bare, one, two = make_pair(tmp)
    one.save('alpha', 'start')
    one.sync()
    two.sync()
    one.save('alpha', 'race one')
    time.sleep(1.1)
    two.save('alpha', 'race two')
    real_pull, fired = ms.pull_hub, []

    def pull_then_lose_the_race(root):
        out = real_pull(root)
        if not fired and Path(root) == two.hub:
            fired.append(True)
            one.sync()
            time.sleep(1.1)
        return out

    ms.pull_hub = pull_then_lose_the_race
    try:
        m = two.sync()
    finally:
        ms.pull_hub = real_pull
    check('push mid-run: merged, pushed, reported',
          fired and has(m, '[CONFLICT]') and not has(m, '[NOT-PUSHED]'), m)
    one.sync()
    two.sync()
    check('push mid-run: both converge', one.read('alpha') == two.read('alpha'))


def test_dry_run_and_adopt(tmp):
    bare, one, two = make_pair(tmp)
    one.save('alpha', 'a')
    before = one.read('alpha')
    m = one.sync(dry_run=True)
    check('dry run writes nothing', has(m, '[TO HUB]') and not (one.hub / 'memory').exists()
          and one.read('alpha') == before, m)
    one.sync()
    old = one.claude / 'projects' / 'old' / 'memory'
    old.mkdir(parents=True)
    (old / 'stray.md').write_text(NOTE.format('stray', 's'), encoding='utf-8')
    (old / 'alpha.md').write_text(NOTE.format('alpha', 'different'), encoding='utf-8')
    (old / ms.INDEX).write_text('- [stray](stray.md) - s\n', encoding='utf-8')
    found = ms.find_stranded(one.claude, [one.folder])
    check('stranded folder found', [(f, n) for f, n, _ in found] == [(old, 2)], found)
    m = ms.adopt(one.hub, one.host, one.claude, 'proj', old)
    one.sync()
    check('adopt adds, keeps ours', one.read('stray') and 'different' not in one.read('alpha')
          and '(stray.md)' in one.index() and has(m, '[CONFLICT]'), m)
    check('adopt leaves source', (old / 'stray.md').exists())


def test_index_layout():
    names = {'x.md', 'y.md', 'z.md'}
    base = '# T\n\n## A\n- [x](x.md) - x\n\n## B\n- [y](y.md) - y\n'
    merged = ms.merge_index(base, base, base, True, set(), names, names)
    check('index layout preserved', merged == (base, base), merged)
    hub = base.replace('- [x](x.md) - x\n', '- [x](x.md) - x\n- [z](z.md) - z\n')
    merged = ms.merge_index(base, base, hub, True, set(), names, names)[0]
    check('added line stays under its heading', merged == hub, merged)


def test_folder_name():
    check('folder name', ms.folder_name('C:\\Users\\x\\My Docs\\tower_crane')
          == 'C--Users-x-My-Docs-tower-crane')


def main():
    test_folder_name()
    test_index_layout()
    for test in (test_copy_and_merge, test_conflicts, test_held_deletions,
                 test_git_clash_and_offline, test_push_race,
                 test_dry_run_and_adopt):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            test(tmp)
    print(f'\n{len(FAILS)} failure(s)')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
