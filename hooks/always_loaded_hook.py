#!/usr/bin/env python3
"""
always_loaded_hook.py - keeps the "Always loaded" shared-resources file current in sessions that
memory_sync_hook.py does not cover: any folder that is neither the hub nor a connected project.
Installed in the user-wide settings.json by scripts\\user_hook.py, for two events:

  SessionStart      rewrite the file from what is on this machine (no network)
  UserPromptSubmit  first message, and any message that is just `resume`: pull the hub, then
                    rewrite. Skipped when the first message is `quick resume`. Other messages
                    only compare the file with what this session was given, without the network.

It says nothing when this session has the current file. Otherwise Claude is also handed it, since
it may have loaded an older one. A hook must not get in the way of work, so every failure is
reported as a message and the exit code is always 0. A machine whose config.local.json says
"memory_sync": false does nothing here.
"""

import contextlib
import io
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import config_lib  # noqa: E402
import memory_sync as ms  # noqa: E402
import memory_sync_hook as base  # noqa: E402
import shared_copy  # noqa: E402


def refresh(hub_root, claude, pull):
    """Messages from bringing the file up to date."""
    store = Path(hub_root) / ms.STORE
    if ms.git_busy(hub_root):
        return [ms.git_busy(hub_root)]
    with ms.lock(store):
        messages = ms.pull_hub(hub_root) if pull else []
        ms.prepare_store(store)  # the record of what was written must never be committed
        messages += shared_copy.write_rules(hub_root, claude)
    return messages


def handle(event, hub_root, host, claude):
    """The hook's JSON output for one event, or None for no output."""
    kind = event.get('hook_event_name')
    if kind not in ('SessionStart', 'UserPromptSubmit'):
        return None
    here = base.session_project(hub_root, host, event.get('cwd') or os.getcwd())
    if here and not ms.excluded(hub_root, here[0]):
        return None
    session = event.get('session_id')
    before = base.rules_text(claude)
    start, messages = False, []
    if kind == 'SessionStart':
        start = event.get('source') != 'compact'
        # A reopened or cleared session gets a first message again; compacting does not.
        if start and session:
            base.marker_file(hub_root, session).unlink(missing_ok=True)
        messages = refresh(hub_root, claude, pull=False)
    else:
        first = base.first_message(hub_root, session)
        if first and base.is_quick_resume(event.get('prompt')):
            return None
        if first or base.said(event.get('prompt')) == 'resume':  # others only compare
            messages = refresh(hub_root, claude, pull=True)
    if messages:
        base.log(hub_root, f'always-loaded {kind} {" | ".join(messages)}')

    lines, context = base.rules_news(hub_root, claude, session, before, start)
    notices = [m for m in messages if m.startswith(base.NOTICE_TAGS)]
    if any(m.startswith('[OFFLINE]') for m in notices):
        notices.append('GitHub was not checked. Type `resume` to try again.')
    elif any(m.startswith('[PULL-BLOCKED]') for m in notices):
        notices.append("Ask Claude in a hub session to check the hub's git state.")
    context = '\n\n'.join(filter(None, [context, base.to_redo(notices)]))
    return base.reply(kind, lines + notices, context)


def main():
    # A stalled connection gives up instead of holding the session.
    os.environ.setdefault('GIT_HTTP_LOW_SPEED_LIMIT', '1000')
    os.environ.setdefault('GIT_HTTP_LOW_SPEED_TIME', '10')
    toolkit = Path(__file__).resolve().parent.parent
    if not (toolkit / 'config.local.json').is_file():  # not set up, or uninstalled
        return 0
    try:
        event = json.loads(sys.stdin.buffer.read().decode('utf-8', errors='replace'))
        # stdout carries the hook's JSON; a notice printed by shared code would spoil it.
        with contextlib.redirect_stdout(io.StringIO()):
            config = config_lib.get_shared_config(toolkit)
            if ms.switched_on(config):
                out = handle(event, toolkit.parent, config['host_id'], ms.claude_dir())
            else:
                out = base.off_notice(ms.turn_off(toolkit.parent, ms.claude_dir()))
    except Exception as e:  # noqa: BLE001 - report, never block
        out = {'systemMessage': f'Tower Crane shared resources failed: {type(e).__name__}: {e}.{ms.LOOK}'}
    if out:
        print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
