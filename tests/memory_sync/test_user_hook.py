#!/usr/bin/env python3
"""Tests for hooks/always_loaded_hook.py and scripts/user_hook.py, on temporary folders.
Run: <python_launcher> tests/memory_sync/test_user_hook.py  (exit 0 = all pass)."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_shared_copy as s  # noqa: E402
import always_loaded_hook as eph  # noqa: E402
import user_hook as uh  # noqa: E402

t, check = s.t, s.check
TOOLKIT = Path(__file__).resolve().parents[2]


def test_hook(tmp):
    one, two = s.setup(tmp)
    elsewhere = str(Path(tmp) / 'somewhere')

    def run(machine, kind, session='a', cwd=elsewhere, **event):
        event.update(hook_event_name=kind, session_id=session, cwd=cwd)
        return eph.handle(event, machine.hub, machine.host, machine.claude)

    out = run(one, 'SessionStart', source='startup')
    check('session start writes the file and hands it over',
          'always' in (s.rules(one) or '')
          and 'always' in out['hookSpecificOutput']['additionalContext'], out)
    check('nothing said when current',
          run(one, 'SessionStart', source='startup') is None
          and run(one, 'UserPromptSubmit', prompt='hello') is None)

    (one.hub / 'shared_resources' / 'all.md').write_text('changed\n', encoding='utf-8')
    s.publish(one, 'change')
    two.sync(push=False)
    (one.hub / 'shared_resources' / 'all.md').write_text('changed again\n', encoding='utf-8')
    s.publish(one, 'change again')
    check('quick resume does not ask GitHub',
          run(two, 'UserPromptSubmit', 'b', prompt='quick resume') is None
          and 'again' not in s.rules(two))
    check('a later message does not either',
          run(two, 'UserPromptSubmit', 'b', prompt='hello') is None)
    out = run(two, 'UserPromptSubmit', 'b', prompt='resume')
    check('a later resume pulls and updates',
          'changed again' in s.rules(two) and 'updated' in out['systemMessage'], out)

    run(one, 'SessionStart', 'old', source='startup')
    run(one, 'UserPromptSubmit', 'old', prompt='hi')
    (one.hub / 'shared_resources' / 'all.md').write_text('third\n', encoding='utf-8')
    run(one, 'SessionStart', 'other', source='startup')
    out = run(one, 'UserPromptSubmit', 'old', prompt='next')
    check('an older session hears of another session\'s rewrite',
          out and 'third' in out['hookSpecificOutput']['additionalContext'], out)
    check('and only once', run(one, 'UserPromptSubmit', 'old', prompt='again') is None)
    (one.hub / 'shared_resources' / 'all.md').write_text('fourth\n', encoding='utf-8')
    run(one, 'SessionStart', 'other', source='startup')
    out = run(one, 'SessionStart', 'old', source='compact')
    check('compacting does not lose the news',
          out and 'fourth' in out['hookSpecificOutput']['additionalContext'], out)

    check('nothing happens in the hub',
          run(one, 'UserPromptSubmit', 'c', cwd=str(one.hub), prompt='hi') is None)

    s.catalog(one, ('seo', 'SEO', ''))
    out = run(one, 'SessionStart', 'd', source='startup')
    check('removal is announced', s.rules(one) is None
          and 'were removed' in out['systemMessage']
          and 'Disregard' in out['hookSpecificOutput']['additionalContext'], out)
    status = t.git(one.hub, 'status', '--porcelain', 'memory').stdout
    check('state is never committable', '.state' not in status, status)


def test_memory_hook(tmp):
    one, _ = s.setup(tmp)

    def run(kind, **event):
        event.update(hook_event_name=kind, session_id='h', cwd=str(one.hub))
        return eph.base.handle(event, one.hub, one.host, one.claude)

    def told(out, text):
        return (out is not None and '"Always loaded"' in out.get('systemMessage', '')
                and text in out['hookSpecificOutput']['additionalContext'])

    entry = one.hub / 'shared_resources' / 'all.md'
    check('hub: session start hands over a new file',
          told(run('SessionStart', source='startup'), 'always'))
    entry.write_text('new text\n', encoding='utf-8')
    check('hub: first message announces a change',
          told(run('UserPromptSubmit', prompt='hi'), 'new text'))
    entry.write_text('newer text\n', encoding='utf-8')
    one.sync()  # as another session or script would
    check('hub: a later message announces another writer\'s change',
          told(run('UserPromptSubmit', prompt='next'), 'newer text'))
    out = run('UserPromptSubmit', prompt='again')
    check('hub: only once', 'Always loaded' not in (out or {}).get('systemMessage', ''), out)


def test_own_changes(tmp):
    one, _ = s.setup(tmp)
    proj = Path(tmp) / 'proj'
    proj.mkdir()
    reg = one.hub / 'consumers' / 'proj.md'
    reg.write_text(s.REGISTRY.replace('hosts:\n', f'hosts:\n  ONE:\n    path: {proj.as_posix()}\n'
                                      '    registered: 2026-01-01\n'), encoding='utf-8')
    s.publish(one, 'register')
    folder = eph.ms.memory_folder(proj, one.claude)

    def run(session, kind, **event):
        event.update(hook_event_name=kind, session_id=session, cwd=str(proj))
        return (eph.base.handle(event, one.hub, one.host, one.claude) or {}).get('systemMessage', '')

    def wrote(session, path, **tool_input):
        tool_input['file_path'] = str(path)
        run(session, 'PostToolUse', tool_input=tool_input, tool_response={'type': 'update'})
        run(session, 'FileChanged', event='change', file_path=str(path))

    def start(session):
        return run(session, 'SessionStart', source='startup') + run(session, 'UserPromptSubmit', prompt='hi')

    start('s1')
    copy = folder / s.COPY
    copy.write_text(copy.read_text(encoding='utf-8').replace('first', 'mine'), encoding='utf-8')
    wrote('s1', copy)
    check('own copy edit is not reported later', 'Updated shared resources' not in start('s2'))

    res = one.hub / 'shared_resources'
    (res / 'new.md').write_text('new entry\n', encoding='utf-8')
    wrote('s2', res / 'new.md')
    with open(res / 'CATALOG.md', 'a', encoding='utf-8') as f:
        f.write(s.ROW.format('new', 'SEO', ''))
    wrote('s2', res / 'CATALOG.md', new_string=s.ROW.format('new', 'SEO', ''))
    check('own new resource is not reported later', 'New shared resources' not in start('s3'))

    (res / 'new.md').write_text('changed by someone else\n', encoding='utf-8')
    s.publish(one, 'other change')
    check('a later change by someone else is', 'new title' in start('s4'))

    run('s4', 'UserPromptSubmit', prompt='next')
    (res / 'all.md').write_text('my change\n', encoding='utf-8')
    wrote('s4', res / 'all.md')
    check('own "Always loaded" edit is not reported to its session',
          'Always loaded' not in run('s4', 'UserPromptSubmit', prompt='next'))
    check('another session is told, by name', 'Edited: all title.' in run('s1', 'UserPromptSubmit', prompt='next'))

    s.catalog(one, ('seo', 'SEO', ''), ('new', 'SEO', ''))
    wrote('s4', res / 'CATALOG.md', old_string=s.ROW.format('all', 'Always loaded', ''), new_string='')
    check('own removal is not reported to its session',
          'Always loaded' not in run('s4', 'UserPromptSubmit', prompt='next'))
    out = run('s1', 'UserPromptSubmit', prompt='next')
    check('another session is told of the removal',
          'were removed. No longer apply:' in out, out)


def test_install(tmp):
    claude = Path(tmp) / 'claude'
    claude.mkdir()
    settings = claude / 'settings.json'
    mine = {'model': 'x', 'hooks': {'SessionStart': [
        {'hooks': [{'type': 'command', 'command': 'mine'}]}]}}
    settings.write_text(json.dumps(mine), encoding='utf-8')

    def read():
        return json.loads(settings.read_text(encoding='utf-8'))

    uh.install(TOOLKIT, claude, sys.executable)
    check('both events added', len(uh.entries(read())) == 2, read())
    check('other settings kept', read()['model'] == 'x'
          and read()['hooks']['SessionStart'][0] == mine['hooks']['SessionStart'][0])
    before = settings.read_bytes()
    uh.install(TOOLKIT, claude, sys.executable)
    check('installing twice changes nothing', settings.read_bytes() == before)
    check('nothing to refresh', uh.refresh(TOOLKIT, claude, sys.executable) is None)
    check('new launcher refreshed', uh.refresh(TOOLKIT, claude, 'python9')
          and all(c.startswith('python9 ') for c in uh.entries(read())), read())

    wrapper = claude / uh.FOLDER / uh.WRAPPER
    gone = subprocess.run([sys.executable, str(wrapper), str(Path(tmp) / 'gone.py')],
                          input='{}', capture_output=True, text=True)
    check('a missing hub script blocks nothing', gone.returncode == 0 and not gone.stdout,
          (gone.returncode, gone.stderr))
    target = Path(tmp) / 'there.py'
    target.write_text('import sys\nprint(sys.stdin.read())\n', encoding='utf-8')
    ran = subprocess.run([sys.executable, str(wrapper), str(target)], input='payload',
                         capture_output=True, text=True)
    check('a present script runs with the input', ran.stdout.strip() == 'payload', ran.stderr)

    uh.remove(TOOLKIT, claude)
    check('removal restores the settings', read() == mine, read())
    check('wrapper stays for sessions still open', wrapper.is_file())

    settings.write_text('{ not json', encoding='utf-8')
    try:
        uh.install(TOOLKIT, claude, sys.executable)
        refused = False
    except ValueError:
        refused = True
    check('invalid settings are not touched',
          refused and settings.read_text(encoding='utf-8') == '{ not json')


if __name__ == '__main__':
    for case in (test_hook, test_memory_hook, test_own_changes, test_install):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            case(tmp)
    print(f'{len(t.FAILS)} failure(s)')
    sys.exit(1 if t.FAILS else 0)
