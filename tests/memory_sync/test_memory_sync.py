#!/usr/bin/env python3
"""Tests for scripts/memory_sync.py. Two temporary hub clones and two temporary Claude folders
stand in for two machines; nothing touches real memory or a real remote.
Run: <python_launcher> tests/memory_sync/test_memory_sync.py  (exit 0 = all pass)."""

import io
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
# No test may reach this machine's own Claude folder.
os.environ['CLAUDE_CONFIG_DIR'] = tempfile.mkdtemp(prefix='tc_test_claude_')
import memory_sync as ms

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'hooks'))
import memory_sync_hook as hook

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

    def pull_then_lose_the_race(root, fetch=True):
        out = real_pull(root, fetch)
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


def test_hook(tmp):
    bare, one, two = make_pair(tmp)
    project = one.hub
    folder = ms.memory_folder(project, one.claude)

    def run(kind, **kw):
        return hook.handle(dict(hook_event_name=kind, cwd=str(project), **kw), one.hub, 'ONE',
                           one.claude)

    out = run('SessionStart', source='startup')
    check('start: watches the memory folder',
          out['hookSpecificOutput']['watchPaths'] == [str(folder)] and folder.is_dir(), out)
    check('start: quiet when nothing is wrong', 'systemMessage' not in out, out)
    note = folder / 'alpha.md'
    note.write_text(NOTE.format('alpha', 'a'), encoding='utf-8')
    check('change: silent', run('FileChanged', file_path=str(note), event='add') is None)
    check('change: synced and pushed',
          'memory/_hub/alpha.md' in git(bare, 'ls-tree', '-r', '--name-only', 'main').stdout)
    saved = {'tool_name': 'Write', 'tool_input': {'file_path': str(note)}}
    out = run('PostToolUse', tool_response={'type': 'create'}, **saved)
    check('write: saved, with the share offer',
          out['systemMessage'] == 'Memory saved: alpha (say "share it" if other projects should '
          'have it too)' and 'share --project _hub --note alpha' in
          out['hookSpecificOutput']['additionalContext'], out)
    check('write: updated', run('PostToolUse', tool_response={'type': 'update'}, **saved)
          == {'systemMessage': 'Memory updated: alpha'})
    check('write: index and other files silent', not any(
        run('PostToolUse', tool_input={'file_path': str(p)}, tool_name='Write')
        for p in (folder / ms.INDEX, project / 'a.txt')))

    extra = folder / 'beta.md'
    extra.write_text(NOTE.format('beta', 'b'), encoding='utf-8')
    run('FileChanged', file_path=str(extra), event='add')

    def remote_files():
        return git(bare, 'ls-tree', '-r', '--name-only', 'main').stdout

    extra.unlink()
    run('FileChanged', file_path=str(extra), event='unlink')
    check('delete: waits for the index change', 'beta.md' in remote_files())
    run('FileChanged', file_path=str(folder / ms.INDEX), event='change')
    (folder / ms.INDEX).write_text('', encoding='utf-8')
    run('FileChanged', file_path=str(folder / ms.INDEX), event='change')
    check('delete: passed on', 'beta.md' not in remote_files(), remote_files())

    git(one.hub, 'remote', 'set-url', 'origin', str(Path(tmp) / 'missing.git'))
    note.write_text(NOTE.format('alpha', 'offline'), encoding='utf-8')
    run('FileChanged', file_path=str(note), event='change')
    out = run('PostToolUse', tool_response={'type': 'update'}, **saved)
    check('change: trouble shown at the next save', '[NOT-PUSHED]' in out['systemMessage'], out)
    git(one.hub, 'remote', 'set-url', 'origin', str(bare))
    hook.keep_notices(one.hub, '_hub', ['[NOT-PUSHED] left over from a killed session'])
    out = run('UserPromptSubmit', session_id='s9', prompt='hello')
    check('first message: drops a push notice this sync has resolved',
          'killed session' not in str(out), out)
    other = Path(tmp) / 'elsewhere'
    other.mkdir()
    check('unconnected folder does nothing', hook.handle(
        {'hook_event_name': 'SessionStart', 'cwd': str(other)}, one.hub, 'ONE', one.claude) is None)


def test_switched_off(tmp):
    real = hook.config_lib.get_shared_config, hook.handle, sys.stdin, hook.ms.turn_off
    ran, cleared = [], []
    hook.handle = lambda *a: ran.append(1)
    hook.ms.turn_off = lambda *a: cleared.append(1) or []  # main() works on the real hub
    try:
        for setting, expected in (({}, 1), ({'memory_sync': True}, 1), ({'memory_sync': False}, 0)):
            ran.clear()
            hook.config_lib.get_shared_config = lambda t, s=setting: dict(host_id='ONE', **s)
            sys.stdin = io.TextIOWrapper(io.BytesIO(b'{"hook_event_name": "SessionStart"}'))
            hook.main()
            check(f'hook with setting {setting} runs {expected} time(s)', len(ran) == expected, ran)
        check('switched off: the hook puts things back', cleared == [1], cleared)
    finally:
        hook.config_lib.get_shared_config, hook.handle, sys.stdin, hook.ms.turn_off = real


def test_lock(tmp):
    store = Path(tmp) / 'memory'
    scripts = Path(ms.__file__).parent
    holder = subprocess.Popen(
        [sys.executable, '-c', 'import sys, time; from pathlib import Path; '
         f'sys.path.insert(0, {str(scripts)!r}); import memory_sync as ms\n'
         f'with ms.lock(Path({str(store)!r})):\n print("held", flush=True); time.sleep(60)'],
        stdout=subprocess.PIPE, text=True)
    held = holder.stdout.readline().strip() == 'held'
    wait, ms.LOCK_WAIT_SECONDS = ms.LOCK_WAIT_SECONDS, 1
    try:
        with ms.lock(store):
            second = 'taken'
    except RuntimeError:
        second = 'refused'
    check('lock: one sync at a time', held and second == 'refused', second)
    holder.kill()
    holder.wait()
    started = time.time()
    with ms.lock(store):
        pass
    check('lock: freed when the holder is killed', time.time() - started < 1)
    ms.LOCK_WAIT_SECONDS = wait


def test_quick_resume(tmp):
    bare, one, two = make_pair(tmp)
    folder = ms.memory_folder(two.hub, two.claude)

    def run(kind, **kw):
        return hook.handle(dict(hook_event_name=kind, cwd=str(two.hub), **kw), two.hub, 'TWO',
                           two.claude)

    def other_machine_saves(body):
        source = ms.memory_folder(one.hub, one.claude)
        source.mkdir(parents=True, exist_ok=True)
        (source / 'alpha.md').write_text(NOTE.format('alpha', body), encoding='utf-8')
        ms.run_sync(one.hub, 'ONE', one.claude, {hook.ms.HUB_SLUG: source})

    other_machine_saves('first')
    run('SessionStart', source='startup')
    check('start: does not ask GitHub', not (folder / 'alpha.md').exists())
    out = run('UserPromptSubmit', session_id='s1', prompt='Quick resume.')
    check('quick resume: nothing pulled, nothing said', out is None
          and not (folder / 'alpha.md').exists(), out)
    check('quick resume: stays skipped for the session',
          run('UserPromptSubmit', session_id='s1', prompt='go on') is None
          and not (folder / 'alpha.md').exists())
    out = run('UserPromptSubmit', session_id='s2', prompt='resume')
    check('other first message: pulled and handed to Claude', (folder / 'alpha.md').exists()
          and 'first' in out['hookSpecificOutput']['additionalContext'], out)
    other_machine_saves('second')
    check('later messages do not pull',
          run('UserPromptSubmit', session_id='s2', prompt='go on') is None
          and 'first' in (folder / 'alpha.md').read_text())
    run('SessionStart', source='compact', session_id='s2')
    run('UserPromptSubmit', session_id='s2', prompt='go on')
    check('compact: still not a first message', 'first' in (folder / 'alpha.md').read_text())
    run('SessionStart', source='resume', session_id='s2')
    run('UserPromptSubmit', session_id='s2', prompt='go on')
    check('reopened session pulls again', 'second' in (folder / 'alpha.md').read_text())
    other_machine_saves('third')
    run('UserPromptSubmit', session_id='s1', prompt='resume')
    check('typed resume pulls after quick resume', 'third' in (folder / 'alpha.md').read_text())


def test_checkpoint_from_project(tmp):
    bare, one, two = make_pair(tmp)
    project = Path(tmp) / 'proj'
    project.mkdir()
    (one.hub / 'consumers').mkdir()
    (one.hub / 'consumers' / 'proj.md').write_text(
        f'```yaml\nname: P\nhosts:\n  ONE:\n    path: {project.as_posix()}\n```\n', encoding='utf-8')
    folder = ms.memory_folder(project, one.claude)
    folder.mkdir(parents=True)
    (folder / 'alpha.md').write_text(NOTE.format('alpha', 'a'), encoding='utf-8')

    def save():
        return ms.save_from_project(one.hub, 'ONE', one.claude, project)

    def remote():
        return git(bare, 'ls-tree', '-r', '--name-only', 'main').stdout

    check('checkpoint: does not start syncing memory', save() == (False, [])
          and 'memory/' not in remote())
    (one.hub / 'shared_resources').mkdir()
    (one.hub / 'shared_resources' / 'r.md').write_text('r', encoding='utf-8')
    git(one.hub, 'remote', 'set-url', 'origin', str(Path(tmp) / 'missing.git'))
    sent, m = save()
    check('checkpoint offline: reported', not sent and has(m, '[NOT-PUSHED]'), m)
    git(one.hub, 'remote', 'set-url', 'origin', str(bare))
    sent, m = save()
    check('checkpoint: waiting resource sent', sent and 'shared_resources/r.md' in remote(), m)
    ms.run_sync(one.hub, 'ONE', one.claude, {'proj': folder})
    (folder / 'beta.md').write_text(NOTE.format('beta', 'b'), encoding='utf-8')
    sent, m = save()
    check('checkpoint: a note no hook copied is sent', sent and 'memory/proj/beta.md' in remote(), m)
    check('checkpoint: nothing waiting is quiet', save() == (False, []))
    check('checkpoint: unconnected folder ignored',
          ms.save_from_project(one.hub, 'ONE', one.claude, Path(tmp)) == (False, []))


CATALOG = ('| Name | Kind | File | Category | Tier | Description | Added | Status |\n'
           '|---|---|---|---|---|---|---|---|\n')


def test_messages(tmp):
    bare, one, two = make_pair(tmp)
    project = Path(tmp) / 'proj'
    (project / '.claude' / 'skills' / 'seo').mkdir(parents=True)
    (project / '.claude' / 'skills' / 'seo' / 'SKILL.md').write_text(
        '---\nname: seo\ncategory: SEO\n---\nread shared_resources/used.md\n', encoding='utf-8')
    (two.hub / 'consumers').mkdir()
    (two.hub / 'consumers' / 'proj.md').write_text(
        f'```yaml\nname: P\nhosts:\n  TWO:\n    path: {project.as_posix()}\n```\n', encoding='utf-8')
    folder = ms.memory_folder(project, two.claude)

    def run(kind, **kw):
        out = hook.handle(dict(hook_event_name=kind, cwd=str(project), **kw), two.hub, 'TWO',
                          two.claude)
        return (out or {}).get('systemMessage', ''), str((out or {}).get('hookSpecificOutput', ''))

    def publish_resources(rows, files):
        git(one.hub, 'pull', '-q')
        (one.hub / 'shared_resources').mkdir(exist_ok=True)
        for name, text in files.items():
            (one.hub / 'shared_resources' / name).write_text(text, encoding='utf-8')
        (one.hub / 'shared_resources' / 'CATALOG.md').write_text(CATALOG + ''.join(
            f'| {n} | reference | `{f}` | {c} |  | d | 2026-01-01 |  |\n' for n, f, c in rows),
            encoding='utf-8')
        git(one.hub, 'add', 'shared_resources')
        git(one.hub, 'commit', '-qm', 'resources')
        git(one.hub, 'push', '-q')

    publish_resources([('Used', 'used.md', '')], {'used.md': 'v1'})
    git(two.hub, 'pull', '-q')
    run('SessionStart', source='startup')
    said, _ = run('UserPromptSubmit', session_id='a', prompt='hello')
    check('message: current says nothing', said == '', said)
    publish_resources([('Used', 'used.md', ''), ('Ranking', 'rank.md', 'SEO'),
                       ('Git Tips', 'tips.md', '')],
                      {'used.md': 'v2', 'rank.md': 'r', 'tips.md': 't'})
    said, context = run('UserPromptSubmit', session_id='b', prompt='hello')
    check('message: resources by how they matter here', 'in use here: Used' in said
          and 'ready to use here: Ranking' in said and 'Git Tips' not in said + context
          and 'rank.md' in context, said)
    said, _ = run('UserPromptSubmit', session_id='c', prompt='hello')
    check('message: news told once', said == '', said)

    note = folder / 'gamma.md'
    note.write_text(NOTE.format('gamma', 'g'), encoding='utf-8')
    run('FileChanged', file_path=str(note), event='add')
    said, _ = run('UserPromptSubmit', session_id='c', prompt='go on')
    check('message: send confirmed at the next message', 'Sent to GitHub: gamma' in said,
          said)
    check('message: confirmed once', run('UserPromptSubmit', session_id='c', prompt='go on')[0] == '')
    git(two.hub, 'remote', 'set-url', 'origin', str(Path(tmp) / 'missing.git'))
    note.write_text(NOTE.format('gamma', 'offline'), encoding='utf-8')
    run('FileChanged', file_path=str(note), event='change')
    said, _ = run('UserPromptSubmit', session_id='c', prompt='go on')
    check('message: not called sent while offline', 'Sent to' not in said and 'NOT-PUSHED' in said, said)
    said, _ = run('UserPromptSubmit', session_id='o', prompt='hello')
    check('message: offline says GitHub was not checked', 'GitHub was not checked' in said, said)
    git(two.hub, 'remote', 'set-url', 'origin', str(bare))
    said, _ = run('UserPromptSubmit', session_id='d', prompt='hello')
    check('message: sent once back online', 'Sent to GitHub: gamma' in said, said)


def test_first_arrival(tmp):
    bare, one, two = make_pair(tmp)
    project = Path(tmp) / 'proj'
    project.mkdir()
    (two.hub / 'consumers').mkdir()
    (two.hub / 'consumers' / 'proj.md').write_text(
        f'```yaml\nname: P\nhosts:\n  TWO:\n    path: {project.as_posix()}\n'
        'private_categories:\n  - category: SEO\n```\n', encoding='utf-8')
    (two.hub / 'shared_resources').mkdir()
    (two.hub / 'shared_resources' / 'rank.md').write_text('r\n', encoding='utf-8')
    (two.hub / 'shared_resources' / 'CATALOG.md').write_text(
        CATALOG + '| Ranking | reference | `rank.md` | SEO |  | d | 2026-01-01 |  |\n',
        encoding='utf-8')

    def run(kind, **kw):
        out = hook.handle(dict(hook_event_name=kind, cwd=str(project), **kw), two.hub, 'TWO',
                          two.claude)
        context.append((out or {}).get('hookSpecificOutput', {}).get('additionalContext', ''))
        return (out or {}).get('systemMessage', '')

    context = []
    line = '1 shared resource added to this project (SEO).'
    check('arrival: not said at session start', line not in run('SessionStart', source='startup'))
    said = run('UserPromptSubmit', session_id='a', prompt='hello')
    check('arrival: said at the first message', line in said, said)
    check('arrival: Claude given the index line',
          '- [Ranking](tc_shared_rank.md) - d' in context[-1], context[-1])
    said = run('UserPromptSubmit', session_id='b', prompt='hello')
    check('arrival: said once', 'added to this project' not in said, said)
    check('arrival: note given once', 'just added' not in context[-1], context[-1])

    folder = ms.memory_folder(project, two.claude)
    copy = folder / 'tc_shared_rank.md'
    (folder / 'own.md').write_text(NOTE.format('own', 'o'), encoding='utf-8')
    run('SessionStart', source='startup')  # a new note is rewritten by its first sync
    old = time.time() - 90 * 86400
    for path in (copy, folder / 'own.md'):
        os.utime(path, (old, old))
    text = copy.read_bytes()
    run('SessionStart', source='startup')
    check('session start: copy dated now', time.time() - copy.stat().st_mtime < 3600)
    check('session start: copy text unchanged', copy.read_bytes() == text)
    check('session start: own memory keeps its date',
          time.time() - (folder / 'own.md').stat().st_mtime > 80 * 86400)

    hub_log = two.hub / 'memory' / '.state' / 'hook.log'
    logged = hub_log.read_text(encoding='utf-8')
    run('FileChanged', event='change', file_path=str(copy))
    check('watcher: a redated copy starts no sync', hub_log.read_text(encoding='utf-8') == logged)
    copy.write_text(copy.read_text(encoding='utf-8') + '\nedited here\n', encoding='utf-8')
    run('FileChanged', event='change', file_path=str(copy))
    check('watcher: an edited copy still syncs',
          'edited here' in (two.hub / 'shared_resources' / 'rank.md').read_text(encoding='utf-8'))


def test_uninstall(tmp):
    bare, one, two = make_pair(tmp)
    (one.hub / 'shared_resources').mkdir()
    (one.hub / 'shared_resources' / 'rank.md').write_text('r\n', encoding='utf-8')
    (one.hub / 'shared_resources' / 'CATALOG.md').write_text(
        CATALOG + '| Ranking | reference | `rank.md` | always loaded |  | d | 2026-01-01 |  |\n',
        encoding='utf-8')
    folder = ms.memory_folder(one.hub, one.claude)
    folder.mkdir(parents=True)
    (folder / 'early.md').write_text(NOTE.format('early', 'e'), encoding='utf-8')
    ms.run_sync(one.hub, 'ONE', one.claude, {'_hub': folder})
    rules = one.claude / 'rules' / 'tower_crane_always_loaded.md'
    written = rules.read_text(encoding='utf-8')
    (folder / 'late.md').write_text(NOTE.format('late', 'l'), encoding='utf-8')
    ms.uninstall(one.hub, 'ONE', one.claude)
    check('uninstall: last note sent', 'memory/_hub/late.md'
          in git(bare, 'ls-tree', '-r', '--name-only', 'main').stdout)
    check('uninstall: always-loaded file removed', not rules.exists())
    check('uninstall: memory stays', (folder / 'late.md').is_file())
    rules.parent.mkdir(parents=True, exist_ok=True)
    rules.write_text(written + 'mine\n', encoding='utf-8')
    messages = ms.uninstall(one.hub, 'ONE', one.claude, sync=False)
    check('uninstall: an edited file is left and reported',
          rules.exists() and any(m.startswith('[KEPT]') for m in messages), messages)


def test_state_never_committed(tmp):
    bare, one, two = make_pair(tmp)
    folder = ms.memory_folder(one.hub, one.claude)
    folder.mkdir(parents=True)
    (folder / 'alpha.md').write_text(NOTE.format('alpha', 'a'), encoding='utf-8')
    for kind in ('SessionStart', 'UserPromptSubmit'):  # a hub's very first session
        hook.handle({'hook_event_name': kind, 'cwd': str(one.hub), 'session_id': 's'}, one.hub, 'ONE',
                    one.claude)
    tracked = git(bare, 'ls-tree', '-r', '--name-only', 'main').stdout
    check('first sync commits no machine state', 'memory/_hub/alpha.md' in tracked
          and '.state' not in tracked, tracked)


def test_folder_name():
    check('folder name', ms.folder_name('C:\\Users\\x\\My Docs\\tower_crane')
          == 'C--Users-x-My-Docs-tower-crane')


def main():
    test_folder_name()
    test_index_layout()
    for test in (test_copy_and_merge, test_conflicts, test_held_deletions,
                 test_git_clash_and_offline, test_push_race,
                 test_dry_run_and_adopt, test_hook, test_switched_off, test_lock,
                 test_quick_resume,
                 test_checkpoint_from_project,
                 test_messages, test_first_arrival, test_uninstall,
                 test_state_never_committed):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            test(tmp)
    print(f'\n{len(FAILS)} failure(s)')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
