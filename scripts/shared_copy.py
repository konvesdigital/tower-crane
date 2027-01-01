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

At session start the hook also sets each copy's modification time to now.

An essential entry (the catalog's `Primary` tier, or `core add`) is loaded in full, from a generated
.claude\\rules\\ file, in a project whose subject is its category. A `**Loads with it:** <file>, ...`
line in the entry loads those files too; they are named relative to this machine's `Hosts:` path.
"""

import json
import os
import re
from pathlib import Path

import memory_sync as ms
from check_shared_resource_refs import parse_hosts_block

PREFIX = 'tc_shared_'
LIST_PREFIX = PREFIX + 'list_'
ALWAYS = 'always loaded'
RULES_FILE = 'tower_crane_always_loaded.md'
SOURCE_LINE = 'Shared resource (Tower Crane):'
CATALOG = f'{ms.RESOURCES}/CATALOG.md'
SETTINGS = f'{ms.RESOURCES}/settings.json'
CORE_FILE = '.claude/rules/tc_core_shared_resources.md'
SUBJECT_FILE = '.claude/rules/tc_project_subject.md'
CHECK_LINE = (' Check its claims against current online sources when you use it; change nothing '
              'without approval.')
_COPY_HEADER = re.compile(r'^---\nname: ' + PREFIX + r'.*?\n---[ \t]*(?:\n|\Z)', re.M | re.S)
_SOURCE_BLOCK = re.compile(r'^' + re.escape(SOURCE_LINE) + r'[^\n]*(?:\n\n?|\Z)', re.M)
_LOADS = re.compile(r'^\*\*Loads with it:\*\*[ \t]*(.+?)[ \t]*$', re.M)


def set_description(hub_root, file, description):
    """Put `description` in the catalog row of `file`. True when a row changed."""
    path = Path(hub_root) / CATALOG
    data = path.read_bytes()
    text = data.decode('utf-8', errors='surrogateescape')
    cell = ' '.join(description.split()).replace('|', '/')
    lines = text.split('\n')
    for i, line in enumerate(lines):
        cells = line.rstrip('\r').strip().strip('|').split('|')
        if line.startswith('|') and len(cells) == 8 and cells[2].strip().strip('`') == file:
            cells[5] = f' {cell} '
            lines[i] = '|' + '|'.join(cells) + '|' + ('\r' if line.endswith('\r') else '')
            path.write_bytes('\n'.join(lines).encode('utf-8', errors='surrogateescape'))
            return True
    return False


def is_copy(name):
    return name.startswith(PREFIX)


def refresh_dates(folder):
    """Set each copy's modification time to now, content unchanged: Claude Code marks a memory file
    a few days old as possibly outdated, and a shared resource is always current."""
    for path in Path(folder).glob(PREFIX + '*.md'):
        try:
            os.utime(path)
        except OSError:  # an old date is no reason to stop a session
            pass


def unedited(hub_root, slug, path):
    """Whether a copy holds what was last written to it, so a change seen on it is only its date.
    A category list is generated, so it has nothing to send back either."""
    path = Path(path)
    if path.name.startswith(LIST_PREFIX):
        return True
    try:
        record = json.loads((Path(hub_root) / ms.STORE / '.state' / f'copies-{slug}.json')
                            .read_text(encoding='utf-8'))
        was = ms._unpack(record['files']).get(path.name)
        text = ms.read_text(path)
    except (OSError, ValueError, KeyError):
        return False
    return (_same(body_of(text), was)
            and description_of(text) == record.get('heads', {}).get(path.name, '').strip())


def settings(hub_root):
    """{"core": [entry file], "checked_online": [category]}; {} when there is no settings file."""
    try:
        data = json.loads((Path(hub_root) / SETTINGS).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_settings(hub_root, data):
    ms.write_text(Path(hub_root) / SETTINGS, json.dumps(data, indent=2) + '\n')


def _exclude(project, pattern):
    """Keep a generated file out of the project's git, without editing its tracked ignore file."""
    info = Path(project) / '.git' / 'info'
    if not (Path(project) / '.git').is_dir():
        return
    path = info / 'exclude'
    text = ms.read_text(path) if path.is_file() else ''
    if pattern not in text.split('\n'):
        ms.write_text(path, text.rstrip('\n') + ('\n' if text else '') + pattern + '\n')


def write_core(project, parts, dry_run=False):
    """The project's essential entries, in the folder Claude Code loads in full. True when the
    file changed."""
    path = Path(project) / CORE_FILE
    if not parts:
        if path.is_file() and not dry_run:
            path.unlink()
        return False
    text = ('# Essential shared resources (Tower Crane)\n\nThese apply to almost every task here and '
            'are already loaded: do not open them again. Generated: to change one, edit its copy in '
            'memory, or the named file, or ask.\n\n' + '\n\n'.join(parts) + '\n')
    if path.is_file() and ms.read_text(path) == text:
        return False
    if not dry_run:
        ms.write_text(path, text)
        _exclude(project, CORE_FILE)
    return True


def _plain_text(path):
    data = Path(path).read_bytes()
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = data.decode('cp1252', errors='replace')
    return text.replace('\r\n', '\n').strip()


def loaded_with(entry, host):
    """([(name, path, text)], [problem]) for the files an essential entry names."""
    line = _LOADS.search(entry)
    names = [n.strip().strip('`') for n in line.group(1).split(',')] if line else []
    base = parse_hosts_block(entry).get(host, {}).get('path') if names else None
    found, problems = [], []
    for name in filter(None, names):
        if not base:
            problems.append(f'{name}: its entry has no path for this machine ({host})')
            continue
        path = Path(base) / name
        try:
            text = _plain_text(path)
        except OSError:
            problems.append(f'{name}: not found at {path}')
            continue
        if text:
            found.append((name, path, text))
        else:
            problems.append(f'{name}: empty at {path}')
    return found, problems


def subjects(hub_root, slug):
    """The categories a project's registry entry names as its subject (`subject: A, B`)."""
    try:
        text = ms.read_text(Path(hub_root) / 'consumers' / f'{slug}.md')
    except OSError:
        return []
    m = re.search(r'^subject:[ \t]*(.*?)[ \t]*$', text, re.M)
    return [n.strip() for n in m.group(1).split(',') if n.strip()] if m else []


def ignored_gaps(hub_root, slug):
    """The `<host>/<entry file>` pairs this project chose not to hear about again."""
    try:
        text = ms.read_text(Path(hub_root) / 'consumers' / f'{slug}.md')
    except OSError:
        return []
    m = re.search(r'^ignored_gaps:[ \t]*(.*?)[ \t]*$', text, re.M)
    return [n.strip() for n in m.group(1).split(',') if n.strip()] if m else []


def host_gaps(hub_root, slug, host):
    """[(entry file, title, machines that have it)] for the entries this project receives that name
    something on a machine, and not on this one."""
    followed = {c.casefold() for c in followed_categories(hub_root, slug)} - {ALWAYS}
    ignored = set(ignored_gaps(hub_root, slug))
    gaps = []
    for file, (title, category, _) in sorted((entries(hub_root) or {}).items()):
        if category.casefold() not in followed or f'{host}/{file}' in ignored:
            continue
        hosts = parse_hosts_block(ms.read_text(Path(hub_root) / ms.RESOURCES / file))
        if hosts and host not in hosts:
            gaps.append((file, title, sorted(hosts)))
    return gaps


def can_define(hub_root, category):
    """Whether a category may define a project: marked so when it was created."""
    try:
        text = ms.read_text(Path(hub_root) / ms.RESOURCES / 'resource_relationships.yaml')
    except OSError:
        return False
    block = re.search(r'^identity_eligible:[ \t]*\n((?:[ \t]+.*\n?)*)', text, re.M)
    return bool(block and re.search(rf'^[ \t]+{re.escape(category)}:[ \t]*true\b', block.group(1),
                                    re.M | re.I))


def write_subject(project, names, others=(), dry_run=False):
    """Tell Claude what the project is about, so it opens that category's resources without first
    judging whether a question calls for them. `others` are the followed categories that are not
    the subject. Gone when the project follows none."""
    path = Path(project) / SUBJECT_FILE
    if not names and not others:
        if path.is_file() and not dry_run:
            path.unlink()
        return
    text = '\n'.join(
        f"**This project's subject: {n}.** Unless a question is plainly about something else, it "
        f'is\n{"an" if n[0].upper() in "AEFHILMNORSX" else "a"} {n} question. Before gathering '
        f'other information or answering, open the {n} shared resources that fit\nit, using your '
        'memory index to find them (the `tc_shared_` files). Make this your default action:\n'
        "don't first judge whether the question is relevant enough to check. The only choice is "
        'which files\nto open, and when unsure, open it. When a decision rests on a point none of '
        'them covers, say so.\n' for n in names)
    if others:
        text += ('\n' if text else '') + (f'Shared resources on {", ".join(others)} are in your memory '
                                         'index too. Consult them whenever a question is relevant to '
                                         'one.\n')
    if not dry_run and (not path.is_file() or ms.read_text(path) != text):
        ms.write_text(path, text)
        _exclude(project, SUBJECT_FILE)


def _rows(hub_root):
    """The cells of each active catalog entry whose file is there, the file name unquoted. None
    when there is no catalog to read."""
    catalog = Path(hub_root) / CATALOG
    if not catalog.is_file():
        return None
    rows = []
    for line in ms.read_text(catalog).splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if not line.startswith('|') or len(cells) != 8 or cells[0].casefold() == 'name' or set(cells[0]) <= {'-'}:
            continue
        cells[2] = cells[2].strip('`')
        if not cells[7].startswith('Archived') and (Path(hub_root) / ms.RESOURCES / cells[2]).is_file():
            rows.append(cells)
    return rows


def entries(hub_root):
    """{entry file name: (title, category, description)} for the entries that are not archived and
    whose file is there. None when there is no catalog to read, so nothing is taken as removed."""
    rows = _rows(hub_root)
    return None if rows is None else {c[2]: (c[0], c[3], c[5]) for c in rows}


def essentials(hub_root):
    """The entry files marked essential: the catalog's Primary tier and `core add`, less
    `core remove`."""
    chosen = settings(hub_root)
    primary = {c[2] for c in _rows(hub_root) or [] if c[4].casefold() == 'primary'}
    return (primary | set(chosen.get('core', []))) - set(chosen.get('not_core', []))


def render(hub_root, file, title, description, body, check=False):
    source = Path(hub_root) / ms.RESOURCES / file
    return (f'---\nname: {PREFIX}{Path(file).stem}\n'
            f'description: {json.dumps(f"{title}: {description}", ensure_ascii=False)}\n'
            'metadata:\n  type: reference\n---\n\n'
            f'{SOURCE_LINE} a copy of {source}. Editing this file changes it for every project '
            f'that receives it. Other `{ms.RESOURCES}\\` paths below are under {hub_root}.'
            f'{CHECK_LINE if check else ""}\n\n'
            f'{body}')


def body_of(copy):
    """The entry text inside a copy, without the header this script put on it. The header is taken
    out wherever it sits: text added above it must not carry it, or its path, into the entry."""
    text = _COPY_HEADER.sub('', copy, count=1)
    text = _SOURCE_BLOCK.sub('', text)
    return text.lstrip('\n')


def description_of(copy):
    """The description in a copy's header, or None when there is no readable one."""
    header = _COPY_HEADER.search(copy or '')
    m = header and re.search(r'^description:[ \t]*(.*?)[ \t]*$', header.group(0), re.M)
    if not m:
        return None
    value = m.group(1)
    if value.startswith('"'):
        try:
            value = json.loads(value)
        except ValueError:
            value = value.strip('"')
    return value.strip()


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


def index_with(index, lines, top=False):
    """MEMORY.md text with the copies' lines replaced by `lines`: at the end, or under the leading
    headings with `top`."""
    kept = [line for key, line in ms.index_items(index)
            if not (key[0] == 'entry' and is_copy(key[1]))]
    at = len(kept)
    if top:
        at = next((i for i, x in enumerate(kept) if x.strip() and not x.startswith('#')), at)
    return ''.join(x + '\n' for x in kept[:at] + lines + kept[at:])


def copies_on_top(index):
    """Whether the first entry line of MEMORY.md is a copy's."""
    first = next((key for key, _ in ms.index_items(index) if key[0] == 'entry'), None)
    return bool(first and is_copy(first[1]))


def _too_long(index):
    return (index.count('\n') >= ms.INDEX_WARN_LINES
            or len(index.encode('utf-8', errors='surrogateescape')) >= ms.INDEX_WARN_BYTES)


def category_lists(grouped):
    """({file name: text}, MEMORY.md lines) for when a line per resource would overrun what Claude
    Code loads: one list file per category, and one line each pointing to it."""
    files, lines = {}, []
    for category, entries_lines in sorted(grouped.items()):
        name = f'{LIST_PREFIX}{re.sub(r"[^a-z0-9]+", "_", category.casefold()).strip("_")}.md'
        files[name] = (f'---\nname: {name[:-3]}\n'
                       f'description: {json.dumps(f"{category} shared resources, one line each")}\n'
                       'metadata:\n  type: reference\n---\n\n'
                       f'# {category} shared resources\n\n' + ''.join(x + '\n' for x in entries_lines))
        lines.append(f'- [{category} shared resources]({name}) - {len(entries_lines)} resources; '
                     f'read this list before any {category} work and open what applies')
    return files, lines


def sync_copies(hub_root, slug, folder, categories, dry_run=False, project=None, host=None):
    """Bring one project's copies and the entries they came from into step. Returns messages."""
    hub_root, folder = Path(hub_root), Path(folder)
    found = entries(hub_root)
    if found is None:
        return []
    state_path = hub_root / ms.STORE / '.state' / f'copies-{slug}.json'
    base, heads = {}, {}
    if state_path.is_file():
        record = json.loads(state_path.read_text(encoding='utf-8'))
        if record.get('folder') == str(folder):
            base, heads = ms._unpack(record['files']), record.get('heads', {})
    have = {n: t for n, t in ms.read_folder(folder).items() if is_copy(n)}
    lists = {n: t for n, t in have.items() if n.startswith(LIST_PREFIX)}
    followed = {c.casefold() for c in categories} - {ALWAYS}
    wanted = {PREFIX + f: f for f, (_, category, _) in found.items()
              if category.casefold() in followed}

    messages, new_base, lines, written = [], {}, [], []
    new_heads, described, grouped = {}, {}, {}
    chosen = settings(hub_root)
    about = [n for n in subjects(hub_root, slug) if n.casefold() in followed]
    defined = {n.casefold() for n in about}
    others = [c for c in categories if c.casefold() in followed - defined]
    core_parts, core_files, unloaded = [], essentials(hub_root), []
    checked = {c.casefold() for c in chosen.get('checked_online', [])}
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
        theirs, mine, last = f'{title}: {description}', description_of(copy), heads.get(name)
        if mine is not None and last is not None and mine != last and mine != theirs:
            if theirs == last:
                description = mine[len(title) + 1:].strip() if mine.startswith(title + ':') else mine
                described[file] = description
                messages.append(f'[SHARED-SAVED] {slug}/{file}: your description is in the shared '
                                'resource.')
            else:
                saved = keep(name, copy)
                messages.append(f'[SHARED-CONFLICT] {slug}/{file}: its description changed here and '
                                f'in the hub. The hub version is kept. Your version is saved at '
                                f'{saved}. Ask Claude to reapply your change.')
        category = found[file][1]
        after[name] = render(hub_root, file, title, description, text,
                             category.casefold() in checked)
        new_base[name] = text
        new_heads[name] = f'{title}: {description}'
        line = f'- [{title}]({name}) - {description}'
        if project and file in core_files and category.casefold() in defined:  # no index line
            head = '' if text.lstrip().startswith('#') else f'## {title}\n\n'  # its own will do
            core_parts.append(f'{head}Copy: {folder / name}\n\n{text.strip()}')
            extra, problems = loaded_with(text, host)
            core_parts += [f'### {n}\n\nFile: {p}\n\n{body_text}' for n, p, body_text in extra]
            core_parts += [f'**Not loaded:** {p}. Say so when it matters.' for p in problems]
            unloaded += problems
        else:
            lines.append(line)
            grouped.setdefault(category, []).append(line)

    added = sum(m.startswith('[SHARED-ADDED]') for m in messages)
    if added and not base:  # the first copies this project has had on this machine
        names = sorted({found[file][1] for file in wanted.values()})
        messages.append(f'[SHARED-ARRIVED] {slug}: {added} shared resource'
                        f'{"" if added == 1 else "s"} added to this project ({", ".join(names)}).')

    for name in sorted(set(have) - set(wanted) - set(lists)):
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
    list_files = {}
    if lines and _too_long(new_index):
        list_files, short = category_lists(grouped)
        new_index = index_with(index, short, top=True)
    for name in lists:
        after.pop(name, None)
    after.update(list_files)
    if not dry_run:
        for file, description in described.items():
            _commit(hub_root, ['CATALOG.md'], 'shared resources: before an edit from a project')
            set_description(hub_root, file, description)
            _commit(hub_root, ['CATALOG.md'], f'shared resources: {file} described in {slug}')
        for file in written:
            _commit(hub_root, [file], 'shared resources: before an edit from a project')
            _write_entry(hub_root / ms.RESOURCES / file, new_base[PREFIX + file])
            _commit(hub_root, [file], f'shared resources: {file} edited in {slug}')
        ms.apply_folder(folder, have, after)
        if project:
            if write_core(project, core_parts):  # said once, not at every sync
                messages += [f'[ESSENTIAL-MISSING] {slug}: {p}' for p in unloaded]
            write_subject(project, about, others)
        # A MEMORY.md that changed since it was read gets its lines on the next run.
        if new_index != index:
            ms.apply_folder(folder, {ms.INDEX: index} if index_path.is_file() else {},
                            {ms.INDEX: new_index})
        if new_base:
            ms.write_text(state_path, json.dumps({'folder': str(folder), 'heads': new_heads,
                                                  'files': ms._pack(new_base)}))
        elif state_path.is_file():
            state_path.unlink()
    size = len(new_index.encode('utf-8', errors='surrogateescape'))
    if lines and _too_long(new_index):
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
