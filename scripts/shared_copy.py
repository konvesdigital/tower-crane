#!/usr/bin/env python3
"""
shared_copy.py - copies the hub's shared resources to where Claude Code reads them natively.
Called by memory_sync.py; not run on its own.

  A category the project follows   one copy per entry in the project's memory folder
                                   (tc_shared_<entry>.md) with `name` and `description` headers
                                   and a MEMORY.md line. An edit to a copy goes back to the entry.
  "Always loaded"                  one generated file, ~/.claude/rules/tower_crane_always_loaded.md,
                                   which Claude Code loads in every project on the machine.

The entry in shared_resources\\ is the source. A record of what was last copied
(memory\\.state\\, never committed) says which side changed:

  copy edited, entry unchanged     written back to the entry and committed
  entry edited, copy unchanged     the copy is rewritten
  both edited                      merged line by line; on the same lines the entry stays and the
                                   copy's version is kept in memory\\_conflicts\\ to be redone
  copy deleted                     restored: one project's deletion does not remove the resource
  entry gone or no longer followed the copy is removed (an edited one is kept in _conflicts first)
"""

import json
import re
from pathlib import Path

import memory_sync as ms

PREFIX = 'tc_shared_'
ALWAYS = 'always loaded'
RULES_FILE = 'tower_crane_always_loaded.md'
SOURCE_LINE = 'Shared resource (Tower Crane):'
CATALOG = f'{ms.RESOURCES}/CATALOG.md'


def is_copy(name):
    return name.startswith(PREFIX)


def entries(hub_root):
    """{entry file name: (title, category, description)} for the entries that are not archived and
    whose file is there. None when there is no catalog to read, so nothing is taken as removed."""
    catalog = Path(hub_root) / CATALOG
    if not catalog.is_file():
        return None
    found = {}
    for line in ms.read_text(catalog).splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if not line.startswith('|') or len(cells) != 8 or cells[0].casefold() == 'name' or set(cells[0]) <= {'-'}:
            continue
        title, _, file, category, _, description, _, status = cells
        file = file.strip('`')
        if not status.startswith('Archived') and (Path(hub_root) / ms.RESOURCES / file).is_file():
            found[file] = (title, category, description)
    return found


def render(hub_root, file, title, description, body):
    source = Path(hub_root) / ms.RESOURCES / file
    return (f'---\nname: {PREFIX}{Path(file).stem}\n'
            f'description: {json.dumps(f"{title}: {description}", ensure_ascii=False)}\n'
            'metadata:\n  type: reference\n---\n\n'
            f'{SOURCE_LINE} a copy of {source}. Editing this file changes it for every project '
            f'that receives it. Other `{ms.RESOURCES}\\` paths below are under {hub_root}.\n\n'
            f'{body}')


def body_of(copy):
    """The entry text inside a copy, without the header this script put on it."""
    m = ms._FRONTMATTER.match(copy)
    text = copy[m.end():] if m else copy
    text = text.lstrip('\n')
    if text.startswith(SOURCE_LINE):
        text = text.partition('\n')[2].lstrip('\n')
    return text


def _same(a, b):
    return a is not None and b is not None and a.strip('\n') == b.strip('\n')


def _write_entry(path, text):
    """Keep the entry's own line endings, so an edit does not rewrite every line."""
    if b'\r\n' in path.read_bytes():
        text = text.replace('\n', '\r\n')
    ms.write_text(path, text.rstrip('\r\n') + ('\r\n' if '\r\n' in text else '\n'))


def _commit(hub_root, files, message):
    if not ms.git_publish.is_repo(hub_root):
        return
    paths = [f'{ms.RESOURCES}/{f}' for f in files]
    if ms._git(hub_root, 'status', '--porcelain', '--', *paths).stdout.strip():
        ms._git(hub_root, 'add', '--', *paths)
        ms._git(hub_root, 'commit', '-m', message, '--', *paths)


def index_with(index, lines):
    """MEMORY.md text with the copies' lines replaced by `lines`, at the end."""
    kept = [line for key, line in ms.index_items(index)
            if not (key[0] == 'entry' and is_copy(key[1]))]
    return ''.join(x + '\n' for x in kept + lines)


def sync_copies(hub_root, slug, folder, categories, dry_run=False):
    """Bring one project's copies and the entries they came from into step. Returns messages."""
    hub_root, folder = Path(hub_root), Path(folder)
    found = entries(hub_root)
    if found is None:
        return []
    state_path = hub_root / ms.STORE / '.state' / f'copies-{slug}.json'
    base = {}
    if state_path.is_file():
        record = json.loads(state_path.read_text(encoding='utf-8'))
        if record.get('folder') == str(folder):
            base = ms._unpack(record['files'])
    have = {n: t for n, t in ms.read_folder(folder).items() if is_copy(n)}
    followed = {c.casefold() for c in categories} - {ALWAYS}
    wanted = {PREFIX + f: f for f, (_, category, _) in found.items()
              if category.casefold() in followed}

    messages, new_base, lines, written = [], {}, [], []
    after = dict(have)

    def keep(name, text):
        if not dry_run:
            return ms.keep_older(hub_root / ms.STORE, slug, name, text)
        return None

    for name, file in sorted(wanted.items()):
        title, _, description = found[file]
        source = hub_root / ms.RESOURCES / file
        entry = ms.read_text(source)
        was, copy = base.get(name), have.get(name)
        body = None if copy is None else body_of(copy)
        text = entry
        if copy is None:
            if was is None:
                messages.append(f'[SHARED-ADDED] {slug}/{file}')
            else:
                messages.append(f'[SHARED-RESTORED] {slug}/{file}: its copy was deleted and is '
                                'back. To remove the resource itself, do that in the hub.')
        elif _same(body, entry):
            pass
        elif was is not None and _same(body, was):
            messages.append(f'[SHARED-UPDATED] {slug}/{file}')
        elif was is not None and _same(entry, was):
            text = body
            written.append(file)
            messages.append(f'[SHARED-SAVED] {slug}/{file}: your edit is in the shared resource.')
        else:
            merged = None if was is None else ms.merge_lines(was, body, entry)
            if merged is not None:
                text = merged
                written.append(file)
                messages.append(f'[SHARED-MERGED] {slug}/{file}: your edit and the change from the '
                                'hub are both kept.')
            else:
                saved = keep(name, copy)
                messages.append(f'[SHARED-CONFLICT] {slug}/{file}: changed here and in the hub in '
                                f'the same place. The hub version is kept. Your version is saved at '
                                f'{saved}. Ask Claude to reapply your change.')
        after[name] = render(hub_root, file, title, description, text)
        new_base[name] = text
        lines.append(f'- [{title}]({name}) - {description}')

    added = sum(m.startswith('[SHARED-ADDED]') for m in messages)
    if added and not base:  # the first copies this project has had on this machine
        names = sorted({found[file][1] for file in wanted.values()})
        messages.append(f'[SHARED-ARRIVED] {slug}: {added} shared resource'
                        f'{"" if added == 1 else "s"} added to this project ({", ".join(names)}).')

    for name in sorted(set(have) - set(wanted)):
        if not _same(body_of(have[name]), base.get(name)):
            saved = keep(name, have[name])
            messages.append(f'[SHARED-CONFLICT] {slug}/{name[len(PREFIX):]}: no longer received here '
                            f'but its copy was edited. Your version is saved at {saved} if you want '
                            'it back.')
        else:
            messages.append(f'[SHARED-REMOVED] {slug}/{name[len(PREFIX):]}')
        del after[name]

    index_path = folder / ms.INDEX
    index = ms.read_text(index_path) if index_path.is_file() else ''
    new_index = index_with(index, lines)
    if not dry_run:
        for file in written:
            _commit(hub_root, [file], 'shared resources: before an edit from a project')
            _write_entry(hub_root / ms.RESOURCES / file, new_base[PREFIX + file])
            _commit(hub_root, [file], f'shared resources: {file} edited in {slug}')
        ms.apply_folder(folder, have, after)
        # A MEMORY.md that changed since it was read gets its lines on the next run.
        if new_index != index:
            ms.apply_folder(folder, {ms.INDEX: index} if index_path.is_file() else {},
                            {ms.INDEX: new_index})
        if new_base:
            ms.write_text(state_path, json.dumps({'folder': str(folder),
                                                  'files': ms._pack(new_base)}))
        elif state_path.is_file():
            state_path.unlink()
    size = len(new_index.encode('utf-8', errors='surrogateescape'))
    if lines and (new_index.count('\n') >= ms.INDEX_WARN_LINES or size >= ms.INDEX_WARN_BYTES):
        messages.append(f'[INDEX-FULL] {slug}: {ms.INDEX} is {new_index.count(chr(10))} lines / '
                        f'{size} bytes with shared resources; Claude Code loads only the first 200 '
                        'lines or 25KB. Ask Claude to trim this project\'s memory.')
    return messages


def write_rules(hub_root, claude, dry_run=False):
    """Keep the "Always loaded" file in step with the hub. Returns messages."""
    hub_root, path = Path(hub_root), Path(claude) / 'rules' / RULES_FILE
    found = entries(hub_root)
    if found is None:
        return []
    files = sorted(f for f, (_, category, _) in found.items() if category.casefold() == ALWAYS)
    text = ''
    if files:
        parts = [f'# "Always loaded" shared resources (Tower Crane)\n\nGenerated from '
                 f'{hub_root / ms.RESOURCES}. To change one, edit its entry there; edits to this '
                 'file are replaced.']
        for file in files:
            source = hub_root / ms.RESOURCES / file
            parts.append(f'<!-- {source} -->\n\n{ms.read_text(source).strip()}')
        text = '\n\n'.join(parts) + '\n'
    record = hub_root / ms.STORE / '.state' / 'rules.json'
    written = json.loads(record.read_text(encoding='utf-8')) if record.is_file() else {}
    current = ms.read_text(path) if path.is_file() else ''
    if current == text:
        return []
    messages = []
    if current and current != written.get(str(path)):
        messages.append(f'[SHARED-CONFLICT] {path.name}: edited by hand; the edited file is kept in '
                        f'{ms.STORE}/_conflicts/_always_loaded/. To change these '
                        'resources, edit them in the hub.')
        if not dry_run:
            ms.keep_older(hub_root / ms.STORE, '_always_loaded', path.name, current)
    messages.append(f'[SHARED-RULES] {path.name}: {len(files)} "Always loaded" '
                    f'resource(s)')
    if not dry_run:
        if text:
            ms.write_text(path, text)
        elif path.is_file():
            path.unlink()
        written[str(path)] = text
        ms.write_text(record, json.dumps(written))
    return messages


def remove_rules(hub_root, claude):
    """Delete the "Always loaded" file this hub wrote. One edited since, or not written from here,
    is left in place. Returns messages."""
    hub_root, path = Path(hub_root), Path(claude) / 'rules' / RULES_FILE
    if not path.is_file():
        return []
    record = hub_root / ms.STORE / '.state' / 'rules.json'
    written = json.loads(record.read_text(encoding='utf-8')) if record.is_file() else {}
    if ms.read_text(path) != written.get(str(path)):
        return [f'[KEPT] {path}: edited since Tower Crane wrote it, or written by another hub. It '
                'still loads in every project; delete it by hand if you do not want it.']
    path.unlink()
    record.unlink()
    return [f'[SHARED-REMOVED] {path}']


def followed_categories(hub_root, slug):
    """The categories a connected project's registry entry follows; none for the hub."""
    registry = Path(hub_root) / 'consumers' / f'{slug}.md'
    consumer = ms.registry_lib.parse_registry(registry) if registry.is_file() else None
    return [c['name'] for c in consumer['private_categories']] if consumer else []


def is_entry_path(path):
    return re.match(rf'{ms.RESOURCES}/[^/]+\.md$', path) is not None
