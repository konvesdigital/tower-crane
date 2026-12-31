#!/usr/bin/env python3
"""Tests for the edges of shared-resource copies (header handling, long index) and for switching
sync off. Run: <python_launcher> tests/memory_sync/test_copy_edges.py  (exit 0 = all pass)."""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_shared_copy as s  # noqa: E402

ms, sc, check, has = s.ms, s.sc, s.check, s.has


def catalog_text(machine):
    return (machine.hub / 'shared_resources' / 'CATALOG.md').read_text(encoding='utf-8')


def test_header(tmp):
    one, two = s.setup(tmp)
    one.sync()
    s.edit(one, sc.SOURCE_LINE, 'Added on top.\n\n' + sc.SOURCE_LINE)
    one.sync()
    entry = s.source(one).decode()
    check('text above the header reaches the entry without it',
          'Added on top.' in entry and sc.SOURCE_LINE not in entry and 'tc_shared' not in entry, entry)

    copy = s.copy_of(one)
    (one.folder / s.COPY).write_text('Above everything.\n' + copy, encoding='utf-8')
    one.sync()
    entry = s.source(one).decode()
    check('text above the frontmatter carries none of it',
          'Above everything.' in entry and 'name: tc_shared' not in entry
          and sc.SOURCE_LINE not in entry, entry)

    s.edit(one, 'about seo', 'better trigger words')
    messages = one.sync()
    check('edited description goes to the catalog', 'better trigger words' in catalog_text(one)
          and has(messages, '[SHARED-SAVED]'), messages)
    check('and stays in the copy and the index', 'better trigger words' in s.copy_of(one)
          and 'better trigger words' in one.index(), one.index())
    two.sync()
    check('and reaches the other machine', 'better trigger words' in two.index(), two.index())


def test_long_index(tmp):
    one, two = s.setup(tmp)
    one.folder.mkdir(parents=True, exist_ok=True)
    own = ''.join(f'- [n{i}](n{i}.md) - x\n' for i in range(200))
    (one.folder / ms.INDEX).write_text('# Memory\n\n' + own, encoding='utf-8')
    for i in range(200):
        (one.folder / f'n{i}.md').write_text(f'note {i}\n', encoding='utf-8')
    one.sync()
    lines = one.index().splitlines()
    listed = one.folder / 'tc_shared_list_seo.md'
    check('a long index gets one line per category, on top',
          lines[2].startswith('- [SEO shared resources](tc_shared_list_seo.md)'), lines[:4])
    check('the list names each resource', listed.is_file() and f'({s.COPY})' in listed.read_text(),
          listed.is_file())
    check('no line per resource in the index', f'({s.COPY})' not in one.index())
    before = one.index()
    messages = one.sync()
    check('the next run changes nothing', one.index() == before
          and not has(messages, '[SHARED-REMOVED]'), messages)


def test_off(tmp):
    one, two = s.setup(tmp)
    one.save('alpha', 'own memory')
    one.sync()
    check('set up: stamp, copy, rules', 'tc_saved_host' in one.read('alpha') and s.copy_of(one)
          and s.rules(one))
    messages = ms.turn_off(one.hub, one.claude)
    check('off removes the copy and its line', s.copy_of(one) is None and s.COPY not in one.index(),
          messages)
    check('off removes the "Always loaded" file', s.rules(one) is None, messages)
    check('off removes the header lines and keeps the note',
          'own memory' in one.read('alpha') and 'tc_saved' not in one.read('alpha'),
          one.read('alpha'))
    check('the hub keeps its copy', (one.hub / 'memory' / 'proj' / 'alpha.md').is_file())
    check('a second call does nothing', ms.turn_off(one.hub, one.claude) == [])
    one.sync()
    check('on again: everything comes back', s.copy_of(one) and s.rules(one)
          and 'tc_saved_host' in one.read('alpha'))


if __name__ == '__main__':
    for case in (test_header, test_long_index, test_off):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            case(tmp)
    print(f'{len(s.t.FAILS)} failure(s)')
    sys.exit(1 if s.t.FAILS else 0)
