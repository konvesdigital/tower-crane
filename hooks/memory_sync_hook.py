#!/usr/bin/env python3
"""
memory_sync_hook.py - runs scripts\\memory_sync.py from Claude Code hooks, for the session's own
project only. One script for four events:

  SessionStart      sync with what is on this machine (no network), name the memory folder for
                    FileChanged to watch, show waiting notices
  UserPromptSubmit  first message, and any message that is just `resume`: pull and push, say what
                    was sent and received, and give Claude what arrived. Skipped when the first
                    message is `quick resume`, which says this machine is current. Later messages
                    only confirm what has been sent since, without the network
  FileChanged       sync and push; prints nothing (Claude Code does not keep such a message)
  PostToolUse       (Write|Edit) say that a memory was saved or updated, and offer to share a new\n                    one; (mcp__memory__*) notice cloud memory

Anything a FileChanged sync needs to say is kept in memory\\.state\\ and shown by a later
event. A session in a folder that is not a connected project does nothing. A hook must not get
in the way of work, so every failure is reported as a message and the exit code is always 0.
A machine whose config.local.json says "memory_sync": false does nothing here.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import config_lib  # noqa: E402
import memory_sync as ms  # noqa: E402
import registry_lib  # noqa: E402
import shared_copy  # noqa: E402
import shared_resource_news as resources  # noqa: E402

# Messages the user should see; the rest describe ordinary copying.
NOTICE_TAGS = ('[CONFLICT]', '[KEPT]', '[HELD]', '[NOT-PUSHED]', '[PULL-BLOCKED]', '[OFFLINE]',
               '[INDEX-FULL]', '[DUPLICATE]', '[FAILED]', '[SHARED-CONFLICT]',
               '[SHARED-RESTORED]', '[ESSENTIAL-MISSING]')
CARRIED = re.compile(r'\[(TO HUB|FROM HUB|DELETED|REMOVED)\] [^/]+/(\S+?)\.md')
# A project's first shared resources. Often copied at session start, so it waits like the above.
ARRIVED = re.compile(r'\[SHARED-ARRIVED\] [^:]+: (.+)')
TRANSIENT_TAGS = ('[NOT-PUSHED]', '[PULL-BLOCKED]', '[OFFLINE]')
INSTRUCTION = '''Create and update memory files with the Write and Edit tools. Also:
- One idea per note. When something to remember covers several, suggest splitting it.
- Quote the user's own words; label anything you add as yours.
- Update a note or shared resource instead of adding a near copy; fix or delete what is wrong. Only
  the user changes what they told you; correct your own inferences from a newer direct check and say
  what changed. Do not check entries online unless asked or the entry says to.
- A difference true for this project alone is this project's memory, not a change to a shared one.
- To share a note, see or change what this project receives, or if your memory seems to be kept in
  the Claude account instead of files, read {guide} first.'''
SHARE = '''Tower Crane showed the user an offer to share the note `{note}` with other projects. If
they say "share it", or had already said which other projects need it: run
`{python} "{script}" targets --project {slug}`, ask which (unless already said), then
`{python} "{script}" share --project {slug} --note {note} --to "<always, or a category>"`. Before
sharing, reword anything true of this project alone so it holds everywhere it will reach, keeping
the user's words quoted, and show the change. Otherwise leave it as a memory and do not bring it up.'''
LOG_LIMIT = 100 * 1024
RULES_ENTRY = re.compile(r'^<!-- .*shared_resources[\\/]([^\\/\n]+\.md) -->$', re.M)
CONTEXT_LIMIT = 8000  # characters of arrived notes handed to Claude
MARKER_DAYS = 7


CLOUD_NOTICE = ('Tower Crane: this folder\'s memory is in your Claude account (cloud memory). Tower '
                'Crane does not sync it or keep a copy. Ask what you gain and lose, or turn it off '
                'in /memory.')


def session_project(hub_root, host, cwd):
    """The slug of the connected project this session is in, or None. A folder inside a project's
    repository counts; a repository nested in it does not."""
    here = ms._norm(ms.repo_root(cwd))
    for slug, path in ms.connected_projects(hub_root, host).items():
        if ms._norm(ms.repo_root(path)) == here:
            return slug, path
    return None


def inside(path, folder):
    """`path` relative to `folder`, or None when it is not under it."""
    try:
        rel = os.path.relpath(ms._norm(path), ms._norm(folder))
    except ValueError:  # another drive
        return None
    return None if rel == '.' or rel.startswith('..') else Path(path).name


def state_file(hub_root, name):
    return Path(hub_root) / ms.STORE / '.state' / name


def log(hub_root, text):
    path = state_file(hub_root, 'hook.log')
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.stat().st_size > LOG_LIMIT:
        path.unlink()
    with open(path, 'a', encoding='utf-8', errors='replace') as f:
        f.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {text}\n')


def keep_notices(hub_root, slug, lines):
    if lines:
        path = state_file(hub_root, f'notices-{slug}.txt')
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a', encoding='utf-8', errors='replace') as f:
            f.write(''.join(line + '\n' for line in lines))


def take_notices(hub_root, slug):
    path = state_file(hub_root, f'notices-{slug}.txt')
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        path.unlink()
    except OSError:
        return []
    return list(dict.fromkeys(lines))


def marker_file(hub_root, session):
    return state_file(hub_root, f'session-{re.sub(r"[^A-Za-z0-9-]", "", session)}')


def first_message(hub_root, session):
    """True once per opening of a session."""
    if not session:
        return True
    state = state_file(hub_root, '')
    state.mkdir(parents=True, exist_ok=True)
    for old in [*state.glob('session-*'), *state.glob('rules-*')]:
        if time.time() - old.stat().st_mtime > MARKER_DAYS * 86400:
            old.unlink(missing_ok=True)
    marker = marker_file(hub_root, session)
    if marker.exists():
        return False
    marker.touch()
    return True


def rules_text(claude):
    path = Path(claude) / 'rules' / shared_copy.RULES_FILE
    return ms.read_text(path) if path.is_file() else ''


def digest(text):
    text = text.replace('\r\n', '\n').strip()
    return hashlib.sha256(text.encode('utf-8', errors='surrogateescape')).hexdigest()


def rules_parts(text):
    """{entry file name: digest of its text} for each entry in an "Always loaded" file."""
    pieces = RULES_ENTRY.split(text)
    return {name: digest(body) for name, body in zip(pieces[1::2], pieces[2::2])}


def session_file(hub_root, kind, session):
    return state_file(hub_root, f'{kind}-{re.sub(r"[^A-Za-z0-9-]", "", session)}')


def read_record(path):
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def write_record(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding='utf-8')


def titles(hub_root):
    """{entry file name: title}, archived ones included."""
    path = Path(hub_root) / shared_copy.CATALOG
    found = {}
    for line in ms.read_text(path).splitlines() if path.is_file() else []:
        cells = [x.strip() for x in line.strip().strip('|').split('|')]
        if line.startswith('|') and len(cells) == 8:
            found[cells[2].strip('`')] = cells[0]
    return found


def rules_news(hub_root, claude, session, before, start=False):
    """(lines for the user, text for Claude) when the "Always loaded" file is not what this session
    was last given, apart from changes this session made itself. `before` is what the file held
    when this event began: what a starting session may have loaded."""
    text = rules_text(claude)
    now, seen, own = rules_parts(text), rules_parts(before), {}
    if session:
        record = session_file(hub_root, 'rules', session)
        kept = None if start else read_record(record)
        seen = seen if kept is None else kept
        write_record(record, now)
        own = read_record(session_file(hub_root, 'rules-own', session)) or {}
    changed = [f for f in sorted(set(seen) | set(now))
               if seen.get(f) != now.get(f) and not (f in own and own[f] == now.get(f))]
    if not changed:
        return [], ''
    known = titles(hub_root)
    groups = (('Newly added', [f for f in changed if f not in seen]),
              ('Edited', [f for f in changed if f in seen and f in now]),
              ('No longer apply', [f for f in changed if f not in now]))
    detail = ' '.join(f'{label}: {", ".join(known.get(f, Path(f).stem) for f in files)}.'
                      for label, files in groups if files)
    line = (f'"Always loaded" shared resources were updated. {detail}' if now
            else f'"Always loaded" shared resources were removed. {detail}')
    path = Path(claude) / 'rules' / shared_copy.RULES_FILE
    if not now:
        context = ('No shared resources are "Always loaded" any more. Disregard any you loaded '
                   f'from {path}.')
    else:
        context = (f'{path} changed after you may have loaded it. This replaces what you loaded:\n'
                   + text)
        if len(context) > CONTEXT_LIMIT:
            context = (f'{path} changed after you may have loaded it. Read it again before relying '
                       'on it.')
    return [line], context


def note_own(hub_root, slug, session, target, tool_input, folder):
    """Remember what this session wrote to a shared resource, so it is not reported back to it.
    `target` is a resource file in the hub or a copy of one. Edits made by shell commands are not
    seen here and are reported like anyone's."""
    name = Path(target).name
    try:
        body = ms.read_text(target)
    except OSError:
        return
    if inside(target, folder):
        name, body = name[len(shared_copy.PREFIX):], shared_copy.body_of(body)
    mine, loaded = {}, {}
    if name == 'CATALOG.md':  # which entries did this edit add to or take out of "Always loaded"?
        wording = ' '.join(str(tool_input.get(k) or '') for k in ('content', 'old_string', 'new_string'))
        for entry, (_, category, _) in (shared_copy.entries(hub_root) or {}).items():
            if entry in wording and category.casefold() == shared_copy.ALWAYS:
                mine[entry] = digest(ms.read_text(Path(hub_root) / ms.RESOURCES / entry))
        if session:
            was = read_record(session_file(hub_root, 'rules', session)) or {}
            now = shared_copy.entries(hub_root) or {}
            for entry in was:
                if entry in wording and now.get(entry, ('', '', ''))[1].casefold() != shared_copy.ALWAYS:
                    mine[entry] = None
    else:
        mine[name] = loaded[name] = digest(body)
    if session and mine:
        path = session_file(hub_root, 'rules-own', session)
        write_record(path, {**(read_record(path) or {}), **mine})
    if loaded:
        path = state_file(hub_root, f'own-{slug}.json')
        write_record(path, {**(read_record(path) or {}), **loaded})


def said(prompt):
    return ' '.join(re.findall(r'[a-z]+', (prompt or '').lower()))


def is_quick_resume(prompt):
    return said(prompt).startswith('quick resume')


def arrived(folder, slug, messages):
    """What to tell Claude about notes another machine changed, or ''. Its memory index was loaded
    before they arrived."""
    parts = []
    for message in messages:
        m = re.match(rf'\[(FROM HUB|REMOVED)\] {re.escape(slug)}/(\S+\.md)', message)
        if not m or m.group(2) == ms.INDEX:
            continue
        path = Path(folder) / m.group(2)
        if path.is_file():
            parts.append(f'--- {path}\n{ms.strip_stamp(ms.read_text(path))}')
        else:
            parts.append(f'--- {path}\nThis memory was deleted.')
    if not parts:
        return ''
    text = ('These memories changed on another machine after your memory index was loaded. They '
            'replace what you loaded:\n' + '\n'.join(parts))
    if len(text) > CONTEXT_LIMIT:
        text = ('Memories changed on another machine after your memory index was loaded. Read '
                'these again before relying on them:\n'
                + '\n'.join(p.split('\n', 1)[0][4:] for p in parts))
    return text


def arrival_note(folder):
    """What to tell Claude about a project's first shared resources: its memory index may have been
    loaded before their lines were written."""
    index = Path(folder) / ms.INDEX
    if not index.is_file():
        return ''
    lines = [line for key, line in ms.index_items(ms.read_text(index))
             if key[0] == 'entry' and shared_copy.is_copy(key[1])]
    if not lines:
        return ''
    text = ("These shared resources were just added to this project's memory. Your memory index "
            f'may have been loaded before they were. Files are in {folder}:\n' + '\n'.join(lines))
    if len(text) > CONTEXT_LIMIT:
        text = ("Shared resources were just added to this project's memory. Your memory index may "
                f'have been loaded before they were. Read {index} again to see them.')
    return text


def record_carried(hub_root, slug, messages):
    """Keep what a sync moved until it has been reported."""
    lines = [m for m in messages
             if ARRIVED.match(m) or (CARRIED.match(m) and f'/{ms.INDEX}' not in m)]
    if lines:
        path = state_file(hub_root, f'carried-{slug}.txt')
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a', encoding='utf-8', errors='replace') as f:
            f.write(''.join(line + '\n' for line in lines))


def report_carried(hub_root, slug):
    """(lines for the user, the received messages, whether first shared resources are among
    them). What has not reached origin yet stays on record and is not reported as sent."""
    path = state_file(hub_root, f'carried-{slug}.txt')
    try:
        kept = list(dict.fromkeys(path.read_text(encoding='utf-8', errors='replace').splitlines()))
    except OSError:
        return [], [], False
    sent, received, waiting, lines = {}, {}, [], []
    on_origin = (ms.git_publish.has_origin(hub_root)
                 and not ms.something_to_send(hub_root))
    for line in kept:
        first = ARRIVED.match(line)
        if first:
            lines.append(first.group(1))
            continue
        tag, name = CARRIED.match(line).groups()
        if tag in ('FROM HUB', 'REMOVED'):
            received[line] = name if tag == 'FROM HUB' else f'{name} (deleted)'
        elif on_origin:
            sent[line] = name if tag == 'TO HUB' else f'{name} (deletion)'
        else:
            waiting.append(line)
    path.unlink()
    record_carried(hub_root, slug, waiting)
    first_arrival = bool(lines)
    if received:
        lines.append('Received memories from your other machines: '
                     + ', '.join(dict.fromkeys(received.values())))
    if sent:
        lines.append('Sent to GitHub: ' + ', '.join(dict.fromkeys(sent.values())))
    return lines, list(received), first_arrival


def seen_file(hub_root, slug):
    return state_file(hub_root, f'seen-{slug}')


def mark_seen(hub_root, slug):
    path = seen_file(hub_root, slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(resources.head(hub_root), encoding='utf-8')


def resource_news(hub_root, slug, project):
    """(lines for the user, text for Claude) about shared resources changed since this project
    last heard."""
    try:
        since = seen_file(hub_root, slug).read_text(encoding='utf-8').strip()
    except OSError:
        since = ''
    registry = Path(hub_root) / 'consumers' / f'{slug}.md'
    consumer = registry_lib.parse_registry(registry) if registry.is_file() else None
    followed = [c['name'] for c in consumer['private_categories']] if consumer else []
    found = resources.news(hub_root, project, followed, since)
    mark_seen(hub_root, slug)
    labels = {'updated': 'Updated shared resources in use here',
              'added': 'New shared resources, ready to use here'}
    own = read_record(state_file(hub_root, f'own-{slug}.json')) or {}

    def mine(file):
        path = Path(hub_root) / ms.RESOURCES / file
        return file in own and path.is_file() and own[file] == digest(ms.read_text(path))

    # nothing about ones not used here, or about this project's own writing
    found = [item for item in found if item[2] in labels and not mine(item[1])]
    lines = [f'{label}: ' + ', '.join(n for n, _, w in found if w == what)
             for what, label in labels.items() if any(w == what for _, _, w in found)]
    if not lines:
        return [], ''
    context = ('Shared resources changed in the hub since this project last checked:\n'
               + '\n'.join(f'- {n} (shared_resources/{f}): {w}' for n, f, w in found))
    return lines, context


def sync(hub_root, host, claude, slug, folder, label, **network):
    started = time.time()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        messages = ms.run_sync(hub_root, host, claude, {slug: folder}, **network)
    except Exception as e:  # noqa: BLE001 - the session still needs its watch list
        messages = [f'[FAILED] {slug}: {type(e).__name__}: {e}.{ms.LOOK}']
    log(hub_root, f'{label} {slug} {time.time() - started:.1f}s {" | ".join(messages)}')
    record_carried(hub_root, slug, messages)
    return messages


def gap_offer(hub_root, host, slug):
    """(lines for the user, text for Claude) about followed tools or folders this machine has no
    path for. Said at each session's first message until the path is added or ignored."""
    gaps = shared_copy.host_gaps(hub_root, slug, host)
    if not gaps:
        return [], ''
    script = (Path(__file__).resolve().parent.parent / 'scripts' / 'sharing.py').as_posix()
    run = f'"{Path(sys.executable).as_posix()}" "{script}"'
    context = (f'This machine is {host}. These shared resources name something it has no path for:\n'
               + '\n'.join(f'- {t} ({f}; listed for {", ".join(h)})' for f, t, h in gaps)
               + '\nDo not search for a copy. Offer the user three choices: connect it (ask for the '
               f'path on this machine, then `{run} host <file> --path "<path>"`), ignore it here '
               f'(`{run} ignore <file> --project {slug}`), or decide later.')
    return ['Not set up on this machine: ' + ', '.join(t for _, t, _ in gaps)
            + ' (ask Claude to connect or ignore it)'], context


def to_redo(lines):
    """Context asking Claude to act on shared-resource edits that could not be merged."""
    found = [line for line in lines if line.startswith('[SHARED-CONFLICT]')]
    return 'Tower Crane needs you to act on this:\n' + '\n'.join(found) if found else ''


def reply(kind, lines, context):
    out = {}
    if lines:
        out['systemMessage'] = 'Tower Crane:\n' + '\n'.join(lines)
    if context:
        out['hookSpecificOutput'] = dict(hookEventName=kind, additionalContext=context)
    return out or None


def handle(event, hub_root, host, claude):
    """The hook's JSON output for one event, or None for no output."""
    kind = event.get('hook_event_name')
    found = session_project(hub_root, host, event.get('cwd') or os.getcwd())
    if not found:
        return None
    slug, project = found
    folder = ms.memory_folder(project, claude)
    if ms.excluded(hub_root, slug):  # off for this project: take back what was added, once
        if kind == 'SessionStart' and ms.has_synced(hub_root, slug):
            sync(hub_root, host, claude, slug, folder, f'{kind} off', pull=False, push=False)
        return None

    if kind == 'PostToolUse' and str(event.get('tool_name', '')).startswith('mcp__memory__'):
        record = state_file(hub_root, f'cloud-{slug}')
        if record.is_file():
            return None
        record.parent.mkdir(parents=True, exist_ok=True)
        record.touch()
        return {'systemMessage': CLOUD_NOTICE, 'hookSpecificOutput': dict(
            hookEventName=kind, additionalContext=CLOUD_NOTICE + ' Offer the user the comparison '
            'in Tower Crane\'s templates/sharing.md, "Cloud memory".')}

    if kind == 'PostToolUse':
        target = (event.get('tool_input') or {}).get('file_path') or ''
        name = inside(target, folder)
        copy = bool(name) and shared_copy.is_copy(name)
        if target and (copy or inside(target, Path(hub_root) / ms.RESOURCES)):
            note_own(hub_root, slug, event.get('session_id'), target, event.get('tool_input') or {},
                     folder)
        if not name or name == ms.INDEX or not name.endswith('.md'):
            return None
        response = event.get('tool_response')
        new = isinstance(response, dict) and response.get('type') == 'create'
        if shared_copy.is_copy(name):
            entry = name[len(shared_copy.PREFIX):]
            lines = [f'Shared resource updated: {titles(hub_root).get(entry, entry[:-3])} (every '
                     'project subscribing to it gets this)']
        else:
            lines = [f'Memory {"saved" if new else "updated"}: {name[:-3]}']
        context = []
        if new and not shared_copy.is_copy(name):
            lines[0] += ' (say "share it" if other projects should have it too)'
            toolkit = Path(__file__).resolve().parent.parent
            context.append(SHARE.format(note=name[:-3], slug=slug,
                                        python=f'"{Path(sys.executable).as_posix()}"',
                                        script=(toolkit / 'scripts' / 'sharing.py').as_posix()))
        waiting = take_notices(hub_root, slug)
        out = {'systemMessage': '\n'.join(lines + waiting)}
        if to_redo(waiting):
            context.append(to_redo(waiting))
        if context:
            out['hookSpecificOutput'] = dict(hookEventName=kind,
                                             additionalContext='\n\n'.join(context))
        return out

    if kind == 'UserPromptSubmit':
        session = event.get('session_id')
        before = rules_text(claude)
        first = first_message(hub_root, session)
        if not first and said(event.get('prompt')) != 'resume':  # `resume` always syncs
            lines, received, new_here = report_carried(hub_root, slug)
            lines += take_notices(hub_root, slug)
            rule_lines, rule_context = rules_news(hub_root, claude, session, before)
            context = '\n\n'.join(filter(None, [arrived(folder, slug, received),
                                                 arrival_note(folder) if new_here else '',
                                                 rule_context, to_redo(lines)]))
            lines += rule_lines
            return reply(kind, lines, context)
        if is_quick_resume(event.get('prompt')):
            log(hub_root, f'{kind} {slug} quick resume: GitHub not asked')
            return None
        messages = sync(hub_root, host, claude, slug, folder, kind)
        waiting = take_notices(hub_root, slug)
        if not any(m.startswith(TRANSIENT_TAGS) for m in messages):  # this sync got through
            waiting = [m for m in waiting if not m.startswith(TRANSIENT_TAGS)]
        notices = list(dict.fromkeys(
            waiting + [m for m in messages if m.startswith(NOTICE_TAGS)]))
        lines, received, new_here = report_carried(hub_root, slug)
        resource_lines, resource_context = resource_news(hub_root, slug, project)
        rule_lines, rule_context = rules_news(hub_root, claude, session, before)
        gap_lines, gap_context = gap_offer(hub_root, host, slug)
        lines += resource_lines + rule_lines + gap_lines
        if any(m.startswith('[OFFLINE]') for m in notices):
            notices.append('GitHub was not checked. Type `resume` to try again.')
        elif any(m.startswith('[PULL-BLOCKED]') for m in notices):
            notices.append("Ask Claude in a hub session to check the hub's git state.")
        context = '\n\n'.join(filter(None, [arrived(folder, slug, received),
                                             arrival_note(folder) if new_here else '',
                                             resource_context, rule_context, gap_context,
                                             to_redo(notices)]))
        return reply(kind, lines + notices, context)

    if kind == 'FileChanged':
        # After deleting a note Claude edits MEMORY.md; syncing now would change it under that
        # edit. The MEMORY.md change, or the next session, passes the deletion on.
        path = event.get('file_path') or ''
        name = inside(path, folder)
        entry = inside(path, Path(hub_root) / ms.RESOURCES)
        if event.get('event') == 'unlink' or (name is None and entry is None):
            return None
        # Another session's start dates every copy; that is no edit and needs no sync.
        if name and shared_copy.is_copy(name) and shared_copy.unedited(hub_root, slug, path):
            return None
        # For memory a push merges what it finds, so there is no separate pull. A shared resource
        # is checked against GitHub first, so an edit meets the current version.
        messages = sync(hub_root, host, claude, slug, folder, f'{kind} {event.get("event")}',
                        pull=entry is not None or shared_copy.is_copy(name))
        keep_notices(hub_root, slug, [m for m in messages if m.startswith(NOTICE_TAGS)])
        return None

    if kind != 'SessionStart':
        return None
    # A reopened or cleared session gets a first message again; compacting does not.
    if event.get('source') != 'compact' and event.get('session_id'):
        marker_file(hub_root, event['session_id']).unlink(missing_ok=True)
    if not seen_file(hub_root, slug).is_file():
        mark_seen(hub_root, slug)
    before = rules_text(claude)
    messages = sync(hub_root, host, claude, slug, folder, f'{kind} {event.get("source")}',
                    pull=False, push=False)
    shared_copy.refresh_dates(folder)
    waiting = take_notices(hub_root, slug)
    # Push and connection trouble is left for the first message, which finds out if it still holds.
    keep_notices(hub_root, slug, [m for m in waiting if m.startswith(TRANSIENT_TAGS)])
    notices = list(dict.fromkeys(
        [m for m in waiting if not m.startswith(TRANSIENT_TAGS)]
        + [m for m in messages if m.startswith(NOTICE_TAGS)]))
    record = state_file(hub_root, f'cloud-{slug}')
    if record.is_file() and not ms.cloud_memory_on(claude) and any(
            n != ms.INDEX for n in ms.read_folder(folder)):
        record.unlink()  # the files are back and nothing says otherwise
    if ms.cloud_memory_on(claude):
        notices.append('Cloud memory looks to be on for this computer. Tower Crane does not sync '
                       'notes that are kept in your Claude account.')
    # Claude Code's own output names; its input spells the first one hook_event_name.
    watch = [str(folder)]
    if (Path(hub_root) / ms.RESOURCES).is_dir():
        watch.append(str(Path(hub_root) / ms.RESOURCES))
    rule_lines, rule_context = rules_news(hub_root, claude, event.get('session_id'), before,
                                          start=event.get('source') != 'compact')
    guide = (Path(__file__).resolve().parent.parent / 'templates' / 'sharing.md').as_posix()
    context = '\n\n'.join(filter(None, [INSTRUCTION.format(guide=guide), rule_context,
                                         to_redo(notices)]))
    out = {'hookSpecificOutput': dict(hookEventName=kind, watchPaths=watch,
                                      additionalContext=context)}
    if notices or rule_lines:
        out['systemMessage'] = 'Memory sync:\n' + '\n'.join(notices + rule_lines)
    return out


def off_notice(removed):
    if not removed:
        return None
    return {'systemMessage': 'Tower Crane: memory sync is off on this machine. Shared-resource '
                             'copies and the lines it added to your memory notes were removed.'}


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
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            config = config_lib.get_shared_config(toolkit)
            if ms.switched_on(config):
                out = handle(event, toolkit.parent, config['host_id'], ms.claude_dir())
            else:  # switched off by hand: put things back once
                out = off_notice(ms.turn_off(toolkit.parent, ms.claude_dir()))
        notice = printed.getvalue().strip()
        if notice and event.get('hook_event_name') != 'FileChanged':
            out = dict(out or {})
            out['systemMessage'] = '\n'.join(filter(None, [notice, out.get('systemMessage')]))
    except Exception as e:  # noqa: BLE001 - report, never block
        out = {'systemMessage': f'Memory sync failed: {type(e).__name__}: {e}.{ms.LOOK}'}
    if out:
        print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
