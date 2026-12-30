#!/usr/bin/env python3
"""Tests for scripts/shared_copy.py, run through memory_sync on two temporary machines.
Run: <python_launcher> tests/memory_sync/test_shared_copy.py  (exit 0 = all pass)."""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_memory_sync as t  # noqa: E402
import shared_copy as sc  # noqa: E402

ms, check, has, git = t.ms, t.check, t.has, t.git
HEAD = '| Name | Kind | File | Category | Tier | Description | Added | Status |\n|---|---|---|---|---|---|---|---|\n'
ROW = '| {0} title | insight | `{0}.md` | {1} | | about {0} | 2026-01-01 | {2} |\n'
REGISTRY = '# P\n\n```yaml\nname: P\nhosts:\nprivate_categories:\n  - category: SEO\n    since: 2026-01-01\n```\n'
COPY = 'tc_shared_seo.md'


def catalog(machine, *rows):
    (machine.hub / 'shared_resources' / 'CATALOG.md').write_text(
        HEAD + ''.join(ROW.format(*r) for r in rows), encoding='utf-8')


def publish(machine, message):
    git(machine.hub, 'add', '-A', 'shared_resources', 'consumers')
    git(machine.hub, 'commit', '-qm', message)
    git(machine.hub, 'push', '-q', 'origin', 'main')


def setup(tmp):
    bare, one, two = t.make_pair(tmp)
    for folder in ('shared_resources', 'consumers'):
        (one.hub / folder).mkdir()
    (one.hub / 'consumers' / 'proj.md').write_text(REGISTRY, encoding='utf-8')
    (one.hub / 'shared_resources' / 'seo.md').write_bytes(b'# SEO\r\n\r\nfirst\r\n')
    (one.hub / 'shared_resources' / 'other.md').write_text('other\n', encoding='utf-8')
    (one.hub / 'shared_resources' / 'all.md').write_text('always\n', encoding='utf-8')
    catalog(one, ('seo', 'SEO', ''), ('other', 'Software', ''), ('all', 'Always loaded', ''))
    publish(one, 'resources')
    git(two.hub, 'pull', '-q')
    return one, two


def copy_of(machine):
    path = machine.folder / COPY
    return path.read_text(encoding='utf-8') if path.exists() else None


def edit(machine, old, new):
    path = machine.folder / COPY
    path.write_text(copy_of(machine).replace(old, new), encoding='utf-8')


def source(machine):
    return (machine.hub / 'shared_resources' / 'seo.md').read_bytes()


def rules(machine):
    path = machine.claude / 'rules' / sc.RULES_FILE
    return path.read_text(encoding='utf-8') if path.exists() else None


def test(tmp):
    one, two = setup(tmp)
    one.save('alpha', 'own memory')
    messages = one.sync()
    two.sync()
    check('copy made for a followed category', 'first' in (copy_of(one) or ''), messages)
    check('copy has name and description',
          'name: tc_shared_seo\ndescription: "seo title: about seo"' in copy_of(one), copy_of(one))
    check('index line added', f'({COPY}) - about seo' in one.index(), one.index())
    check('unfollowed category not copied', not (one.folder / 'tc_shared_other.md').exists())
    check('always loaded goes to rules, not memory',
          'always' in (rules(one) or '') and not (one.folder / 'tc_shared_all.md').exists())
    check('copies stay out of the memory store',
          not (one.hub / 'memory' / 'proj' / COPY).exists()
          and 'tc_shared' not in (one.hub / 'memory' / 'proj' / 'MEMORY.md').read_text())

    before = copy_of(one), one.index()
    again = one.sync()
    check('second run changes nothing', (copy_of(one), one.index()) == before
          and not any(m.startswith('[SHARED') for m in again), again)

    one.save('gamma', 'added after the copies')
    one.sync()
    check('memory line and copy line both kept', '(gamma.md)' in one.index()
          and one.index().count(f'({COPY})') == 1, one.index())

    edit(one, 'first', 'edited on one')
    messages = one.sync()
    check('edit written back', b'edited on one' in source(one), messages)
    check('line endings kept', source(one) == b'# SEO\r\n\r\nedited on one\r\n', source(one))
    two.sync()
    check('edit reaches the other machine', 'edited on one' in copy_of(two), copy_of(two))

    (one.folder / COPY).unlink()
    messages = one.sync()
    check('deleted copy restored', copy_of(one) and has(messages, '[SHARED-RESTORED]'), messages)

    (one.hub / 'shared_resources' / 'seo.md').write_text('hub change\n', encoding='utf-8')
    edit(one, 'edited on one', 'copy change')
    messages = one.sync()
    kept = list((one.hub / 'memory' / '_conflicts' / 'proj').glob('*tc_shared_seo.md'))
    check('both edited: reported and older kept', has(messages, '[SHARED-CONFLICT]') and kept, messages)

    path = one.claude / 'rules' / sc.RULES_FILE
    path.write_text('by hand\n', encoding='utf-8')
    messages = one.sync()
    check('hand-edited rules file kept then replaced',
          'always' in rules(one) and has(messages, '[SHARED-CONFLICT]'), messages)

    catalog(one, ('seo', 'SEO', 'Archived 2026-01-02'), ('all', 'Always loaded', 'Archived 2026-01-02'))
    messages = one.sync()
    check('archived entry removes copy and line', copy_of(one) is None and COPY not in one.index(), messages)
    check('empty always-loaded set removes the file', rules(one) is None, messages)

    catalog(one, ('seo', 'SEO', ''))
    one.sync()
    (one.hub / 'shared_resources' / 'CATALOG.md').unlink()
    one.sync()
    check('missing catalog removes nothing', copy_of(one) is not None)


def entry(machine, text=None):
    path = machine.hub / 'shared_resources' / 'seo.md'
    if text is not None:
        path.write_text(text, encoding='utf-8')
    return path.read_text(encoding='utf-8')


LINES = 'one\n\ntwo\n\nthree\n'


def test_clashes(tmp):
    one, two = setup(tmp)
    entry(one, LINES)
    one.sync()
    two.sync()

    edit(one, 'one', 'ONE')
    one.sync()
    edit(two, 'three', 'THREE')
    messages = two.sync()
    check('copy edits on different lines both kept',
          entry(two) == 'ONE\n\ntwo\n\nTHREE\n' and has(messages, '[SHARED-MERGED]'), messages)
    one.sync()

    edit(one, 'two', 'two from one')
    one.sync()
    edit(two, 'two', 'two from two')
    messages = two.sync()
    saved = list((two.hub / 'memory' / '_conflicts' / 'proj').glob('*'))
    check('copy edit on the same line: pushed one stays, other saved',
          'two from one' in entry(two) and 'two from one' in copy_of(two)
          and saved and 'two from two' in saved[0].read_text()
          and any('reapply your change' in m for m in messages), messages)
    one.sync()

    entry(one, entry(one).replace('two from one', 'direct one'))
    one.sync()
    entry(two, entry(two).replace('two from one', 'direct two'))
    messages = two.sync()
    check('direct entry edit on the same line does not stop the sync',
          'direct one' in entry(two) and has(messages, '[SHARED-CONFLICT]')
          and not has(messages, '[PULL-BLOCKED]') and not has(messages, '[NOT-PUSHED]'), messages)
    one.sync()

    for machine, name in ((one, 'newa'), (two, 'newb')):
        (machine.hub / 'shared_resources' / f'{name}.md').write_text(name, encoding='utf-8')
        with open(machine.hub / 'shared_resources' / 'CATALOG.md', 'a', encoding='utf-8') as f:
            f.write(ROW.format(name, 'SEO', ''))
    one.sync()
    messages = two.sync()
    table = (two.hub / 'shared_resources' / 'CATALOG.md').read_text(encoding='utf-8')
    check('new resources on both machines keep both rows',
          'newa title' in table and 'newb title' in table and '<<<<' not in table
          and not has(messages, '[PULL-BLOCKED]'), (messages, table))


def test_open_merge(tmp):
    one, two = setup(tmp)
    one.sync()
    two.sync()
    git(one.hub, 'pull', '--no-rebase', '-q')
    for machine, text in ((one, 'mine one\n'), (two, 'mine two\n')):
        (machine.hub / 'work.txt').write_text(text)
        git(machine.hub, 'add', 'work.txt')
        git(machine.hub, 'commit', '-qm', text.strip())
    git(one.hub, 'push', '-q', 'origin', 'main')
    git(two.hub, 'pull', '--no-rebase', '-q')
    (two.hub / 'work.txt').write_text('resolved by hand\n')
    check('the test has a merge open', (two.hub / '.git' / 'MERGE_HEAD').exists())
    two.save('delta', 'saved during the merge')
    messages = two.sync()
    check('open merge is left alone',
          (two.hub / '.git' / 'MERGE_HEAD').exists()
          and (two.hub / 'work.txt').read_text() == 'resolved by hand\n'
          and has(messages, '[PULL-BLOCKED]'), messages)
    git(two.hub, 'add', 'work.txt')
    messages = two.sync()
    check('resolved but uncommitted merge is left alone',
          (two.hub / '.git' / 'MERGE_HEAD').exists() and has(messages, '[PULL-BLOCKED]'), messages)
    git(two.hub, 'commit', '-qm', 'merged')
    messages = two.sync()
    check('sync carries on afterwards', has(messages, '[TO HUB]', 'delta'), messages)


def test_disconnect(tmp):
    one, two = setup(tmp)
    project = Path(tmp) / 'proj'
    project.mkdir()
    one.folder = ms.memory_folder(project, one.claude)
    one.folder.mkdir(parents=True)
    one.save('alpha', 'own memory')
    one.sync()
    edit(one, 'first', 'edited just before')
    messages = ms.disconnect_project(one.hub, 'ONE', one.claude, 'proj', project)
    check('disconnect removes copy and index line',
          copy_of(one) is None and COPY not in one.index(), (messages, one.index()))
    check('disconnect keeps own memory and hub copy of it',
          one.read('alpha') and '(alpha.md)' in one.index()
          and (one.hub / 'memory' / 'proj' / 'alpha.md').is_file())
    check('last edit reaches the resource first', b'edited just before' in source(one), source(one))
    state = one.hub / 'memory' / '.state'
    check('sync records forgotten',
          not (state / 'proj.json').exists() and not (state / 'copies-proj.json').exists())
    one.delete('alpha')
    one.sync()
    check('connecting again restores, never deletes', one.read('alpha') and copy_of(one), one.index())


def test_disconnected_elsewhere(tmp):
    one, two = setup(tmp)
    registry = one.hub / 'consumers' / 'proj.md'
    registry.write_text(REGISTRY.replace('hosts:\n', 'hosts:\n  ONE:\n    path: x\n'
                                         '    registered: 2026-01-01\n'), encoding='utf-8')
    one.save('alpha', 'own memory')
    one.sync()
    ms.run_sync(one.hub, 'ONE', one.claude, {})
    check('a connected project keeps its copies', copy_of(one) is not None)
    registry.unlink()
    messages = ms.run_sync(one.hub, 'ONE', one.claude, {})
    check('disconnected elsewhere: copies removed here',
          copy_of(one) is None and COPY not in one.index() and one.read('alpha'), messages)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        test(tmp)
    for case in (test_clashes, test_open_merge, test_disconnect, test_disconnected_elsewhere):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            case(tmp)
    print(f'{len(t.FAILS)} failure(s)')
    sys.exit(1 if t.FAILS else 0)
