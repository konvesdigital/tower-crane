#!/usr/bin/env python3
"""Tests for scripts/sharing.py and what it switches, on two temporary machines.
Run: <python_launcher> tests/memory_sync/test_sharing.py  (exit 0 = all pass)."""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_shared_copy as s  # noqa: E402
import sharing  # noqa: E402

ms, sc, check, has, git = s.ms, s.sc, s.check, s.has, s.git
NOTE = '---\nname: nofollow-rule\ndescription: "nofollow links still count"\nmetadata:\n  type: feedback\n---\n\nThe user said: "count them".\n'


def prepare(tmp):
    """Two machines with the project `proj`, which follows SEO, registered on both."""
    one, two = s.setup(tmp)
    project = Path(tmp) / 'proj-folder'
    project.mkdir()
    registry = ('# P\n\n```yaml\nname: P\nhosts:\n  ONE:\n    path: ' + project.as_posix()
                + '\n  TWO:\n    path: ' + project.as_posix()
                + '\nprivate_categories:\n  - category: SEO\n    since: 2026-01-01\n```\n')
    for machine, name in ((one, 'ONE'), (two, 'TWO')):
        machine.folder = ms.memory_folder(project, machine.claude)
        machine.folder.mkdir(parents=True, exist_ok=True)
    (one.hub / 'consumers' / 'proj.md').write_text(registry, encoding='utf-8')
    s.publish(one, 'register')
    git(two.hub, 'pull', '-q')
    return one, two, project


def run(machine):
    return ms.run_sync(machine.hub, machine.host, machine.claude, {'proj': machine.folder})


def add_note(machine, name='nofollow-rule'):
    (machine.folder / f'{name}.md').write_text(NOTE.replace('nofollow-rule', name), encoding='utf-8')
    with open(machine.folder / ms.INDEX, 'a', encoding='utf-8') as f:
        f.write(f'- [Nofollow rule]({name}.md) - nofollow links still count\n')


def refused(call):
    try:
        call()
    except sharing.Refused as e:
        return str(e)
    return ''


def test_share(tmp):
    one, two, project = prepare(tmp)
    add_note(one)
    run(one)
    run(two)
    check('before: the other machine has the note', (two.folder / 'nofollow-rule.md').is_file())
    share = lambda **kw: sharing.share(one.hub, one.host, one.claude, 'proj', 'nofollow-rule',
                                       'Design', **kw)
    check('dry run changes nothing', share(dry_run=True) and (one.folder / 'nofollow-rule.md').is_file())
    messages = share()
    entry = one.hub / 'shared_resources' / 'nofollow_rule.md'
    check('the entry holds the note', entry.is_file() and 'count them' in entry.read_text(), messages)
    check('the note is stored once', not (one.folder / 'nofollow-rule.md').exists()
          and not (one.hub / 'memory' / 'proj' / 'nofollow-rule.md').exists()
          and '(nofollow-rule.md)' not in one.index(), one.index())
    check('the project follows the new category and gets the copy',
          (one.folder / 'tc_shared_nofollow_rule.md').is_file()
          and 'category: Design' in (one.hub / 'consumers' / 'proj.md').read_text(), messages)
    run(two)
    check('the other machine swaps the note for the copy',
          not (two.folder / 'nofollow-rule.md').exists()
          and (two.folder / 'tc_shared_nofollow_rule.md').is_file(), two.index())
    check('a second share of the same name is refused', 'no memory note' in refused(share))


def test_share_always_and_paths(tmp):
    one, two, project = prepare(tmp)
    add_note(one)
    run(one)
    sharing.share(one.hub, one.host, one.claude, 'proj', 'nofollow-rule', 'always')
    check('"always" reaches the rules file', 'count them' in (s.rules(one) or ''), s.rules(one))
    check('and no memory copy', not (one.folder / 'tc_shared_nofollow_rule.md').exists())
    add_note(one, 'with-path')
    note = one.folder / 'with-path.md'
    note.write_text(note.read_text() + 'See C:\\Users\\someone\\x.py\n', encoding='utf-8')
    why = refused(lambda: sharing.share(one.hub, one.host, one.claude, 'proj', 'with-path', 'SEO'))
    check('a note naming a local path is refused and kept', 'path' in why and note.is_file(), why)


def test_tool_and_hosts(tmp):
    one, two, project = prepare(tmp)
    tool = Path(tmp) / 'SEO Tools' / 'Key Client'
    tool.mkdir(parents=True)
    add_note(one, 'keyword-tool')
    note = one.folder / 'keyword-tool.md'
    note.write_text(note.read_text() + f'Folder `{tool}`. Call `{tool}{chr(92)}api.py`, see {tool.as_posix()}/docs.\n',
                    encoding='utf-8')
    run(one)
    share = lambda **kw: sharing.share(one.hub, one.host, one.claude, 'proj', 'keyword-tool', 'SEO', **kw)
    check('a path is refused without --tool-path', '--tool-path' in refused(share))
    preview = share(tool_path=str(tool), dry_run=True)
    check('preview shows the entry and writes nothing', note.is_file() and '**Hosts:**' in preview[-1], preview)
    share(tool_path=str(tool))
    entry = one.hub / 'shared_resources' / 'keyword_tool.md'
    text = entry.read_text(encoding='utf-8')
    catalog = (one.hub / 'shared_resources' / 'CATALOG.md').read_text(encoding='utf-8')
    body = text.split('**Saved:**')[1]
    check('tool entry: path only under Hosts', '**Kind:** tool' in text and f'  ONE:\n    path: {tool}' in text
          and str(tool) not in body and tool.as_posix() not in body, text)
    check('files are named from the folder', '`api.py`' in body and ' docs.' in body, body)
    check('catalog row is a tool with the machine tag', '| tool | `keyword_tool.md`' in catalog
          and '[ONE only] ' in catalog, catalog)

    check('no gap on the machine that has it', not sc.host_gaps(one.hub, 'proj', 'ONE'))
    gaps = sc.host_gaps(one.hub, 'proj', 'TWO')
    check('gap on the other machine', [g[0] for g in gaps] == ['keyword_tool.md'], gaps)
    sys.path.insert(0, str(Path(sharing.__file__).parent.parent / 'hooks'))
    import memory_sync_hook as hook
    lines, context = hook.gap_offer(one.hub, 'TWO', 'proj')
    check('the session offers the three choices', 'Nofollow rule' in ''.join(lines)
          and 'host <file> --path' in context and 'ignore <file> --project proj' in context
          and 'decide later' in context, (lines, context))
    (one.folder / ms.INDEX).touch()
    event = {'hook_event_name': 'UserPromptSubmit', 'cwd': str(project), 'session_id': 'x1',
             'prompt': 'hello'}
    out = hook.handle(event, one.hub, 'TWO', one.claude) or {}
    check('first message carries the offer', 'Not set up on this machine' in out.get('systemMessage', ''), out)
    again = hook.handle(event, one.hub, 'TWO', one.claude) or {}
    check('a later message does not', 'Not set up' not in again.get('systemMessage', ''), again)
    sharing.ignore_gap(one.hub, 'TWO', 'proj', 'keyword_tool.md')
    check('nothing to offer once ignored', hook.gap_offer(one.hub, 'TWO', 'proj') == ([], ''))
    check('ignored gap is quiet', not sc.host_gaps(one.hub, 'proj', 'TWO'))
    check('ignoring is per machine', 'TWO/keyword_tool.md' in sc.ignored_gaps(one.hub, 'proj'))

    sharing.add_host(one.hub, 'TWO', 'keyword_tool.md', str(tool))
    text = entry.read_text(encoding='utf-8')
    catalog = (one.hub / 'shared_resources' / 'CATALOG.md').read_text(encoding='utf-8')
    check('second machine added to entry and tag', '  ONE:' in text and '  TWO:' in text
          and '[ONE, TWO] ' in catalog and '[ONE only]' not in catalog, (text, catalog))
    sharing.add_host(one.hub, 'TWO', 'keyword_tool.md', str(tool.parent))
    text = entry.read_text(encoding='utf-8')
    check('adding again replaces the path', text.count('  TWO:') == 1
          and f'    path: {tool.parent}\n' in text, text)
    check('a missing path is refused', 'not a full path' in refused(
        lambda: sharing.add_host(one.hub, 'TWO', 'keyword_tool.md', str(tool / 'nope'))))
    check('an entry for any machine is refused', 'any' in refused(
        lambda: sharing.with_host_path('**Kind:** reference\n**Hosts:** any\n', 'ONE', 'x')))


def test_follow_and_off(tmp):
    one, two, project = prepare(tmp)
    add_note(one)
    run(one)
    sharing.follow(one.hub, 'proj', 'software')
    run(one)
    check('follow adds that category', (one.folder / 'tc_shared_other.md').is_file())
    sharing.follow(one.hub, 'proj', 'SEO', on=False)
    run(one)
    check('unfollow removes its copies', not (one.folder / s.COPY).exists()
          and (one.folder / 'tc_shared_other.md').is_file())
    sharing.set_project_sync(one.hub, 'proj', False)
    run(one)
    check('project off: copies and header lines gone, note kept',
          not (one.folder / 'tc_shared_other.md').exists()
          and 'tc_saved' not in (one.folder / 'nofollow-rule.md').read_text(), one.index())
    check('project off: nothing more to do', run(one) == [] or not has(run(one), '[SHARED'))
    sharing.set_project_sync(one.hub, 'proj', True)
    run(one)
    check('project on again', (one.folder / 'tc_shared_other.md').is_file())


def test_core_and_check(tmp):
    one, two, project = prepare(tmp)
    run(one)
    preview = sharing.core(one.hub, 'add', 'seo.md')
    check('core: preview writes nothing', not sc.settings(one.hub), preview)
    sharing.core(one.hub, 'add', 'seo.md', yes=True)
    run(one)
    core_file = project / sc.CORE_FILE
    check('core: not loaded where its category is not the subject', not core_file.exists()
          and f'({s.COPY})' in one.index())
    sharing.set_subject(one.hub, 'proj', 'seo')
    run(one)
    check('core: loaded in full', core_file.is_file() and 'first' in core_file.read_text())
    check('core: no index line, copy kept', f'({s.COPY})' not in one.index()
          and (one.folder / s.COPY).is_file(), one.index())
    sharing.online_check(one.hub, 'seo', True)
    run(one)
    check('online check is noted on the copy', 'current online sources' in s.copy_of(one))
    check('and never reaches the entry', b'online sources' not in s.source(one))
    sharing.core(one.hub, 'remove', 'seo.md')
    run(one)
    check('core removed: back to an index line', not core_file.exists()
          and f'({s.COPY})' in one.index())


def test_essentials(tmp):
    one, two, project = prepare(tmp)
    core_file, rules = project / sc.CORE_FILE, project / sc.SUBJECT_FILE
    base = Path(tmp) / 'outside'
    base.mkdir()
    (base / 'factors one.txt').write_bytes(b'outside factor \x96 here\r\n')
    catalog = one.hub / 'shared_resources' / 'CATALOG.md'
    catalog.write_text(catalog.read_text(encoding='utf-8').replace(
        '| SEO | |', '| SEO | Primary |'), encoding='utf-8')
    entry = one.hub / 'shared_resources' / 'seo.md'
    entry.write_text('# SEO\n\n**Loads with it:** factors one.txt, gone.txt\n**Hosts:**\n  ONE:\n'
                     f'    path: {base}\n\nfirst\n', encoding='utf-8')
    run(one)
    check('follower without the subject: nothing in full', not core_file.exists())
    check('follower is told to consult it', 'Consult them' in rules.read_text(), rules.read_text())

    sharing.set_subject(one.hub, 'proj', 'seo')
    messages = run(one)
    text = core_file.read_text(encoding='utf-8') if core_file.exists() else ''
    check('Primary loads in full in the subject project', 'first' in text, text)
    check('the outside file loads with it', 'outside factor' in text, text)
    check('a missing file is named there and reported',
          'gone.txt: not found' in text and has(messages, '[ESSENTIAL-MISSING]', 'gone.txt'),
          (messages, text))
    check('reported once', not has(run(one), '[ESSENTIAL-MISSING]'))
    check('subject has no consult line', 'Consult them' not in rules.read_text())

    (base / 'factors one.txt').write_text('changed factor\n', encoding='utf-8')
    run(one)
    check('an edit to the outside file arrives', 'changed factor' in core_file.read_text())

    sharing.core(one.hub, 'remove', 'seo.md')
    run(one)
    check('core remove unmarks a Primary entry', not core_file.exists()
          and f'({s.COPY})' in one.index())
    sharing.core(one.hub, 'add', 'seo.md', yes=True)
    run(one)
    check('core add restores it', core_file.exists())
    offer = sharing.core(one.hub, 'add', 'seo.md', project='proj')
    check('no offer where it already loads', not has(offer, '[OFFER') and not has(offer, '[NOT-LOADED]'), offer)
    sharing.set_subject(one.hub, 'proj', 'seo', on=False)
    offer = sharing.core(one.hub, 'add', 'seo.md', project='proj')
    check('followed, not subject: subject offered', has(offer, '[OFFER-SUBJECT]'), offer)
    offer = sharing.core(one.hub, 'add', 'seo.md')
    check('no project named: says it loads nowhere', has(offer, '[NOT-LOADED]'), offer)
    sharing.follow(one.hub, 'proj', 'SEO', on=False)
    offer = sharing.core(one.hub, 'add', 'seo.md', project='proj')
    check('not followed: follow offered', has(offer, '[OFFER-FOLLOW]'), offer)
    run(one)
    check('unfollow removes both files', not core_file.exists() and not rules.exists())


def test_subject(tmp):
    one, two, project = prepare(tmp)
    path = project / sc.SUBJECT_FILE
    run(one)
    check('no subject, no statement', 'subject' not in path.read_text())
    sharing.set_subject(one.hub, 'proj', 'seo')
    run(one)
    check('subject: statement generated', path.is_file()
          and "This project's subject: SEO." in path.read_text())
    sharing.set_project_sync(one.hub, 'proj', False)
    run(one)
    check('project off: statement gone', not path.exists())
    sharing.set_project_sync(one.hub, 'proj', True)
    run(one)
    check('project on: statement back', path.is_file())
    sharing.follow(one.hub, 'proj', 'SEO', False)
    run(one)
    check('unfollow drops the subject', not path.exists() and not sc.subjects(one.hub, 'proj'))
    try:
        sharing.set_subject(one.hub, 'proj', 'SEO')
        check('subject needs a followed category', False)
    except sharing.Refused:
        check('subject needs a followed category', True)


def test_define_offer(tmp):
    one, two, project = prepare(tmp)
    rel = one.hub / 'shared_resources' / 'resource_relationships.yaml'
    rel.write_text('identity_eligible:\n  SEO: true\n', encoding='utf-8')
    check('one resource is enough to define', sc.can_define(one.hub, 'SEO'))
    check('offered', sharing.define_offer(one.hub, 'proj', 'seo')[0].startswith('[CAN-DEFINE]'))
    sharing.set_subject(one.hub, 'proj', 'SEO')
    check('not offered once set', not sharing.define_offer(one.hub, 'proj', 'SEO'))
    rel.write_text('identity_eligible:\n  SEO: false\n', encoding='utf-8')
    check('utility category never defines', not sc.can_define(one.hub, 'SEO'))


def test_views(tmp):
    one, two, project = prepare(tmp)
    add_note(one)
    run(one)
    out = sharing.show(one.hub, one.host, one.claude, {}, 'proj')
    check('show names what is in effect', any('follows SEO' in x for x in out)
          and any('seo title' in x for x in out), out)
    other = one.hub / 'memory' / 'else'
    other.mkdir(parents=True)
    (other / 'nofollow-rule.md').write_text(NOTE, encoding='utf-8')
    found = sharing.memories(one.hub, one.host, one.claude)
    check('memories: likely repeats are marked', any(x.startswith('[SIMILAR]') for x in found), found)
    check('originals lists each resource', any('seo.md' in x for x in sharing.originals(one.hub)))


if __name__ == '__main__':
    for case in (test_share, test_share_always_and_paths, test_tool_and_hosts, test_follow_and_off, test_core_and_check, test_essentials,
                 test_subject, test_define_offer,
                 test_views):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            case(tmp)
    print(f'{len(s.t.FAILS)} failure(s)')
    sys.exit(1 if s.t.FAILS else 0)
