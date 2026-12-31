#!/usr/bin/env python3
"""
sync_status.py - what is wrong with this hub's two sync hooks, read-only. Used by
`readiness.py --hub`, so the hub's `resume` reports it. A set-up machine has both unless its
config.local.json says "memory_sync": false. A connected project's sync hook is an opted-in tool,
which check_tower_crane.py already checks.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config_lib  # noqa: E402
import memory_sync as ms  # noqa: E402
import self_hooks  # noqa: E402
import user_hook  # noqa: E402

TOOL = 'memory_sync_hook'


def _settings(path):
    """The settings dict, {} when there is no file. Raises ValueError when it cannot be read."""
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if data is None:
        return {}
    if not isinstance(data, dict) or not isinstance(data.get('hooks', {}), dict):
        raise ValueError('unexpected shape')
    return data


def hub(toolkit, config, claude=None):
    """A list of sentences about the hub's own sync hook and the user-wide "Always loaded" hook,
    empty when there is nothing to do."""
    if not ms.switched_on(config):
        return []
    toolkit = Path(toolkit)
    launcher = config_lib.launcher_hint()
    enable = f'{launcher} toolkit/scripts/self_hooks.py --enable {TOOL}'
    install = f'{launcher} toolkit/scripts/user_hook.py --install'
    out = []
    optin = self_hooks._load_optin(TOOL, toolkit / 'templates' / 'optins', config)
    try:
        settings = _settings(toolkit.parent / '.claude' / 'settings.local.json')
        if not self_hooks._hooks_on(optin, settings):
            out.append(f"the hub's memory sync hook is missing or out of date - run: {enable}")
    except (OSError, ValueError, AttributeError, TypeError):
        out.append(".claude\\settings.local.json cannot be read, so its hooks do not run - ask "
                   "Claude to fix it")

    claude = Path(claude or ms.claude_dir())
    try:
        found = user_hook.entries(user_hook._read(claude / 'settings.json'))
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        out.append(f'{claude / "settings.json"} cannot be read, so the "Always loaded" hook does '
                   'not run - ask Claude to fix it')
        return out
    if not found:
        out.append('the "Always loaded" hook is not installed, so projects not connected to the '
                   f'hub do not get those shared resources - run: {install}')
        return out
    expected = user_hook.command_for(toolkit, claude, config['python_launcher'])
    target = user_hook._target(found[0])
    here = toolkit / 'hooks' / user_hook.SCRIPT
    if target and target.is_file() and ms._norm(target) != ms._norm(here):
        return out  # another hub on this machine owns it
    wrapper = claude / user_hook.FOLDER / user_hook.WRAPPER
    if found != [expected] * len(user_hook.EVENTS) or not wrapper.is_file():
        out.append(f'the "Always loaded" hook is out of date or incomplete - run: {install}')
    return out
