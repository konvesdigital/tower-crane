#!/usr/bin/env python3
"""Tests for scripts/sync_status.py, on temporary folders.
Run: <python_launcher> tests/memory_sync/test_sync_status.py  (exit 0 = all pass)."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

TOOLKIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOLKIT / 'scripts'))
import self_hooks  # noqa: E402
import sync_status  # noqa: E402
import user_hook  # noqa: E402

FAILED = []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  {detail}'))
    if not ok:
        FAILED.append(name)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding='utf-8')


def test_hub(tmp):
    toolkit, claude = tmp / 'hub' / 'toolkit', tmp / 'claude'
    for folder in ('hooks', 'templates/optins'):
        shutil.copytree(TOOLKIT / folder, toolkit / folder)
    config = {'python_launcher': sys.executable.replace('\\', '/'),
              'shared_root': toolkit.as_posix()}
    settings = toolkit.parent / '.claude' / 'settings.local.json'

    def status():
        return sync_status.hub(toolkit, config, claude)

    out = status()
    check('both hooks are reported when neither is there', len(out) == 2, out)
    optin = self_hooks._load_optin(sync_status.TOOL, toolkit / 'templates' / 'optins', config)
    save(settings, {'hooks': optin['hooks']})
    out = status()
    check('missing user-wide hook is reported', len(out) == 1 and 'not installed' in out[0], out)
    user_hook.install(toolkit, claude, config['python_launcher'])
    check('silent when both are installed', status() == [], status())

    partial = dict(optin['hooks'])
    del partial['FileChanged']
    save(settings, {'hooks': partial})
    out = status()
    check('partly installed hub hook is reported', len(out) == 1 and '--enable' in out[0], out)
    save(settings, {'hooks': optin['hooks']})

    (claude / user_hook.FOLDER / user_hook.WRAPPER).unlink()
    out = status()
    check('missing wrapper is reported', len(out) == 1 and 'incomplete' in out[0], out)
    check('silent when switched off', sync_status.hub(toolkit, {**config, 'memory_sync': False},
                                                      claude) == [])
    settings.write_text('{', encoding='utf-8')
    check('unreadable settings are reported', 'cannot be read' in ''.join(status()), status())


def main():
    for test in (test_hub,):
        with tempfile.TemporaryDirectory() as tmp:
            test(Path(tmp))
    print(f'{len(FAILED)} failure(s)')
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
