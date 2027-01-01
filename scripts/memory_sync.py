#!/usr/bin/env python3
"""
memory_sync.py - copies Claude Code memory between this machine and the hub. Memory stays where
Claude Code puts it; the hub's `memory\\<project>\\` folders are where the copies of different
machines meet. hooks\\memory_sync_hook.py and a connected project's `checkpoint` run it.

Each project is compared three ways: this machine's memory folder, the hub's copy, and a record of
what was last synced here (`memory\\.state\\`, never committed). The record tells a new note from one
deleted on the other side. Without a record the run only adds and merges; it never deletes.

  changed on one side          copied to the other
  changed on both              the newer wins, the older is kept in memory\\_conflicts\\, and you are told
  deleted here, edited there   the edit is kept, and you are told
  deleted, unchanged there     deleted there too - unless the whole folder emptied, the same note is
                               in another memory folder, or cloud memory looks to be on; then it is
                               held and reported (--confirm-deletions passes it on)

MEMORY.md is merged line by line, so no conflict markers reach the memory Claude reads.

Shared resources travel with the sync. Their clashes are merged line by line; where both sides
changed the same lines, GitHub's version stays and this machine's is kept in memory\\_conflicts\\.
CATALOG.md keeps both sides' rows. While a merge or rebase is open in the hub, nothing is synced.

Usage:
  <python_launcher> scripts\\memory_sync.py [--project SLUG] [--dry-run] [--no-git]
      [--confirm-deletions]
  <python_launcher> scripts\\memory_sync.py --find-stranded
  <python_launcher> scripts\\memory_sync.py --adopt DIR --project SLUG [--dry-run] [--no-git]
`_hub` is the hub's own memory. --dry-run writes nothing and runs no git command that changes
anything. Exit codes: 0 = done, 1 = something printed needs attention.
"""

import argparse
import base64
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config_lib  # noqa: E402
import git_publish  # noqa: E402
import registry_lib  # noqa: E402

HUB_SLUG = '_hub'
STORE = 'memory'
RESOURCES = 'shared_resources'
INDEX = 'MEMORY.md'
STAMP_KEYS = ('tc_saved_host', 'tc_saved_project')
LOOK = ' Ask Claude in a hub session to look into this.'
UNION_RULE = 'CATALOG.md merge=union\n'  # two machines adding rows keeps both
INDEX_WARN_LINES, INDEX_WARN_BYTES = 180, 22 * 1024  # Claude Code loads 200 lines / 25KB
LOCK_WAIT_SECONDS = 40  # shorter than any hook timeout

_STAMP_LINE = re.compile(r'^[ \t]*(tc_saved_host|tc_saved_project):[ \t]*(.*?)[ \t]*\n', re.M)
_FRONTMATTER = re.compile(r'\A---\n(.*?\n)---[ \t]*(\n|\Z)', re.S)
_ENTRY = re.compile(r'^\s*[-*]\s*\[[^\]]*\]\(([^)]+)\)')


# ---------------------------------------------------------------------------------------------
# Files and notes
# ---------------------------------------------------------------------------------------------

def read_text(path):
    data = Path(path).read_bytes().decode('utf-8', errors='surrogateescape')
    return data.replace('\r\n', '\n')


def write_text(path, text):
    """Write through a temporary file, so a reader never sees half a note."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tc_tmp')
    tmp.write_bytes(text.encode('utf-8', errors='surrogateescape'))
    os.replace(tmp, path)


def read_folder(folder):
    """{relative posix name: text} for every .md file under `folder`."""
    folder = Path(folder)
    if not folder.is_dir():
        return {}
    return {p.relative_to(folder).as_posix(): read_text(p)
            for p in sorted(folder.rglob('*.md')) if p.is_file()}


def get_stamp(text):
    return {k: v for k, v in _STAMP_LINE.findall(text or '')}


def strip_stamp(text):
    return _STAMP_LINE.sub('', text)


def apply_stamp(text, stamp):
    """`text` carrying `stamp` in its header. A note with no header is left as it is."""
    bare = strip_stamp(text)
    m = _FRONTMATTER.match(bare)
    if not m or not stamp:
        return bare
    lines = ''.join(f'{k}: {stamp[k]}\n' for k in STAMP_KEYS if k in stamp)
    return bare[:m.end(1)] + lines + bare[m.end(1):]


def same(a, b):
    """Whether two versions of a note say the same thing; the save stamp does not count."""
    if a is None or b is None:
        return a is b
    return strip_stamp(a) == strip_stamp(b)


# ---------------------------------------------------------------------------------------------
# MEMORY.md
# ---------------------------------------------------------------------------------------------

def index_items(text):
    """[(key, line)] - an entry line is keyed by the note it links to, a blank line by the line it
    follows, any other line by itself."""
    items, seen, previous = [], {}, None
    lines = (text or '').split('\n')
    if lines[-1] == '':
        lines.pop()
    for line in lines:
        m = _ENTRY.match(line)
        if m:
            key = ('entry', m.group(1))
        elif line.strip():
            key = ('text', line)
        else:
            key = ('blank', previous[1] if previous else '')
        previous = key
        seen[key] = seen.get(key, 0) + 1
        items.append((key + (seen[key],), line))
    return items


def merge_index(base, local, hub, local_newer, held, notes_local, notes_hub):
    """(new_local_text, new_hub_text). Same three-way rule as notes, one line at a time. A line for
    a held note is left as each side has it. A line whose note a side does not have is dropped from
    that side only if the note existed before."""
    b, l, h = (dict(index_items(t)) for t in (base, local, hub))
    order = [k for k, _ in index_items(local)]
    at = 0
    for key, _ in index_items(hub):  # a line only the hub has goes after the line it followed there
        if key in l:
            at = order.index(key) + 1
        else:
            order.insert(at, key)
            at += 1
    out_l, out_h = [], []
    for key in order:
        lv, hv, bv = l.get(key), h.get(key), b.get(key)
        name = key[1] if key[0] == 'entry' else None
        if name in held:
            if lv is not None:
                out_l.append(lv)
            if hv is not None:
                out_h.append(hv)
            continue
        if lv == hv:
            line = lv
        elif lv is None:
            line = hv if (bv is None or hv != bv) else None
        elif hv is None:
            line = lv if (bv is None or lv != bv) else None
        elif lv == bv:
            line = hv
        elif hv == bv:
            line = lv
        else:
            line = lv if local_newer else hv
        # A note that was deleted takes its line with it; a surviving note keeps one.
        if name and name in notes_local:
            line = line if line is not None else (lv or hv)
        elif name and bv is not None and name not in notes_hub:
            line = None
        if line is not None:
            out_l.append(line)
            out_h.append(line)
    return tuple(''.join(x + '\n' for x in out) for out in (out_l, out_h))


def split_copies(files):
    """(this project's memory, {name: text} of shared copies, the copies' MEMORY.md lines).
    Copies come from shared_resources\\ on each machine, so they are never synced as memory."""
    import shared_copy  # imports this module
    own = {n: t for n, t in files.items() if not shared_copy.is_copy(n)}
    copies = {n: t for n, t in files.items() if shared_copy.is_copy(n)}
    lines = []
    if INDEX in own:
        keep = []
        for key, line in index_items(own[INDEX]):
            (lines if key[0] == 'entry' and shared_copy.is_copy(key[1]) else keep).append(line)
        if lines:
            own[INDEX] = ''.join(x + '\n' for x in keep)
    return own, copies, lines


# ---------------------------------------------------------------------------------------------
# The comparison
# ---------------------------------------------------------------------------------------------

def plan_sync(base, local, hub, host, slug, local_time, hub_time, elsewhere=None,
              cloud=False, confirm_deletions=False, recorded=None):
    """Decide what each side should hold. `base`, `local`, `hub` are {name: text}; `base` is None
    when this machine has never synced the project. local_time / hub_time(name) give the age used
    only when both sides changed. elsewhere(text) names another memory folder holding the same note.
    recorded(name) says the hub's history holds the deletion, so an emptied hub copy is no accident.

    Returns (new_local, new_hub, new_base, kept, messages). `kept` is {name: older text} for
    conflicts. A name in new_base but missing from a side is a held deletion."""
    first = base is None
    base = base or {}
    new_local, new_hub, new_base, kept, messages = dict(local), dict(hub), {}, {}, []
    held = set()
    notes = sorted((set(base) | set(local) | set(hub)) - {INDEX})
    base_notes = [n for n in base if n != INDEX]
    emptied_local = bool(base_notes) and not any(n != INDEX for n in local)
    emptied_hub = bool(base_notes) and not any(n != INDEX for n in hub)

    for name in notes:
        b, l, h = base.get(name), local.get(name), hub.get(name)
        if l is not None and h is not None:
            if same(l, h):
                winner = h
            elif b is not None and same(l, b):
                winner = h
            elif b is not None and same(h, b):
                winner = l
            else:
                local_wins = local_time(name) >= hub_time(name)
                winner, loser = (l, h) if local_wins else (h, l)
                kept[name] = loser
                messages.append(f'[CONFLICT] {slug}/{name}: changed on both sides; kept the '
                                f'{"copy on this machine" if local_wins else "hub copy"} (newer). '
                                f'The other is in {STORE}/_conflicts/{slug}/.')
        elif l is None and h is None:
            continue
        else:
            present, gone_here = (h, True) if l is None else (l, False)
            if b is None:
                winner = present  # new on one side
            elif not same(present, b):
                winner = present
                messages.append(f'[KEPT] {slug}/{name}: deleted {"here" if gone_here else "elsewhere"}'
                                f' but edited {"elsewhere" if gone_here else "here"}; the edit is kept.')
            else:
                why = None
                if not confirm_deletions:
                    if (emptied_local if gone_here
                            else emptied_hub and not (recorded and recorded(name))):
                        why = 'every synced note is gone from that side'
                    elif cloud:
                        why = 'cloud memory looks to be on'
                    elif gone_here and elsewhere and elsewhere(present):
                        why = f'the same note is in {elsewhere(present)}'
                if why:
                    held.add(name)
                    new_base[name] = b
                    messages.append(f'[HELD] {slug}/{name}: missing '
                                    f'{"on this machine" if gone_here else "in the hub"}, not '
                                    f'deleted because {why}. --confirm-deletions deletes it.')
                else:
                    new_local.pop(name, None)
                    new_hub.pop(name, None)
                    # DELETED: removed here, passed to the hub. REMOVED: the reverse.
                    messages.append(f'[{"DELETED" if gone_here else "REMOVED"}] {slug}/{name}')
                continue

        # The stamp the hub already holds wins; a rewrite that dropped it gets it back.
        stamp = (get_stamp(h) or get_stamp(b) or get_stamp(l)
                 or {'tc_saved_host': host, 'tc_saved_project': slug})
        winner = apply_stamp(winner, stamp)
        if l is None:
            messages.append(f'[FROM HUB] {slug}/{name}')
        elif h is None:
            messages.append(f'[TO HUB] {slug}/{name}')
        elif not same(l, winner):
            messages.append(f'[FROM HUB] {slug}/{name} (updated)')
        elif not same(h, winner):
            messages.append(f'[TO HUB] {slug}/{name} (updated)')
        new_local[name] = new_hub[name] = new_base[name] = winner

    if first:
        by_body = {}
        for name, text in new_hub.items():
            if name != INDEX:
                by_body.setdefault(strip_stamp(text), []).append(name)
        for names in by_body.values():
            if len(names) > 1:
                messages.append(f'[DUPLICATE] {slug}: same text under {", ".join(sorted(names))}')

    if INDEX in local or INDEX in hub:
        newer = local_time(INDEX) >= hub_time(INDEX) if INDEX in local and INDEX in hub else True
        il, ih = merge_index(base.get(INDEX), local.get(INDEX), hub.get(INDEX), newer, held,
                             set(new_local), set(new_hub))
        new_local[INDEX], new_hub[INDEX], new_base[INDEX] = il, ih, ih
        lines, size = il.count('\n'), len(il.encode('utf-8', errors='surrogateescape'))
        if lines >= INDEX_WARN_LINES or size >= INDEX_WARN_BYTES:
            messages.append(f'[INDEX-FULL] {slug}: {INDEX} is {lines} lines / {size} bytes; Claude '
                            'Code loads only the first 200 lines or 25KB. Ask Claude to trim this '
                            'project\'s memory.')
    return new_local, new_hub, new_base, kept, messages


def apply_folder(folder, before, after):
    """Write what differs. A file that changed since `before` was read is left for the next run."""
    def unchanged(name):
        path = Path(folder) / name
        return (read_text(path) if path.is_file() else None) == before.get(name)

    for name, text in after.items():
        if before.get(name) != text and unchanged(name):
            write_text(Path(folder) / name, text)
    for name in before:
        if name not in after and unchanged(name):
            (Path(folder) / name).unlink()


# ---------------------------------------------------------------------------------------------
# Finding memory folders
# ---------------------------------------------------------------------------------------------

def claude_dir():
    return Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')


def folder_name(path):
    """Claude Code's name for a project's folder under projects\\ (observed, not documented)."""
    return re.sub(r'[^A-Za-z0-9]', '-', str(path))


def repo_root(path):
    """Claude Code keys memory on the git repository, so a folder inside one uses its root."""
    path = Path(path)
    if path.is_dir():
        top = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'],
                             capture_output=True, encoding='utf-8').stdout.strip()
        if top:
            return Path(top)
    return path


def transcript_cwd(project_dir):
    """The working folder recorded in a session transcript of this projects\\ entry, or None."""
    for transcript in Path(project_dir).glob('*.jsonl'):
        try:
            with open(transcript, encoding='utf-8', errors='replace') as f:
                for _, line in zip(range(50), f):
                    m = re.search(r'"cwd":("(?:[^"\\]|\\.)*")', line)
                    if m:
                        return json.loads(m.group(1))
        except OSError:
            continue
    return None


def _norm(path):
    return os.path.normcase(os.path.normpath(str(path)))


def memory_folder(project_path, claude):
    """The memory folder for a project on this machine: the expected name if it exists, else the
    one whose transcripts name this folder, else the expected name (not used here yet)."""
    root = repo_root(project_path)
    projects = Path(claude) / 'projects'
    expected = projects / folder_name(os.path.normpath(str(root)))
    if expected.is_dir() or not projects.is_dir():
        return expected / 'memory'
    for entry in projects.iterdir():
        cwd = transcript_cwd(entry) if entry.is_dir() else None
        if cwd and _norm(cwd) == _norm(root):
            return entry / 'memory'
    return expected / 'memory'


def all_memory_folders(claude):
    return sorted(p for p in (Path(claude) / 'projects').glob('*/memory') if p.is_dir())


def switched_on(config):
    """Sync is on unless this machine's config.local.json says "memory_sync": false."""
    return config.get('memory_sync') is not False


def set_switch(toolkit, on):
    """Record the setting in this machine's config.local.json, leaving the other keys as they are."""
    path = Path(toolkit) / 'config.local.json'
    config = json.loads(path.read_text(encoding='utf-8-sig'))
    if on:
        config.pop('memory_sync', None)
    else:
        config['memory_sync'] = False
    write_text(path, json.dumps(config, indent=2) + '\n')


def connected_projects(hub_root, host):
    """{slug: project path} for the hub and every consumer registered on this host."""
    found = {HUB_SLUG: Path(hub_root)}
    for reg in sorted((Path(hub_root) / 'consumers').glob('*.md')):
        consumer = registry_lib.parse_registry(reg)
        path = registry_lib.host_path(consumer, host) if consumer else None
        if path and Path(path).is_dir():
            found[reg.stem] = Path(path)
    return found


def excluded(hub_root, slug):
    """Whether this project's registry entry says `memory_sync: off`."""
    path = Path(hub_root) / 'consumers' / f'{slug}.md'
    try:
        return bool(re.search(r'^memory_sync:[ \t]*off\b', read_text(path), re.M))
    except OSError:
        return False


def has_synced(hub_root, slug):
    state = Path(hub_root) / STORE / '.state'
    return (state / f'{slug}.json').is_file() or (state / f'copies-{slug}.json').is_file()


def cloud_memory_on(claude):
    """An undocumented name, so a miss proves nothing; a hit holds deletions back."""
    default = Path(claude) == Path.home() / '.claude'
    config = Path.home() / '.claude.json' if default else Path(claude) / '.claude.json'
    try:
        return '"memoryMoveYes"' in config.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return False


# ---------------------------------------------------------------------------------------------
# The hub side
# ---------------------------------------------------------------------------------------------

def _git(repo, *args):
    return git_publish._git(repo, list(args))


def _try_lock(handle):
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def lock(store):
    """One sync at a time on this machine. The operating system releases the lock if the process is
    killed, as Claude Code does to a hook still running when a session ends."""
    path = store / '.state' / 'lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a+b') as handle:
        deadline = time.time() + LOCK_WAIT_SECONDS
        while not _try_lock(handle):
            if time.time() > deadline:
                raise RuntimeError(f'another memory sync is still running ({path})')
            time.sleep(0.1)
        yield  # closing the file releases the lock


def prepare_store(store):
    for name, text in (('.gitignore', '.state/\n*.tc_tmp\n'), ('.gitattributes', '* text eol=lf\n')):
        if not (store / name).exists():
            write_text(store / name, text)


def git_busy(hub_root):
    """A message when a merge, rebase or cherry-pick is open in the hub, else None. Someone is in the
    middle of it, so the sync must not commit into it, merge over it or abort it."""
    if not git_publish.is_repo(hub_root):
        return None
    git_dir = Path(_git(hub_root, 'rev-parse', '--absolute-git-dir').stdout.strip())
    if any((git_dir / n).exists() for n in
           ('MERGE_HEAD', 'rebase-merge', 'rebase-apply', 'CHERRY_PICK_HEAD', 'REVERT_HEAD')):
        return '[PULL-BLOCKED] a merge or rebase is open in the hub, so nothing was synced.'
    return None


def merge_lines(base, ours, theirs):
    """The three versions merged, or None when both sides changed the same or adjacent lines."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = [Path(tmp) / n for n in ('ours', 'base', 'theirs')]
        for path, text in zip(paths, (ours, base, theirs)):
            write_text(path, text.rstrip('\n') + '\n')
        merged = subprocess.run(['git', 'merge-file', '-p'] + [str(p) for p in paths],
                                capture_output=True)
    if merged.returncode != 0:
        return None
    return merged.stdout.decode('utf-8', errors='surrogateescape').replace('\r\n', '\n')


def commit_store(hub_root, folder=STORE, message='memory sync'):
    """Commit memory files on this machine; a merge refuses to run over uncommitted ones."""
    if folder == STORE and (Path(hub_root) / STORE).is_dir():
        prepare_store(Path(hub_root) / STORE)  # this machine's state must be ignored first
    rules = Path(hub_root) / RESOURCES / '.gitattributes'
    if folder == RESOURCES and rules.parent.is_dir() and not rules.exists():
        write_text(rules, UNION_RULE)
    if (git_publish.is_repo(hub_root)
            and _git(hub_root, 'status', '--porcelain', '--', folder).stdout.strip()):
        _git(hub_root, 'add', '--', folder)
        _git(hub_root, 'commit', '-m', message, '--', folder)


def pull_hub(hub_root, fetch=True):
    """Merge origin's commits into the hub. A clash inside memory\\ is resolved here (newer wins,
    older kept); any other clash aborts the merge. Returns messages."""
    if not (git_publish.is_repo(hub_root) and git_publish.has_origin(hub_root)):
        return []
    if git_busy(hub_root):
        return [git_busy(hub_root)]
    branch = git_publish.current_branch(hub_root)
    if not branch:
        return ['[PULL-BLOCKED] the hub is on a detached HEAD; synced with the copy on disk.']
    commit_store(hub_root)
    commit_store(hub_root, RESOURCES, 'shared resources')  # a merge refuses to run over these
    if fetch and _git(hub_root, 'fetch', 'origin').returncode != 0:
        return ['[OFFLINE] could not fetch; synced with the hub copy on disk.']
    if not git_publish.ahead_behind(hub_root, branch)[1]:
        return []
    merge = _git(hub_root, 'merge', '--no-edit', f'origin/{branch}')
    if merge.returncode == 0:
        return []
    clashes = _git(hub_root, 'diff', '--name-only', '-z', '--diff-filter=U').stdout.split('\0')
    clashes = [c for c in clashes if c]
    if not clashes or any(not c.startswith((STORE + '/', RESOURCES + '/')) for c in clashes):
        _git(hub_root, 'merge', '--abort')
        return [f'[PULL-BLOCKED] origin/{branch} could not be merged; synced with the copy on disk. '
                + (merge.stderr.strip() or merge.stdout.strip())]
    messages = [resolve_clash(Path(hub_root), c, branch) for c in clashes]
    done = _git(hub_root, 'commit', '--no-edit')
    if done.returncode != 0:
        _git(hub_root, 'merge', '--abort')
        return [f'[PULL-BLOCKED] the merge could not be committed: {done.stderr.strip()}']
    return messages


def resolve_clash(hub_root, path, branch):
    def stage(n):
        r = subprocess.run(['git', '-C', str(hub_root), 'show', f':{n}:{path}'], capture_output=True)
        if r.returncode != 0:
            return None
        return r.stdout.decode('utf-8', errors='surrogateescape').replace('\r\n', '\n')

    def when(ref):
        out = _git(hub_root, 'log', '-1', '--format=%ct', ref, '--', path).stdout.strip()
        return int(out or 0)

    base, ours, theirs = stage(1), stage(2), stage(3)
    ours_newer = when('HEAD') >= when(f'origin/{branch}')
    if ours is None or theirs is None:  # edited on one side, deleted on the other
        write_text(hub_root / path, ours if theirs is None else theirs)
        note = f'[KEPT] {path}: deleted on one machine, edited on another; the edit is kept.'
        if path.startswith(RESOURCES + '/'):
            note += ' If it should be gone, ask Claude to remove it in the hub.'
    elif path.startswith(RESOURCES + '/'):
        merged = None if base is None else merge_lines(base, ours, theirs)
        if merged is not None:
            write_text(hub_root / path, merged)
            note = f'[SHARED-MERGED] {path}: both machines\' changes are kept.'
        else:
            write_text(hub_root / path, theirs)
            saved = keep_older(hub_root / STORE, RESOURCES, Path(path).name, ours)
            _git(hub_root, 'add', '--', f'{STORE}/_conflicts')
            note = (f'[SHARED-CONFLICT] {path}: changed on two machines in the same place. The '
                    f'version from GitHub is kept. Your version is saved at {saved}. Ask Claude to '
                    'reapply your change.')
    elif Path(path).name == INDEX:
        names = {k[1] for t in (ours, theirs) for k, _ in index_items(t) if k[0] == 'entry'}
        write_text(hub_root / path,
                   merge_index(base, ours, theirs, ours_newer, set(), names, names)[1])
        note = f'[MERGED] {path}'
    else:
        winner, loser = (ours, theirs) if ours_newer else (theirs, ours)
        write_text(hub_root / path, winner)
        slug, name = path.split('/', 2)[1:]
        keep_older(hub_root / STORE, slug, name, loser)
        _git(hub_root, 'add', '--', f'{STORE}/_conflicts')
        note = f'[CONFLICT] {path}: changed on two machines; newer kept, older in {STORE}/_conflicts/.'
    _git(hub_root, 'add', '--', path)
    return note


def keep_older(store, slug, name, text):
    target = store / '_conflicts' / slug / f'{time.strftime("%Y%m%d-%H%M%S")}_{name.replace("/", "_")}'
    write_text(target, text)
    return target


def hub_file_time(hub_root, path, use_git):
    """When the hub copy was last changed: its commit time (a checkout resets the file's own
    time), or the file's time while it is uncommitted."""
    if use_git:
        rel = path.relative_to(hub_root).as_posix()
        if not _git(hub_root, 'status', '--porcelain', '--', rel).stdout.strip():
            out = _git(hub_root, 'log', '-1', '--format=%ct', '--', rel).stdout.strip()
            if out:
                return int(out)
    return path.stat().st_mtime


def deletion_recorded(hub_root, path):
    """Whether the last commit touching this hub file removed it."""
    rel = path.relative_to(hub_root).as_posix()
    last = _git(hub_root, 'log', '-1', '--format=', '--name-status', '--no-renames', '--', rel)
    return last.stdout.strip().startswith('D')


def _pack(files):
    return {n: base64.b64encode(t.encode('utf-8', errors='surrogateescape')).decode('ascii')
            for n, t in files.items()}


def _unpack(files):
    return {n: base64.b64decode(t).decode('utf-8', errors='surrogateescape')
            for n, t in files.items()}


def sync_project(hub_root, host, slug, folder, claude, dry_run=False, confirm_deletions=False):
    hub_root, folder = Path(hub_root), Path(folder)
    store = hub_root / STORE
    target = store / slug
    state_path = store / '.state' / f'{slug}.json'
    base = None
    if state_path.is_file():
        record = json.loads(state_path.read_text(encoding='utf-8'))
        if record.get('folder') == str(folder):  # a different folder has no history: add only
            base = _unpack(record['files'])
    everything, hub = read_folder(folder), read_folder(target)
    local, copies, copy_lines = split_copies(everything)
    if local.get(INDEX) == '' and INDEX not in hub and INDEX not in (base or {}):
        del local[INDEX]  # an index holding only shared copies is not this project's memory
    use_git = git_publish.is_repo(hub_root)

    others = None

    def elsewhere(text):
        nonlocal others
        if others is None:
            others = {strip_stamp(t): str(f) for f in all_memory_folders(claude) if f != folder
                      for n, t in split_copies(read_folder(f))[0].items() if n != INDEX}
        return others.get(strip_stamp(text))

    new_local, new_hub, new_base, kept, messages = plan_sync(
        base, local, hub, host, slug,
        lambda n: (folder / n).stat().st_mtime,
        lambda n: hub_file_time(hub_root, target / n, use_git),
        elsewhere, cloud_memory_on(claude) or (store / '.state' / f'cloud-{slug}').is_file(),
        confirm_deletions,
        (lambda n: deletion_recorded(hub_root, target / n)) if use_git else None)
    if not dry_run:
        for name, text in kept.items():
            keep_older(store, slug, name, text)
        apply_folder(target, hub, new_hub)
        after = {**new_local, **copies}
        if copy_lines:
            import shared_copy
            after[INDEX] = shared_copy.index_with(after.get(INDEX, ''), copy_lines,
                                                  shared_copy.copies_on_top(everything[INDEX]))
        apply_folder(folder, everything, after)
        if new_base:
            write_text(state_path, json.dumps({'folder': str(folder), 'files': _pack(new_base)}))
        elif state_path.is_file():
            state_path.unlink()
    return messages


def run_sync(hub_root, host, claude, projects, dry_run=False, use_git=True,
             confirm_deletions=False, pull=True, push=True):
    """Pull, sync each {slug: memory folder}, commit and push. Returns messages. Without `pull`,
    only what was already fetched is merged; without `push`, the commit stays on this machine."""
    import shared_copy  # imports this module
    hub_root = Path(hub_root)
    store = hub_root / STORE
    messages = []
    if use_git and not dry_run and git_busy(hub_root):
        return [git_busy(hub_root)]
    with (contextlib.nullcontext() if dry_run else lock(store)):
        if not dry_run:
            if use_git:
                messages += pull_hub(hub_root, fetch=pull)
            prepare_store(store)
        paths = connected_projects(hub_root, host)
        for slug, folder in projects.items():
            try:
                if excluded(hub_root, slug):  # switched off for this project: put it back once
                    if has_synced(hub_root, slug):
                        messages += release_project(hub_root, slug, folder, dry_run,
                                                    paths.get(slug))
                    continue
                messages += sync_project(hub_root, host, slug, folder, claude, dry_run,
                                         confirm_deletions)
                messages += shared_copy.sync_copies(
                    hub_root, slug, folder, shared_copy.followed_categories(hub_root, slug),
                    dry_run, paths.get(slug), host)
            except (OSError, ValueError, KeyError) as e:  # one project must not stop the rest
                messages.append(f'[FAILED] {slug}: {e}.{LOOK}')
        messages += release_disconnected(hub_root, host, projects, dry_run)
        try:
            messages += shared_copy.write_rules(hub_root, claude, dry_run)
        except (OSError, ValueError) as e:
            messages.append(f'[FAILED] always-loaded file: {e}.{LOOK}')
        if use_git and not dry_run:
            if not push:
                commit_store(hub_root)
            elif something_to_send(hub_root):
                messages += publish_store(hub_root, host)
    return messages


def release_project(hub_root, slug, folder, dry_run=False, project=None):
    """Take one project out of the sync on this machine: remove its shared-resource copies (an
    edited one is kept in _conflicts) and forget what was last synced, so connecting again only
    adds and merges. Its own memory and the hub's copy of it stay. Call under lock()."""
    import shared_copy  # imports this module
    project = project or connected_projects(hub_root, _host_of(hub_root)).get(slug)
    messages = shared_copy.sync_copies(hub_root, slug, folder, [], dry_run, project)
    if not dry_run:
        for name, text in read_folder(folder).items():  # the header lines the sync added
            if name != INDEX and strip_stamp(text) != text:
                write_text(Path(folder) / name, strip_stamp(text))
        state = Path(hub_root) / STORE / '.state'
        for name in (f'{slug}.json', f'seen-{slug}', f'notices-{slug}.txt', f'carried-{slug}.txt',
                     f'own-{slug}.json'):
            (state / name).unlink(missing_ok=True)
    return messages


def _host_of(hub_root):
    try:
        return json.loads((Path(hub_root) / 'toolkit' / 'config.local.json')
                          .read_text(encoding='utf-8-sig'))['host_id']
    except (OSError, ValueError, KeyError):
        return ''


def release_disconnected(hub_root, host, skip=(), dry_run=False):
    """Release every project this machine still holds copies for but is no longer connected to,
    which is how a disconnect made on another machine reaches this one. Call under lock()."""
    hub_root, messages = Path(hub_root), []
    for record in sorted((hub_root / STORE / '.state').glob('copies-*.json')):
        slug = record.stem[len('copies-'):]
        if slug in skip:
            continue
        registry = hub_root / 'consumers' / f'{slug}.md'
        if registry.is_file():
            consumer = registry_lib.parse_registry(registry)
            if consumer is None or host in consumer['hosts']:  # unreadable: leave it alone
                continue
        try:
            folder = Path(json.loads(record.read_text(encoding='utf-8'))['folder'])
            if folder.is_dir():
                messages += release_project(hub_root, slug, folder, dry_run)
            elif not dry_run:
                record.unlink()
        except (OSError, ValueError, KeyError) as e:
            messages.append(f'[FAILED] {slug}: {e}.{LOOK}')
    return messages


def disconnect_project(hub_root, host, claude, slug, project_path, sync=True):
    """For `disconnect project`, before the registry entry goes: send this project's edits a last
    time, then release it. Returns messages."""
    hub_root = Path(hub_root)
    store = hub_root / STORE
    record = store / '.state' / f'copies-{slug}.json'
    held = (store / slug).is_dir() or record.is_file()
    if not held:  # never synced here
        return []
    folder = memory_folder(project_path, claude)
    if record.is_file():
        folder = Path(json.loads(record.read_text(encoding='utf-8'))['folder'])
    if not folder.is_dir():
        return []
    messages = []
    if sync:
        messages += run_sync(hub_root, host, claude, {slug: folder})
    with lock(store):
        messages += release_project(hub_root, slug, folder, project=project_path)
    return messages


def uninstall(hub_root, host, claude, sync=True):
    """For `uninstall`, after the projects are disconnected and while the hub's remote is still
    set: send the hub's own memory a last time, forget what was synced, and remove the "every
    project" file. Memory folders stay. Returns messages."""
    import shared_copy  # imports this module
    hub_root = Path(hub_root)
    store = hub_root / STORE
    if not store.is_dir():  # never synced here
        return []
    folder = memory_folder(hub_root, claude)
    messages = []
    if sync and (store / HUB_SLUG).is_dir() and folder.is_dir():
        messages += run_sync(hub_root, host, claude, {HUB_SLUG: folder})
    with lock(store):
        if folder.is_dir():
            messages += release_project(hub_root, HUB_SLUG, folder)
        messages += shared_copy.remove_rules(hub_root, claude)
    return messages


def turn_off(hub_root, claude):
    """Sync is switched off on this machine: take back everything it put into memory folders and
    the "Always loaded" file. Memory notes and the hub's copies stay. Returns messages, [] when
    there was nothing left to take back, so hooks may call it every time."""
    import shared_copy  # imports this module
    hub_root = Path(hub_root)
    state = hub_root / STORE / '.state'
    if not state.is_dir():
        return []
    records = [p for p in state.glob('*.json')
               if p.name != 'rules.json' and not p.name.startswith(('copies-', 'own-'))]
    records += list(state.glob('copies-*.json'))
    if not records and not (state / 'rules.json').is_file():
        return []
    messages, folders = [], {}
    with lock(hub_root / STORE):
        for record in records:
            slug = record.stem[len('copies-'):] if record.name.startswith('copies-') else record.stem
            try:
                folders[slug] = Path(json.loads(record.read_text(encoding='utf-8'))['folder'])
            except (OSError, ValueError, KeyError):
                record.unlink(missing_ok=True)
        for slug, folder in folders.items():
            if folder.is_dir():
                messages += release_project(hub_root, slug, folder)
        messages += shared_copy.remove_rules(hub_root, claude)
    return messages


def something_to_send(hub_root, folders=(STORE,)):
    """Uncommitted files in `folders`, or a commit origin did not have when last fetched."""
    if not git_publish.is_repo(hub_root):
        return False
    if _git(hub_root, 'status', '--porcelain', '--', *folders).stdout.strip():
        return True
    branch = git_publish.current_branch(hub_root)
    return bool(branch and git_publish.has_origin(hub_root)
                and git_publish.ahead_behind(hub_root, branch)[0])


def save_from_project(hub_root, host, claude, project_root):
    """A connected project's `checkpoint`: send what the hub holds for later - memory and shared
    resources. Returns (sent, messages); (False, []) when there is nothing to send or the folder is
    not a project connected to this hub. Memory is copied only for a project that already syncs,
    so this never starts syncing one."""
    hub_root = Path(hub_root)
    here = _norm(repo_root(project_root))
    slug = next((s for s, p in connected_projects(hub_root, host).items()
                 if s != HUB_SLUG and _norm(repo_root(p)) == here), None)
    if not slug or not git_publish.is_repo(hub_root):
        return False, []
    messages = []
    if git_busy(hub_root):
        return False, [git_busy(hub_root)]
    if (hub_root / STORE / slug).is_dir():
        messages += run_sync(hub_root, host, claude, {slug: memory_folder(project_root, claude)},
                             pull=False, push=False)
    if (hub_root / RESOURCES).is_dir():
        commit_store(hub_root, RESOURCES, 'shared resources')
    if not something_to_send(hub_root, (STORE, RESOURCES)):
        return False, messages
    sent = publish_store(hub_root, host)
    return not any(m.startswith(('[NOT-PUSHED]', '[PULL-BLOCKED]')) for m in sent), messages + sent


def publish_store(hub_root, host):
    messages = []

    def again(repo):
        """Another machine pushed during this run: merge its commits, then push once more."""
        found = pull_hub(repo)
        messages.extend(found)
        if any(m.startswith(('[PULL-BLOCKED]', '[OFFLINE]')) for m in found):
            return False
        return git_publish._push(repo, git_publish.current_branch(repo)).returncode == 0

    result = git_publish.publish(hub_root, message=f'memory sync ({host})', paths=[STORE],
                                 reconcile=again)
    if result.ok:
        return messages
    if result.kind == 'no-write-access':  # git_publish's advice is for the toolkit repo
        return messages + ['[NOT-PUSHED] no write access to the hub\'s remote (HTTP 403). The commit '
                           'is kept on this machine; the next sync retries. If this repeats, ask Claude in a '
                           'hub session.']
    return messages + [f'[NOT-PUSHED] {result} Your change is saved on this machine. If this '
                       'repeats, ask Claude in a hub session.']


# ---------------------------------------------------------------------------------------------
# Stranded folders
# ---------------------------------------------------------------------------------------------

def find_stranded(claude, connected_folders):
    """Memory folders holding notes that belong to no connected project."""
    known = {_norm(f) for f in connected_folders}
    out = []
    for folder in all_memory_folders(claude):
        notes = [n for n in split_copies(read_folder(folder))[0] if n != INDEX]
        if notes and _norm(folder) not in known:
            out.append((folder, len(notes), transcript_cwd(folder.parent)))
    return out


def adopt(hub_root, host, claude, slug, source, dry_run=False, use_git=True):
    """Add a stranded folder's notes to a project's hub copy. Adds only: a name the hub already
    holds with different text is kept beside it in _conflicts, and the source is left as it is."""
    hub_root = Path(hub_root)
    store, messages = hub_root / STORE, []
    found = split_copies(read_folder(source))[0]
    if not found:
        return [f'[FAILED] no notes in {source}']
    if use_git and not dry_run and git_busy(hub_root):
        return [git_busy(hub_root)]
    with (contextlib.nullcontext() if dry_run else lock(store)):
        if not dry_run:
            if use_git:
                messages += pull_hub(hub_root)
            prepare_store(store)
        hub = read_folder(store / slug)
        new_hub = dict(hub)
        stamp = {'tc_saved_host': host, 'tc_saved_project': slug}
        for name, text in found.items():
            if name == INDEX:
                continue
            if name not in hub:
                new_hub[name] = apply_stamp(text, get_stamp(text) or stamp)
                messages.append(f'[TO HUB] {slug}/{name}')
            elif not same(hub[name], text):
                messages.append(f'[CONFLICT] {slug}/{name}: the hub copy stays; the other is in '
                                f'{STORE}/_conflicts/{slug}/.')
                if not dry_run:
                    keep_older(store, slug, name, text)
        have = {k for k, _ in index_items(hub.get(INDEX))}
        extra = [line for k, line in index_items(found.get(INDEX))
                 if k[0] == 'entry' and k not in have and k[1] in new_hub]
        if extra:
            new_hub[INDEX] = hub.get(INDEX, '') + ''.join(x + '\n' for x in extra)
        for k, line in index_items(found.get(INDEX)):
            if k[0] == 'text' and k not in have:
                messages.append(f'[NOT-CARRIED] {slug}/{INDEX}: {line}')
        if not dry_run:
            apply_folder(store / slug, hub, new_hub)
            if use_git:
                messages += publish_store(hub_root, host)
    return messages


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--project', help=f'one project slug ({HUB_SLUG} = the hub); default: all')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--no-git', action='store_true', help='copy files only; no pull, commit or push')
    ap.add_argument('--confirm-deletions', action='store_true')
    ap.add_argument('--find-stranded', action='store_true')
    ap.add_argument('--off', action='store_true', help='switch sync off on this machine and put '
                    'memory folders back as they were')
    ap.add_argument('--on', action='store_true', help='switch sync back on')
    ap.add_argument('--adopt', metavar='DIR')
    args = ap.parse_args()

    toolkit = Path(__file__).resolve().parent.parent
    hub_root = toolkit.parent
    host = config_lib.get_shared_config(toolkit)['host_id']
    claude = claude_dir()
    if args.off or args.on:
        set_switch(toolkit, not args.off)
        for line in (turn_off(hub_root, claude) if args.off else []):
            print(line)
        print(f'[{"OFF" if args.off else "ON"}] memory and shared-resource sync on {host}. '
              + ('Your memory notes stay; what is already on GitHub stays there.' if args.off
                 else 'It starts with your next session.'))
        return 0
    projects = connected_projects(hub_root, host)
    folders = {slug: memory_folder(path, claude) for slug, path in projects.items()}

    if args.find_stranded:
        found = find_stranded(claude, folders.values())
        for folder, count, cwd in found:
            print(f'[STRANDED] {count} note(s) in {folder} (sessions ran in: {cwd or "unknown"})')
        print(f'{len(found)} memory folder(s) belong to no connected project.')
        return 0
    if args.project and args.project not in folders:
        print(f'[FAILED] {args.project} is not connected on {host}. Connected: {", ".join(folders)}')
        return 1
    if args.adopt:
        if not args.project:
            ap.error('--adopt needs --project')
        messages = adopt(hub_root, host, claude, args.project, args.adopt, args.dry_run,
                         not args.no_git)
    else:
        if args.project:
            folders = {args.project: folders[args.project]}
        messages = run_sync(hub_root, host, claude, folders, args.dry_run, not args.no_git,
                            args.confirm_deletions)
    for line in messages:
        print(line)
    if args.dry_run:
        print('(dry run: nothing written)')
    attention = ('[FAILED]', '[HELD]', '[NOT-PUSHED]', '[PULL-BLOCKED]')
    return 1 if any(m.startswith(attention) for m in messages) else 0


if __name__ == '__main__':
    sys.exit(main())
