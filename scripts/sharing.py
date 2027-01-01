#!/usr/bin/env python3
"""
sharing.py - who receives what: turns a memory note into a shared resource ("share it"), sets what
a connected project follows, and shows what is in effect. Claude runs it; the user asks in words.

  show [--project SLUG]                 what is in effect, per project on this machine
  targets --project SLUG                where a note could be shared to
  share --project SLUG --note NAME --to TARGET [--description TEXT] [--essential yes|no] [--dry-run]
        [--tool-path PATH]              TARGET: always | a category (a new one is created).
                                        --tool-path: the note is about the tool or folder there
  follow | unfollow --project SLUG --category NAME
  subject --project SLUG --category NAME --state on|off
                                        whether the project is mainly about a category it follows;
                                        Claude then consults it by default
  sync --project SLUG --state on|off    memory and shared-resource sync for one project
  host FILE --path PATH                 record where this machine has what an entry points to
  ignore FILE --project SLUG            stop saying that this machine lacks it, in this project
  core list | add FILE [--project SLUG] [--yes] | remove FILE
                                        essential ("core") entries load in full in projects
                                        whose subject is their category. `add` without --yes
                                        only previews the size
  online-check --category NAME --state on|off
                                        whether entries are checked against online sources when used
  memories                              every project's memory notes, with likely repeats
  cloud --project SLUG                  record that this project's memory looks to be in the cloud
  originals                             for uninstall: where each shared resource lives and who
                                        receives it

`_hub` is the hub itself. Exit codes: 0 = done, 1 = not done, the reason is printed.
"""

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config_lib  # noqa: E402
import memory_sync as ms  # noqa: E402
import registry_lib  # noqa: E402
import shared_copy  # noqa: E402
from check_shared_resource_catalog import (LEADING_TAG_RE, expected_host_tag,  # noqa: E402
                                           find_absolute_paths)
from check_shared_resource_refs import parse_hosts_block  # noqa: E402

ALWAYS_NAME = 'Always loaded'
RELATIONSHIPS = 'resource_relationships.yaml'


class Refused(Exception):
    """Nothing was changed; the message says why."""


def _today():
    return datetime.date.today().isoformat()


def registry_path(hub_root, slug):
    return Path(hub_root) / 'consumers' / f'{slug}.md'


def categories(hub_root):
    """{category: number of resources}, "Always loaded" left out."""
    found = {}
    for _, category, _ in (shared_copy.entries(hub_root) or {}).values():
        if category and category.casefold() != shared_copy.ALWAYS:
            found[category] = found.get(category, 0) + 1
    return found


def known_category(hub_root, name):
    """`name` as the catalog spells it, or as given when it is new."""
    if name.strip().casefold() in ('always', shared_copy.ALWAYS):
        return ALWAYS_NAME
    return next((c for c in categories(hub_root) if c.casefold() == name.strip().casefold()),
                name.strip())


# ---------------------------------------------------------------------------------------------
# What a project follows
# ---------------------------------------------------------------------------------------------

def set_followed(hub_root, slug, names):
    """Write `names` as the project's followed categories in its registry entry."""
    path = registry_path(hub_root, slug)
    if not path.is_file():
        raise Refused(f'{slug} is not a connected project.')
    raw = ms.read_text(path)
    consumer = registry_lib.parse_registry(path)
    since = {c['name']: c['since'] for c in consumer['private_categories']}
    block = ('private_categories:\n' + ''.join(
        f'  - category: {n}\n    since: {since.get(n) or _today()}\n' for n in names)
        if names else '')
    old = re.search(r'^private_categories:.*\n(?:[ \t]+.*\n)*', raw, re.M)
    if old:
        new = raw[:old.start()] + block + raw[old.end():]
    else:
        fence = re.search(r'^```yaml\n.*?^(?=```)', raw, re.M | re.S)
        if not fence:
            raise Refused(f'{path.name} has no yaml block to write to.')
        new = raw[:fence.end()] + block + raw[fence.end():]
    ms.write_text(path, new)


def follow(hub_root, slug, name, on=True):
    consumer = registry_lib.parse_registry(registry_path(hub_root, slug))
    have = [c['name'] for c in consumer['private_categories']]
    name = known_category(hub_root, name)
    if on and name == ALWAYS_NAME:
        raise Refused('"Always loaded" reaches every project without being followed.')
    wanted = [n for n in have if n.casefold() != name.casefold()]
    if on:
        if name not in categories(hub_root):
            raise Refused(f'No category named {name}. There are: {", ".join(categories(hub_root))}.')
        wanted.append(name)
    set_followed(hub_root, slug, wanted)
    if not on:
        _write_subjects(hub_root, slug, [n for n in shared_copy.subjects(hub_root, slug)
                                         if n.casefold() != name.casefold()])
    return f'[{"FOLLOWING" if on else "UNFOLLOWED"}] {slug}: {name}'


def _write_subjects(hub_root, slug, names):
    path = registry_path(hub_root, slug)
    raw = re.sub(r'^subject:.*\n', '', ms.read_text(path), flags=re.M)
    if names:
        raw, n = re.subn(r'^(name:.*\n)', lambda m: f'{m.group(1)}subject: {", ".join(names)}\n',
                         raw, count=1, flags=re.M)
        if not n:
            raise Refused(f'{path.name} has no `name:` line to write after.')
    ms.write_text(path, raw)


def set_subject(hub_root, slug, name, on=True):
    name = known_category(hub_root, name)
    if on and name.casefold() not in {c.casefold() for c in
                                      shared_copy.followed_categories(hub_root, slug)}:
        raise Refused(f'{slug} does not follow {name}. Follow it first.')
    names = [n for n in shared_copy.subjects(hub_root, slug) if n.casefold() != name.casefold()]
    _write_subjects(hub_root, slug, names + ([name] if on else []))
    return f'[SUBJECT {"SET" if on else "DROPPED"}] {slug}: {name}'


def set_project_sync(hub_root, slug, on):
    path = registry_path(hub_root, slug)
    if not path.is_file():
        raise Refused(f'{slug} is not a connected project.')
    raw = re.sub(r'^memory_sync:.*\n', '', ms.read_text(path), flags=re.M)
    if not on:
        raw, n = re.subn(r'^(name:.*\n)', r'\1memory_sync: off\n', raw, count=1, flags=re.M)
        if not n:
            raise Refused(f'{path.name} has no `name:` line to write after.')
    ms.write_text(path, raw)


# ---------------------------------------------------------------------------------------------
# What is on which machine
# ---------------------------------------------------------------------------------------------

def _existing(path):
    """`path` as an absolute path that is there, or Refused."""
    found = Path(path).expanduser()
    if not found.is_absolute() or not found.exists():
        raise Refused(f'{path} is not a full path to something on this machine.')
    return str(found)


def _tagged(description, hosts):
    return f'{expected_host_tag(hosts)} {LEADING_TAG_RE.sub("", description).strip()}'


def with_host_path(text, host, path):
    """The entry text with `path` recorded as where `host` has it."""
    text, newline = text.replace('\r\n', '\n'), '\r\n' if '\r\n' in text else '\n'
    if re.search(r'^\*\*Hosts:\*\*[ \t]*any\b', text, re.M):
        raise Refused('This entry is marked `Hosts: any`: it points at nothing on a machine.')
    block = f'  {host}:\n    path: {path}\n    registered: {_today()}\n'
    head = re.search(r'^\*\*Hosts:\*\*[ \t]*\n((?:(?:  .*)?\n)*)', text, re.M)
    if not head:
        kind = re.search(r'^\*\*Kind:\*\*.*\n', text, re.M)
        if not kind:
            raise Refused('This entry has no `**Kind:**` line to write after.')
        new = text[:kind.end()] + '**Hosts:**\n' + block + text[kind.end():]
    else:
        body = head.group(1).rstrip('\n') + '\n' if head.group(1).strip() else ''
        trailing = head.group(1)[len(body):]
        body = re.sub(rf'^  {re.escape(host)}:[ \t]*\n(?:    .*\n)*', '', body, flags=re.M)
        new = text[:head.start(1)] + body + block + trailing + text[head.end(1):]
    return new.replace('\n', newline)


def add_host(hub_root, host, file, path):
    """Record this machine's path in the entry and in the catalog row's machine tag."""
    found = shared_copy.entries(hub_root) or {}
    if file not in found:
        raise Refused(f'No active shared resource file named {file}.')
    path = _existing(path)
    target = Path(hub_root) / ms.RESOURCES / file
    with ms.lock(Path(hub_root) / ms.STORE):
        text = with_host_path(target.read_bytes().decode('utf-8', errors='surrogateescape'),
                              host, path)
        target.write_bytes(text.encode('utf-8', errors='surrogateescape'))
        hosts = parse_hosts_block(text.replace('\r\n', '\n'))
        shared_copy.set_description(hub_root, file, _tagged(found[file][2], hosts))
    return f'[HOST] {file}: {host} has it at {path}'


def ignore_gap(hub_root, host, slug, file):
    record = registry_path(hub_root, slug)
    if not record.is_file():
        raise Refused(f'{slug} is not a connected project.')
    wanted = sorted(set(shared_copy.ignored_gaps(hub_root, slug)) | {f'{host}/{file}'})
    raw = re.sub(r'^ignored_gaps:.*\n', '', ms.read_text(record), flags=re.M)
    raw, n = re.subn(r'^(name:.*\n)', lambda m: f'{m.group(1)}ignored_gaps: {", ".join(wanted)}\n',
                     raw, count=1, flags=re.M)
    if not n:
        raise Refused(f'{record.name} has no `name:` line to write after.')
    ms.write_text(record, raw)
    return f'[IGNORED] {slug}: {file} on {host}'


def without_tool_path(text, tool):
    """`text` with the tool's own path taken out: a file inside is named from the folder."""
    forms = [tool]
    home = str(Path.home())
    if tool.casefold().startswith(home.casefold()):
        forms.append('~' + tool[len(home):])
    here = 'the path listed under `Hosts:`'
    for form in forms:
        pattern = r'[\\/]'.join(re.escape(p) for p in re.split(r'[\\/]', form.rstrip('\\/')))
        text = re.sub(pattern + r'[\\/](?=[\w.])', '', text, flags=re.I)
        text = re.sub(rf'`{pattern}[\\/]?`|{pattern}[\\/]?(?![\w-])', lambda m: here, text,
                      flags=re.I)
    return text


# ---------------------------------------------------------------------------------------------
# Share a memory note
# ---------------------------------------------------------------------------------------------

def read_note(path):
    """({header key: value}, body) of a memory note."""
    text = ms.read_text(path)
    m = ms._FRONTMATTER.match(text)
    if not m:
        return {}, text.strip()
    head = dict(re.findall(r'^[ \t]*([\w-]+):[ \t]*(.*?)[ \t]*$', m.group(1), re.M))
    return head, text[m.end():].strip()


def index_entry(folder, name):
    """(title, hook) of a note's MEMORY.md line, or (None, None)."""
    index = Path(folder) / ms.INDEX
    for line in ms.read_text(index).splitlines() if index.is_file() else []:
        m = re.match(rf'^\s*[-*]\s*\[([^\]]*)\]\({re.escape(name)}\)\s*(?:[-—:]+\s*)?(.*)$', line)
        if m:
            return m.group(1).strip(), m.group(2).strip()
    return None, None


def _drop_index_line(path, name):
    if not path.is_file():
        return
    kept = [line for key, line in ms.index_items(ms.read_text(path)) if key[:2] != ('entry', name)]
    ms.write_text(path, ''.join(x + '\n' for x in kept))


def _cell(text):
    return ' '.join(str(text).split()).replace('|', '/')


def define_offer(hub_root, slug, name):
    """A line telling Claude to offer the subject statement, when this category may define a
    project and this one has not taken it as its subject."""
    name = known_category(hub_root, name)
    if (slug == ms.HUB_SLUG or not shared_copy.can_define(hub_root, name)
            or name.casefold() in {n.casefold() for n in shared_copy.subjects(hub_root, slug)}):
        return []
    return [f'[CAN-DEFINE] {slug}: {name}. Show the user the statement and ask them to confirm it '
            '(sharing.md, "Project-defining categories").']


def _declare_category(hub_root, category, defines=False):
    """The catalog check wants every category listed under identity_eligible."""
    path = Path(hub_root) / ms.RESOURCES / RELATIONSHIPS
    if not path.is_file():
        return
    text = ms.read_text(path)
    block = re.search(r'^identity_eligible:[ \t]*\n((?:[ \t]+.*\n)*)', text, re.M)
    if not block or re.search(rf'^[ \t]+{re.escape(category)}:', block.group(1), re.M):
        return
    ms.write_text(path, text[:block.end()] + f'  {category}: {"true" if defines else "false"}\n' + text[block.end():])


def share(hub_root, host, claude, slug, note, to, description=None, dry_run=False, use_git=True,
          defines=False, essential=False, tool_path=None, kind='tool'):
    """Move one memory note into shared_resources\\. Returns messages."""
    hub_root = Path(hub_root)
    projects = ms.connected_projects(hub_root, host)
    if slug not in projects:
        raise Refused(f'{slug} is not connected on {host}. Connected: {", ".join(projects)}.')
    folder = ms.memory_folder(projects[slug], claude)
    name = note if note.endswith('.md') else f'{note}.md'
    source = folder / name
    if name == ms.INDEX or shared_copy.is_copy(name) or not source.is_file():
        raise Refused(f'There is no memory note {name} in {folder}.')
    head, body = read_note(source)
    body = ms.strip_stamp(body)
    title, hook = index_entry(folder, name)
    title = _cell(title or Path(name).stem.replace('-', ' ').replace('_', ' ').capitalize())
    description = _cell(description or head.get('description', '').strip('"') or hook or title)
    if tool_path:
        tool_path = _existing(tool_path)
        body, description = (without_tool_path(t, tool_path) for t in (body, description))
    found_paths = find_absolute_paths(f'{body}\n{title}\n{description}')
    if found_paths:
        raise Refused('The note holds a path on this machine ('
                      + ', '.join(t for _, t, _ in found_paths)
                      + ('). Only one tool or folder fits an entry: reword or split the note.'
                         if tool_path else
                         '). If it is where a tool or folder is, share again with --tool-path and '
                         'that folder; otherwise reword it to name the thing only.'))
    category = known_category(hub_root, to)
    file = re.sub(r'[^a-z0-9]+', '_', Path(name).stem.casefold()).strip('_') + '.md'
    catalog = hub_root / shared_copy.CATALOG
    target = hub_root / ms.RESOURCES / file
    if not catalog.is_file():
        raise Refused(f'{catalog} is missing.')
    if target.exists():
        raise Refused(f'shared_resources\\{file} already exists. Update that entry instead, or '
                      'rename the note.')
    summary = (f'[SHARE] {title} -> {category}'
               + ('' if category in categories(hub_root) or category == ALWAYS_NAME
                  else ' (a new category)'))
    if tool_path:
        kind_lines = f'**Kind:** {kind}\n' + with_host_path(f'**Kind:** {kind}\n', host, tool_path
                                                           ).split('\n', 1)[1]
        description = _tagged(description, [host])
    else:
        kind, kind_lines = 'reference', '**Kind:** reference\n**Hosts:** any\n'
    entry = f'# {title}\n\n{kind_lines}**Saved:** {_today()} from {slug} on {host}\n\n{body}\n'
    if dry_run:
        return [summary, '(dry run: nothing written)'] + (['', entry] if tool_path else [])
    if use_git and ms.git_busy(hub_root):
        raise Refused(ms.git_busy(hub_root))

    store = hub_root / ms.STORE
    messages = [summary]
    with ms.lock(store):
        ms.prepare_store(store)
        ms.write_text(target, entry)
        text = ms.read_text(catalog).rstrip('\n')
        ms.write_text(catalog, f'{text}\n| {title} | {kind} | `{file}` | {category} |  | '
                               f'{description} | {_today()} |  |\n')
        if category != ALWAYS_NAME:
            _declare_category(hub_root, category, defines)
            if essential:
                messages += [m for m in core(hub_root, 'add', file, yes=True)
                             if not m.startswith('[NOT-LOADED]')]  # offered below, once followed
        # The note now lives in the entry: take it out here and in the hub's copy, and forget it
        # in the record, so this is not mistaken for an accidental loss.
        source.unlink()
        _drop_index_line(folder / ms.INDEX, name)
        (store / slug / name).unlink(missing_ok=True)
        _drop_index_line(store / slug / ms.INDEX, name)
        record = store / '.state' / f'{slug}.json'
        if record.is_file():
            data = json.loads(record.read_text(encoding='utf-8'))
            data['files'].pop(name, None)
            data['files'].pop(ms.INDEX, None)
            ms.write_text(record, json.dumps(data))
        own = store / '.state' / f'own-{slug}.json'
        written = json.loads(own.read_text(encoding='utf-8')) if own.is_file() else {}
        written[file] = digest(entry)
        ms.write_text(own, json.dumps(written))

    paths = [f'{ms.RESOURCES}', ms.STORE]
    if category != ALWAYS_NAME and slug != ms.HUB_SLUG:
        followed_before = category.casefold() in {
            c.casefold() for c in shared_copy.followed_categories(hub_root, slug)}
        messages.append(follow(hub_root, slug, category))
        if essential:
            messages += load_offer(hub_root, category, slug)
        elif not followed_before:
            messages += define_offer(hub_root, slug, category)
        paths.append(f'consumers/{slug}.md')
    elif category != ALWAYS_NAME:
        messages.append(f'[NOTE] the hub follows no category, so it no longer loads this.')
    if use_git and ms.git_publish.is_repo(hub_root):
        ms._git(hub_root, 'add', '--all', '--', *paths)
        ms._git(hub_root, 'commit', '-m', f'shared resources: {file} shared from {slug}', '--',
                *paths)
    messages += ms.run_sync(hub_root, host, claude, {slug: folder}, use_git=use_git)
    if use_git and ms.something_to_send(hub_root, (ms.STORE, ms.RESOURCES)):
        messages += ms.publish_store(hub_root, host)
    return messages


def digest(text):
    import hashlib
    text = text.replace('\r\n', '\n').strip()
    return hashlib.sha256(text.encode('utf-8', errors='surrogateescape')).hexdigest()


def targets(hub_root, slug):
    path = registry_path(hub_root, slug)
    consumer = registry_lib.parse_registry(path) if path.is_file() else None
    mine = {c['name'].casefold() for c in consumer['private_categories']} if consumer else set()
    lines = ['always - every project on your machines']
    for name, count in sorted(categories(hub_root).items()):
        here = ', this project follows it' if name.casefold() in mine else ''
        lines.append(f'{name} - {count} resources{here}')
    lines.append('a new category - give its name')
    return lines


# ---------------------------------------------------------------------------------------------
# Core entries and checking online
# ---------------------------------------------------------------------------------------------

def followers(hub_root, category):
    out = []
    for path in sorted((Path(hub_root) / 'consumers').glob('*.md')):
        consumer = registry_lib.parse_registry(path)
        if consumer and category.casefold() in {c['name'].casefold()
                                                for c in consumer['private_categories']}:
            out.append(path.stem)
    return out


def subject_projects(hub_root, category):
    """The projects that load this category's essential entries."""
    return [slug for slug in followers(hub_root, category) if category.casefold() in
            {n.casefold() for n in shared_copy.subjects(hub_root, slug)}]


def load_offer(hub_root, category, slug=None):
    """What is still needed for this category's essential entries to load in full."""
    if slug and slug != ms.HUB_SLUG and registry_path(hub_root, slug).is_file():
        if category not in shared_copy.followed_categories(hub_root, slug):
            return [f'[OFFER-FOLLOW] {slug} does not follow {category}, so it receives none of it. '
                    'Offer to follow it and make it the subject.']
        if category not in shared_copy.subjects(hub_root, slug):
            return [f'[OFFER-SUBJECT] {slug} follows {category} but it is not its subject, so this '
                    'is not loaded in full there. Offer to make it the subject.']
    if not subject_projects(hub_root, category):
        return [f'[NOT-LOADED] No project has {category} as its subject, so its essential entries '
                'load in full nowhere. Ask which project should follow it and take it as subject.']
    return []


def core(hub_root, action, file=None, yes=False, project=None):
    settings = shared_copy.settings(hub_root)
    found = shared_copy.entries(hub_root) or {}
    size = {f: len(ms.read_text(Path(hub_root) / ms.RESOURCES / f).split()) for f in found}
    chosen = [f for f in sorted(shared_copy.essentials(hub_root)) if f in found]
    if action == 'list':
        lines = [f'core: {f} ({found[f][1]}, {size[f]} words; loaded in: '
                 f'{", ".join(subject_projects(hub_root, found[f][1])) or "no project"})'
                 for f in chosen]
        return lines or ['No core entries.']
    if file not in found:
        raise Refused(f'No active shared resource file named {file}.')
    added = [f for f in settings.get('core', []) if f != file]
    removed = [f for f in settings.get('not_core', []) if f != file]
    if action == 'add':
        category = found[file][1]
        if not category or category.casefold() == shared_copy.ALWAYS:
            raise Refused('A core entry needs an ordinary category; "Always loaded" already loads '
                          'in full.')
        total = sum(size[f] for f in set(chosen) | {file} if found[f][1] == category)
        lines = [f'{file}: {size[file]} words, loaded in full at every session in: '
                 f'{", ".join(subject_projects(hub_root, category)) or "no project yet"}. '
                 f'Core entries of {category} would then total {total} words, not counting files '
                 'they load.']
        lines += load_offer(hub_root, category, project)
        if not yes:
            return lines + ['(preview: nothing written; --yes to apply)']
        settings['core'], settings['not_core'] = sorted(added + [file]), removed
    else:
        lines = [f'{file} is no longer core.']
        settings['core'], settings['not_core'] = added, sorted(removed + [file])
    shared_copy.write_settings(hub_root, settings)
    return lines


def online_check(hub_root, category, on):
    settings = shared_copy.settings(hub_root)
    name = known_category(hub_root, category)
    have = [c for c in settings.get('checked_online', []) if c.casefold() != name.casefold()]
    settings['checked_online'] = have + ([name] if on else [])
    shared_copy.write_settings(hub_root, settings)
    return f'Checking {name} entries against online sources when used: {"yes" if on else "no"}'


# ---------------------------------------------------------------------------------------------
# Looking
# ---------------------------------------------------------------------------------------------

def hook_state(project, slug):
    """Whether the project's settings.json runs the sync hook."""
    path = Path(project) / '.claude' / 'settings.json'
    if slug == ms.HUB_SLUG:
        path = Path(project) / '.claude' / 'settings.local.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        commands = json.dumps(data.get('hooks', {}))
    except FileNotFoundError:
        return 'not installed'
    except (OSError, ValueError, AttributeError):
        return 'broken: settings cannot be read'
    return 'on' if 'memory_sync_hook' in commands else 'not installed'


def show(hub_root, host, claude, config, only=None):
    hub_root = Path(hub_root)
    found = shared_copy.entries(hub_root) or {}
    always = sorted(t for t, c, _ in found.values() if c.casefold() == shared_copy.ALWAYS)
    core_files = sorted(shared_copy.essentials(hub_root))
    checked = shared_copy.settings(hub_root).get('checked_online', [])
    on = ms.switched_on(config)
    lines = [f'Machine {host}: sync {"on" if on else "off (config.local.json)"}',
             f'Always loaded, in every project: {", ".join(always) or "nothing"}',
             'Categories: ' + (', '.join(f'{c} ({n}{", checked online" if c in checked else ""})'
                                         for c, n in sorted(categories(hub_root).items())) or 'none')]
    for slug, project in ms.connected_projects(hub_root, host).items():
        if only and slug != only:
            continue
        state = ('off for this project' if ms.excluded(hub_root, slug)
                 else 'off on this machine' if not on else hook_state(project, slug))
        followed = shared_copy.followed_categories(hub_root, slug)
        folder = ms.memory_folder(project, claude)
        files = ms.read_folder(folder)
        notes = [n for n in ms.split_copies(files)[0] if n != ms.INDEX]
        copies = [n for n in files if shared_copy.is_copy(n)
                  and not n.startswith(shared_copy.LIST_PREFIX)]
        about = shared_copy.subjects(hub_root, slug)
        in_core = [f for f in core_files if f in found and found[f][1] in followed
                   and found[f][1] in about]
        lines.append(f'{slug}: sync {state}; follows {", ".join(followed) or "no category"}; '
                     f'{"subject: " + ", ".join(about) + "; " if about else ""}'
                     f'{len(notes)} own notes; {len(copies)} shared resources'
                     + (f'; core: {", ".join(in_core)}' if in_core else ''))
        if only:
            lines += [f'  shared: {found[n[len(shared_copy.PREFIX):]][0]}' for n in sorted(copies)
                      if n[len(shared_copy.PREFIX):] in found]
            lines += [f'  own note: {n[:-3]}' for n in sorted(notes)]
            lines.append(f'  memory folder: {folder}')
    return lines


def memories(hub_root, host, claude):
    """Every note on this machine and in the hub, then pairs that look like the same point."""
    hub_root = Path(hub_root)
    notes = {}
    for folder in sorted((hub_root / ms.STORE).glob('*')):
        if folder.is_dir() and not folder.name.startswith(('.', '_conflicts')):
            for name, text in ms.read_folder(folder).items():
                notes[(folder.name, name)] = text
    for slug, project in ms.connected_projects(hub_root, host).items():
        for name, text in ms.split_copies(ms.read_folder(ms.memory_folder(project, claude)))[0].items():
            notes[(slug, name)] = text
    notes = {k: v for k, v in notes.items() if k[1] != ms.INDEX}
    described, words = [], {}
    for (slug, name), text in sorted(notes.items()):
        m = re.search(r'^description:[ \t]*(.*?)[ \t]*$', text, re.M)
        about = m.group(1).strip('"') if m else ''
        described.append(f'{slug}/{name[:-3]}: {about}')
        words[(slug, name)] = {w for w in re.findall(r'[a-z]{4,}', f'{name} {about}'.casefold())}
    keys = sorted(words)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            both, either = words[a] & words[b], words[a] | words[b]
            if a[0] != b[0] and either and (a[1] == b[1] or len(both) / len(either) >= 0.3):
                described.append(f'[SIMILAR] {a[0]}/{a[1][:-3]}  ~  {b[0]}/{b[1][:-3]}')
    return described or ['No memory notes.']


def originals(hub_root):
    hub_root = Path(hub_root)
    lines = []
    for file, (title, category, _) in sorted((shared_copy.entries(hub_root) or {}).items()):
        who = ('every project' if category.casefold() == shared_copy.ALWAYS
               else ', '.join(followers(hub_root, category)) if category else '')
        lines.append(f'{title} | {category or "no category"} | {hub_root / ms.RESOURCES / file} | '
                     f'{who or "NO PROJECT RECEIVES IT: lost with the hub folder unless pushed"}')
    private = hub_root / 'toolkit_private'
    if private.is_dir():
        lines.append(f'Private tools in the hub: {private}')
    return lines or ['No shared resources.']


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='command', required=True)
    for name in ('show', 'targets', 'share', 'follow', 'unfollow', 'subject', 'sync', 'core', 'online-check',
                 'memories', 'originals', 'cloud', 'host', 'ignore'):
        p = sub.add_parser(name)
        if name in ('show', 'targets', 'share', 'follow', 'unfollow', 'subject', 'sync', 'core', 'cloud'):
            p.add_argument('--project', required=name not in ('show', 'core'))
        if name == 'share':
            p.add_argument('--note', required=True)
            p.add_argument('--to', required=True)
            p.add_argument('--description')
            p.add_argument('--dry-run', action='store_true')
            p.add_argument('--defines', choices=('yes', 'no'), default='no',
                           help='for a new category: whether it can define a project')
        if name in ('follow', 'unfollow', 'subject', 'online-check'):
            p.add_argument('--category', required=True)
        if name in ('subject', 'sync', 'online-check'):
            p.add_argument('--state', choices=('on', 'off'), required=True)
        if name == 'share':
            p.add_argument('--essential', choices=('yes', 'no'), default='no')
        if name == 'share':
            p.add_argument('--tool-path')
            p.add_argument('--kind', choices=('tool', 'reference'), default='tool')
        if name in ('host', 'ignore'):
            p.add_argument('file')
        if name == 'host':
            p.add_argument('--path', required=True)
        if name == 'ignore':
            p.add_argument('--project', required=True)
        if name == 'core':
            p.add_argument('action', choices=('list', 'add', 'remove'))
            p.add_argument('file', nargs='?')
            p.add_argument('--yes', action='store_true')
    args = ap.parse_args()

    toolkit = Path(__file__).resolve().parent.parent
    hub_root = toolkit.parent
    config = config_lib.get_shared_config(toolkit)
    host, claude = config['host_id'], ms.claude_dir()
    try:
        if args.command == 'show':
            lines = show(hub_root, host, claude, config, args.project)
        elif args.command == 'targets':
            lines = targets(hub_root, args.project)
        elif args.command == 'share':
            if not ms.switched_on(config):
                raise Refused('Sync is off on this machine.')
            lines = share(hub_root, host, claude, args.project, args.note, args.to,
                          args.description, args.dry_run,
                          defines=args.defines == 'yes', essential=args.essential == 'yes',
                          tool_path=args.tool_path, kind=args.kind)
        elif args.command in ('follow', 'unfollow', 'subject', 'sync'):
            if args.command == 'sync':
                set_project_sync(hub_root, args.project, args.state == 'on')
                lines = [f'[{args.state.upper()}] sync for {args.project}']
            elif args.command == 'subject':
                lines = [set_subject(hub_root, args.project, args.category, args.state == 'on')]
            elif args.command == 'follow':
                before = {c.casefold() for c in
                          shared_copy.followed_categories(hub_root, args.project)}
                lines = [follow(hub_root, args.project, args.category)]
                if args.category.casefold() not in before:
                    lines += define_offer(hub_root, args.project, args.category)
            else:
                lines = [follow(hub_root, args.project, args.category, False)]
            projects = ms.connected_projects(hub_root, host)
            if args.project in projects and ms.switched_on(config):
                folder = ms.memory_folder(projects[args.project], claude)
                lines += ms.run_sync(hub_root, host, claude, {args.project: folder}, push=False)
            _publish(hub_root, host, [f'consumers/{args.project}.md'],
                     f'sharing: {args.command} ({args.project})', lines)
        elif args.command in ('core', 'online-check'):
            if args.command == 'core':
                lines = core(hub_root, args.action, args.file, args.yes, args.project)
            else:
                lines = [online_check(hub_root, args.category, args.state == 'on')]
            _publish(hub_root, host, [ms.RESOURCES], f'shared resources: {args.command}', lines)
        elif args.command == 'host':
            lines = [add_host(hub_root, host, args.file, args.path)]
            if ms.switched_on(config):
                folders = {s: ms.memory_folder(p, claude)
                           for s, p in ms.connected_projects(hub_root, host).items()}
                lines += ms.run_sync(hub_root, host, claude, folders, push=False)
            _publish(hub_root, host, [ms.RESOURCES], f'shared resources: {args.file} on a new machine',
                     lines)
        elif args.command == 'ignore':
            lines = [ignore_gap(hub_root, host, args.project, args.file)]
            _publish(hub_root, host, [f'consumers/{args.project}.md'],
                     f'sharing: ignore ({args.project})', lines)
        elif args.command == 'cloud':
            record = hub_root / ms.STORE / '.state' / f'cloud-{args.project}'
            ms.write_text(record, '')
            lines = [f'[RECORDED] {args.project}: cloud memory.']
            if not ms.cloud_memory_on(claude):
                lines.append('Tower Crane\'s own check sees no sign of it, so that check may be out '
                             'of date: worth telling the hub.')
        elif args.command == 'memories':
            lines = memories(hub_root, host, claude)
        else:
            lines = originals(hub_root)
    except Refused as e:
        print(f'[REFUSED] {e}')
        return 1
    print('\n'.join(lines))
    return 0


def _publish(hub_root, host, paths, message, lines):
    """Commit and push the hub files a setting changed; nothing to do is fine."""
    if not ms.git_publish.is_repo(hub_root):
        return
    result = ms.git_publish.publish(hub_root, message=f'{message} ({host})', paths=paths)
    if not result.ok:
        lines.append(f'[NOT-PUSHED] {result}')


if __name__ == '__main__':
    sys.exit(main())
