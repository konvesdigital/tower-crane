#!/usr/bin/env python3
"""
shared_resource_news.py - what changed in the hub's shared resources, as it matters to one project,
between a commit the project has already heard about and the hub's current one. Read-only.

An entry matters when the project uses it (a skill in the project names its file), follows its
category, or has never seen it. A change to an entry the project does not use is left out.
"""

import re
from pathlib import Path

import git_publish

FOLDER = 'shared_resources'
CATALOG = f'{FOLDER}/CATALOG.md'


def head(hub_root):
    out = git_publish._git(hub_root, ['rev-parse', 'HEAD'])
    return out.stdout.strip() if out.returncode == 0 else ''


def catalog_rows(text):
    """{name: (file name, category)} for the entries that are not archived."""
    rows = {}
    for line in (text or '').splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if not line.startswith('|') or len(cells) != 8 or cells[0] == 'Name' or set(cells[0]) <= {'-'}:
            continue
        name, _, file, category, _, _, _, status = cells
        if not status.startswith('Archived'):
            rows[name] = (file.strip('`'), category)
    return rows


def _stubs(project_root):
    texts = []
    for stub in sorted(Path(project_root).glob('.claude/skills/*/SKILL.md')):
        texts.append(stub.read_text(encoding='utf-8', errors='replace'))
    return texts


def news(hub_root, project_root, followed, since):
    """[(name, file, what)] for changes after `since`; `what` is 'updated' (an entry this project
    uses), 'added' (new, and already in reach here) or 'offered' (new, and not adopted)."""
    current = head(hub_root)
    if not since or not current or since == current:
        return []
    diff = git_publish._git(hub_root, ['diff', '--name-only', '-z', since, current, '--', FOLDER])
    changed = {Path(p).name for p in diff.stdout.split('\0') if p}
    now = catalog_rows(git_publish._git(hub_root, ['show', f'{current}:{CATALOG}']).stdout)
    before = catalog_rows(git_publish._git(hub_root, ['show', f'{since}:{CATALOG}']).stdout)
    stubs = _stubs(project_root)
    categories = set(followed)
    for text in stubs:
        categories.update(re.findall(r'^category:[ \t]*(\S.*?)[ \t]*$', text, re.M))
    out = []
    for name, (file, category) in now.items():
        uses = any(file in text for text in stubs) or (category and category in categories)
        if name not in before:
            out.append((name, file, 'added' if uses else 'offered'))
        elif uses and file in changed:
            out.append((name, file, 'updated'))
    return out
