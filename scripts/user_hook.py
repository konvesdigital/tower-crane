#!/usr/bin/env python3
"""
user_hook.py - adds, refreshes and removes this hub's entry in the user-wide Claude Code
settings.json (~/.claude/settings.json): hooks\\always_loaded_hook.py, run through a copy of
hooks\\_run_if_present.py kept beside that file. Other settings are left as they are; a
settings.json that is not valid JSON is not touched.

  <python_launcher> scripts\\user_hook.py --install | --remove

`--install` is run by setup_machine; `uninstall` removes; `relocate` refreshes an existing entry.
"""

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config_lib  # noqa: E402
import memory_sync as ms  # noqa: E402

SCRIPT = 'always_loaded_hook.py'
WRAPPER = '_run_if_present.py'
FOLDER = 'tower_crane'
EVENTS = ('SessionStart', 'UserPromptSubmit')
TIMEOUT = 60


def command_for(toolkit, claude, launcher):
    wrapper = (Path(claude) / FOLDER / WRAPPER).as_posix()
    script = (Path(toolkit) / 'hooks' / SCRIPT).as_posix()
    return config_lib.expand_optin_command(f'{{{{PYTHON_LAUNCHER}}}} "{wrapper}" "{script}"',
                                           {'python_launcher': launcher})


def _ours(hook):
    command = hook.get('command', '') if isinstance(hook, dict) else ''
    return WRAPPER in command and SCRIPT in command


def _target(command):
    m = re.search(rf'"([^"]*/{re.escape(SCRIPT)})"', command)
    return Path(m.group(1)) if m else None


def _read(path):
    if not path.is_file():
        return {}
    settings = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(settings, dict) or not isinstance(settings.get('hooks', {}), dict):
        raise ValueError(f'{path} does not have the expected shape')
    return settings


def _write(path, settings):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tc_tmp')
    temp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    temp.replace(path)


def entries(settings):
    """The commands of this hook now in `settings`."""
    return [h['command'] for groups in settings.get('hooks', {}).values() for g in groups
            for h in g.get('hooks', []) if _ours(h)]


def _without(settings):
    hooks = settings.get('hooks', {})
    for event in list(hooks):
        groups = []
        for group in hooks[event]:
            kept = [h for h in group.get('hooks', []) if not _ours(h)]
            if len(kept) == len(group.get('hooks', [])):
                groups.append(group)
            elif kept:
                groups.append({**group, 'hooks': kept})
        if groups:
            hooks[event] = groups
        elif hooks[event]:
            del hooks[event]
    if 'hooks' in settings and not hooks:
        del settings['hooks']
    return settings


def install(toolkit, claude, launcher):
    """Returns a message."""
    toolkit, claude = Path(toolkit), Path(claude)
    path = claude / 'settings.json'
    settings = _read(path)
    wrapper = claude / FOLDER / WRAPPER
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(toolkit / 'hooks' / WRAPPER, wrapper)
    command = command_for(toolkit, claude, launcher)
    if entries(settings) == [command] * len(EVENTS):
        return f'[OK] {path}: the "Always loaded" hook is already there'
    _without(settings)
    hooks = settings.setdefault('hooks', {})
    for event in EVENTS:
        hooks.setdefault(event, []).append(
            {'hooks': [{'type': 'command', 'command': command, 'timeout': TIMEOUT}]})
    _write(path, settings)
    return f'[ADDED] {path}: the "Always loaded" hook'


def refresh(toolkit, claude, launcher, dry_run=False):
    """After a hub move or a new launcher: rewrite an existing entry. Returns a message or None.
    An entry pointing at another hub that is still there is left alone."""
    path = Path(claude) / 'settings.json'
    found = entries(_read(path))
    if not found or found == [command_for(toolkit, claude, launcher)] * len(EVENTS):
        return None
    target = _target(found[0])
    here = Path(toolkit) / 'hooks' / SCRIPT
    if target and target.is_file() and ms._norm(target) != ms._norm(here):
        return None
    if dry_run:
        return f'[WOULD-UPDATE] {path}: the "Always loaded" hook'
    install(toolkit, claude, launcher)
    return f'[UPDATED] {path}: the "Always loaded" hook'


def remove(toolkit, claude):
    """Take out this hub's entry. The wrapper stays: a session already open may still hold the
    hook, and a missing script would block its prompts. Returns a message or None."""
    path = Path(claude) / 'settings.json'
    settings = _read(path)
    found = entries(settings)
    here = Path(toolkit) / 'hooks' / SCRIPT
    for command in found:
        target = _target(command)
        if target and target.is_file() and ms._norm(target) != ms._norm(here):
            return f'[KEPT] {path}: its "Always loaded" hook belongs to another hub'
    if not found:
        return None
    _write(path, _without(settings))
    wrapper = Path(claude) / FOLDER / WRAPPER
    return (f'[REMOVED] {path}: the "Always loaded" hook. {wrapper} is left for sessions still '
            'open; delete it once they are closed.')


def main():
    ap = argparse.ArgumentParser()
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument('--install', action='store_true')
    group.add_argument('--remove', action='store_true')
    args = ap.parse_args()
    toolkit = Path(__file__).resolve().parent.parent
    try:
        if args.install:
            config = config_lib.get_shared_config(toolkit)
            print(install(toolkit, ms.claude_dir(), config['python_launcher']))
        else:
            print(remove(toolkit, ms.claude_dir()) or '[OK] no "every project" hook to remove')
    except (OSError, ValueError, KeyError, RuntimeError) as e:
        print(f'[FAILED] {e}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
