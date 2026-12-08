#!/usr/bin/env python3
"""
config_lib.py - shared config loader for the maintainer tools (scaffolder, checker, relocate).

Import it:  from config_lib import get_shared_config, get_expanded_optin

Provides:
  get_shared_config   - read + validate config.local.json (the per-machine, gitignored file).
  expand_optin_command / get_expanded_optin - substitute config values into an opt-in snippet's
    command templates, so scaffolder / checker / relocate all compute the SAME concrete command.

Portability foundation: the canonical opt-in snippets
(templates\\optins\\<tool>.json) carry PLACEHOLDER commands ({{PYTHON_LAUNCHER}}, {{SHARED_ROOT}});
the real machine values are injected here. This is the "config -> regenerate" seam - no
machine-specific path is committed anywhere.

shared_root / import_base are NEVER read from config.local.json as authoritative values - they
are always recomputed live from wherever this repo is actually running, so this folder can live
at any path, under any name, and moving or renaming it later can't leave either value stale (no
"conventional location" to configure or drift from). config.local.json's own 'shared_root' key
is kept only as a last-known-location marker for detecting a move (see get_shared_config), and
self-corrects automatically. python_launcher / host_id / identity / publish.* are the only
fields that genuinely differ per machine and need a human to fill them in.
"""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path


def normalize_crlf(data):
    """bytes with every CRLF pair turned into LF. Git for Windows (core.autocrlf=true) checks files
    out as CRLF on one host while a scaffolder-written copy on another is LF, so any byte-level
    comparison of repo files must go through this (or through newline_variant_hashes) first."""
    return data.replace(b'\r\n', b'\n')


def newline_variant_hashes(data):
    """The set of sha256 hex digests data could legitimately carry: as given, LF-normalized, and
    CRLF-normalized. A hash stamped on a host that had the file as LF or as CRLF matches on a host
    that has it the other way."""
    lf = normalize_crlf(data)
    crlf = lf.replace(b'\n', b'\r\n')
    return {hashlib.sha256(v).hexdigest() for v in (data, lf, crlf)}


def missing_template_message(path, needed_for):
    """The one message every script prints when an outer-repo file or folder that setup scaffolds
    is absent. The outer repo is operator-owned, so a moved or removed file is an expected cause."""
    return (f"[MISSING-TEMPLATE-FILE] {path} not found. Setup creates it as part of the outer-repo "
            f"template, and it is needed for {needed_for}. If it was moved or removed, restore it "
            "at that location.")


def cell_line(project_root):
    """The `Cell:` line every resume prints: `Cell: <host_id> / <repo>`. A cell is one host plus
    one repo (templates\\identity.md). host_id comes only from this hub's config.local.json; repo
    is the folder name of the git repo containing project_root (the folder name itself when
    project_root is not inside a git repo). Read-only and fast on purpose - `quick resume` calls
    it - so it does not go through get_shared_config(), which can rewrite the config file."""
    unknown = '(unknown - toolkit/config.local.json missing or has no host_id)'
    try:
        cfg = json.loads((Path(__file__).resolve().parent.parent / 'config.local.json')
                         .read_text(encoding='utf-8'))
        host = cfg.get('host_id') or unknown
    except (OSError, ValueError):
        host = unknown
    root = Path(project_root).expanduser().resolve()
    try:
        top = subprocess.run(['git', '-C', str(root), 'rev-parse', '--show-toplevel'],
                             capture_output=True, text=True, encoding='utf-8').stdout.strip()
    except OSError:
        top = ''
    repo = Path(top).name if top else root.name
    return f"Cell: {host} / {repo}"


MIN_PYTHON = (3, 8)   # oldest syntax the scripts use (walrus operator); stated in check messages


def check_launcher(value):
    """Judge a `python_launcher` value by running it. Returns (status, detail); status is one of
    'ok', 'bare-name', 'missing', 'store-stub', 'not-runnable', 'too-old'.

    A launcher is good when it is ONE token naming a real file that runs and reports Python
    >= MIN_PYTHON. A bare name ('python', 'python3') is flagged even when it works today: it is only
    as stable as the PATH order of whichever process happens to be running, which is how the
    Windows Store stub ends up answering for it. The Store stub is recognised by its
    `WindowsApps` location and by failing to run."""
    value = (value or '').strip()
    if not value:
        return 'missing', 'python_launcher is empty'
    has_sep = ('/' in value) or ('\\' in value)
    if not has_sep:
        found = shutil.which(value)
        where = f" (resolves here to {found})" if found else " (does not resolve on this PATH)"
        return 'bare-name', f"'{value}' is a bare command name, so it depends on PATH order{where}"
    if not Path(value).is_file():
        return 'missing', f"no file at {value}"
    try:
        proc = subprocess.run([value, '-c', 'import sys; print("%d.%d" % sys.version_info[:2])'],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return 'not-runnable', f"{value} did not run: {e}"
    out = proc.stdout.strip()
    if proc.returncode != 0 or not out:
        stub = 'windowsapps' in value.replace('\\', '/').lower()
        return ('store-stub' if stub else 'not-runnable'), (
            f"{value} exited {proc.returncode}" + (" - this is the Windows Store stub, not a "
                                                    "Python install" if stub else ""))
    try:
        major, minor = (int(p) for p in out.split('.')[:2])
    except ValueError:
        return 'not-runnable', f"{value} printed an unexpected version: {out!r}"
    if (major, minor) < MIN_PYTHON:
        return 'too-old', (f"{value} is Python {out}; the scripts need "
                           f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer")
    return 'ok', f"{value} is Python {out}"


def running_interpreter():
    """The absolute, forward-slash path of the interpreter executing this script - a verified,
    PATH-independent launcher value (an interpreter is the one thing that cannot be a stub)."""
    exe = sys.executable
    return exe.replace('\\', '/') if exe else ''


def launcher_hint():
    """The launcher to print in `run: ...` hints: this machine's configured python_launcher, or the
    literal placeholder `<python_launcher>` when no usable config exists yet (so a hint never
    teaches a bare `python`)."""
    try:
        cfg = json.loads((Path(__file__).resolve().parent.parent / 'config.local.json')
                         .read_text(encoding='utf-8'))
        val = cfg.get('python_launcher')
        if isinstance(val, str) and val.strip() and not val.startswith('<'):
            return f'"{val}"' if ' ' in val else val
    except (OSError, ValueError):
        pass
    return '<python_launcher>'


def require_outer_dir(path, needed_for):
    """A folder setup scaffolds in the outer repo (consumers\\, change_requests\\) must exist for the
    caller to mean anything. Absent: print the standard message and exit 1, because carrying on
    would report "nothing to do" on a hub that has in fact lost its registry or inbox. An EMPTY
    folder is fine and is not an error; git does not store empty folders, so a clone of a hub with
    no entries yet may simply lack the folder, and creating it empty is the whole repair."""
    if Path(path).is_dir():
        return
    print(missing_template_message(path, needed_for))
    print("  (An empty folder is enough - git does not keep empty folders, so a fresh clone can lack it.)")
    sys.exit(1)


def get_shared_config(shared_root=None):
    """Read config.local.json from the tower_crane repo root. Raises RuntimeError with a clear,
    actionable message if it is missing (the #1 first-run mistake) so a fresh clone gets told
    exactly what to do.

    shared_root: repo root. Callers pass their script's parent dir; defaults to this file's
                 parent (scripts\\ -> repo root) for interactive use.
    """
    if shared_root is None:
        shared_root = Path(__file__).resolve().parent.parent
    else:
        shared_root = Path(shared_root)

    local_path = shared_root / 'config.local.json'
    example_path = shared_root / 'config.example.json'
    if not local_path.exists():
        raise RuntimeError(
            f"config.local.json not found at {local_path}\n"
            "This per-machine config is gitignored - each clone creates its own. To fix:\n"
            "  1. Copy config.example.json to config.local.json\n"
            "  2. Fill in host_id / identity for THIS machine (shared_root / import_base fill\n"
            "     themselves in automatically the first time any script runs)\n"
            "  3. Re-run. (See README.md.)"
        )

    try:
        with open(local_path, 'r', encoding='utf-8') as f:
            cfg = json.load(f)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"config.local.json is not valid JSON ({local_path}): {e}")

    for req in ('python_launcher',):
        val = cfg.get(req)
        if not val or not isinstance(val, str) or val.strip() == '' or val.startswith('<'):
            raise RuntimeError(
                f"config.local.json is missing or has an unfilled placeholder for '{req}' "
                f"(see {example_path})."
            )

    # host_id is optional but recommended; default to the machine name so #1-Federate host:
    # scoping still has a value on a config that predates the field.
    host_id = cfg.get('host_id')
    if not host_id or not isinstance(host_id, str) or host_id.strip() == '' or host_id.startswith('<'):
        cfg['host_id'] = platform.node()

    # shared_root: always recomputed from where this repo is actually running - never trusted
    # from the file. config.local.json's own 'shared_root' is kept only as a last-known-location
    # marker so a move/rename is detectable; it self-corrects below rather than ever going stale
    # in a way that matters. Normalize to forward-slash before comparing: the locked path
    # convention is forward-slash always, but a resolved
    # path is backslash form on Windows regardless of how the config stores it.
    live_root = str(shared_root.resolve()).rstrip('\\/').replace('\\', '/')
    raw_marker = cfg.get('shared_root')
    marker = (str(raw_marker).rstrip('\\/').replace('\\', '/')
              if raw_marker and not str(raw_marker).startswith('<') else None)
    if marker and marker != live_root:
        print(f"[NOTICE] This tower_crane folder moved or was renamed since last run "
              f"(was '{marker}', now '{live_root}').")
        print("         The location marker just self-corrected - nothing broken here. But every "
              "registered")
        print("         consumer still has the OLD path baked into its hook command / @import "
              "lines, AND")
        print("         so does this hub's own outer CLAUDE.md self-import and its own self-use "
              "hooks. If")
        print("         you're an agent running this on the user's behalf: tell them, and offer "
              "to run")
        print("         scripts\\relocate.py now - it brings every consumer AND this hub's own "
              "self-import")
        print("         back in sync in one pass (self-use hooks under `self_hooks.py` are "
              "project-relative")
        print("         and don't need this - see config_lib.py's space check below for the "
              "other half of what")
        print("         broke a live session this way once already).")
    if marker != live_root:
        cfg['shared_root'] = live_root
        try:
            with open(local_path, 'w', encoding='utf-8') as f:
                json.dump(cfg, f, indent=2)
                f.write('\n')
        except OSError:
            pass  # best-effort - a read-only config just means the marker won't self-correct
    else:
        cfg['shared_root'] = live_root

    # import_base: Claude Code's @import only resolves home-relative '~/...' paths (the only form
    # ever proven to work), so compute it fresh from live_root
    # every call rather than storing it. Error clearly if this repo isn't under the home directory
    # at all, since there's no other resolvable form to fall back to.
    try:
        rel = shared_root.resolve().relative_to(Path.home().resolve())
    except ValueError:
        raise RuntimeError(
            f"This tower_crane folder ({live_root}) isn't inside your home directory "
            f"({Path.home()}). Claude Code's @import only resolves home-relative '~/...' paths, "
            "so consumers' imports can't work from here - move this folder to anywhere under "
            "your home directory (any name, any depth)."
        )
    cfg['import_base'] = '~/' + str(rel).replace('\\', '/') + '/templates'

    # Claude Code's own @import parser splits on whitespace with no quoting support, so a single
    # space anywhere in this path silently kills EVERY @import line that resolves through it - no
    # error, no warning, the imported content just never loads. Checked live_root only (not the
    # '~/...' form), since a space anywhere under the home directory reproduces the bug
    # identically.
    if ' ' in live_root:
        print(f"[WARNING] This tower_crane folder's path contains a space: '{live_root}'.")
        print("          Claude Code's @import directive silently fails to load anything through "
              "a path")
        print("          containing a space - no error, no dialog, the imported file just never "
              "reaches")
        print("          context (github.com/anthropics/claude-code/issues/56927, a confirmed, "
              "permanent")
        print("          upstream limitation, closed 'not planned'). This breaks every consumer's "
              "@import")
        print("          lines AND this hub's own outer CLAUDE.md self-import, every time, "
              "completely")
        print("          silently. The only reliable fix is removing the space from this path - "
              "not moving")
        print("          to any particular location, just renaming the offending folder segment "
              "(e.g. 'My")
        print("          Folder' -> 'My_Folder'). Tower Crane still doesn't care where or what "
              "this folder")
        print("          is named otherwise - this is the one literal character its @import "
              "mechanism can't")
        print("          route around.")

    # private_root: the private, automatic analog to shared_root, always
    # recomputed live the same way (never trusted from the file) so a move/rename can't leave it
    # stale either. Points at toolkit_private\, a sibling of this toolkit\ folder in the outer repo
    # - it may not exist yet on a fresh clone or before the first private tool is added, which is
    # fine, since it's just a path string until an opt-in snippet's {{PRIVATE_ROOT}} placeholder is
    # actually expanded against it.
    live_private_root = str(shared_root.resolve().parent / 'toolkit_private').replace('\\', '/')
    raw_private_marker = cfg.get('private_root')
    private_marker = (str(raw_private_marker).rstrip('\\/').replace('\\', '/')
                       if raw_private_marker and not str(raw_private_marker).startswith('<') else None)
    if private_marker and private_marker != live_private_root:
        print(f"[NOTICE] toolkit_private\\'s location moved along with this tower_crane folder "
              f"(was '{private_marker}', now '{live_private_root}'). Any consumer opted into a "
              "private tool needs scripts\\relocate.py to catch up, same as a public-tool move.")
    if private_marker != live_private_root:
        cfg['private_root'] = live_private_root
        try:
            with open(local_path, 'w', encoding='utf-8') as f:
                json.dump(cfg, f, indent=2)
                f.write('\n')
        except OSError:
            pass  # best-effort - a read-only config just means the marker won't self-correct
    else:
        cfg['private_root'] = live_private_root

    return cfg


def expand_optin_command(command, config):
    """Substitute config placeholders in a single command string.
      {{PYTHON_LAUNCHER}} -> config.python_launcher
      {{SHARED_ROOT}}     -> config.shared_root
      {{PRIVATE_ROOT}}    -> config.private_root
    """
    launcher = str(config.get('python_launcher', ''))
    if ' ' in launcher and not launcher.startswith('"'):
        launcher = f'"{launcher}"'   # an absolute path under e.g. "Program Files" is one token
    return (command
            .replace('{{PYTHON_LAUNCHER}}', launcher)
            .replace('{{SHARED_ROOT}}', str(config.get('shared_root', '')))
            .replace('{{PRIVATE_ROOT}}', str(config.get('private_root', ''))))


def get_expanded_optin(optin_path, config):
    """Read templates\\optins\\<tool>.json and return it as a dict with every hook command's
    placeholders resolved from config. This is the single source of truth for a consumer's
    concrete hook command - scaffolder merges it, checker drift-compares against it, relocate
    regenerates to it.
    """
    with open(optin_path, 'r', encoding='utf-8') as f:
        optin = json.load(f)
    if 'hooks' in optin:
        for evt, groups in optin['hooks'].items():
            for grp in groups:
                if 'hooks' in grp:
                    for h in grp['hooks']:
                        if 'command' in h:
                            h['command'] = expand_optin_command(h['command'], config)
    return optin


# The fixed, host-invariant wrapper form of a hook
# command, used for any NEW connection (a brand-new consumer, or a not-yet-connected host joining
# an already-registered one) from this build forward. An already-connected host's existing
# settings.json keeps the direct-path form from get_expanded_optin() above untouched - no forced
# migration - so both forms must stay independently valid canonical shapes; see
# HUB_DISPATCH_RELPATH's docstring for how check_tower_crane.py's Pass B accepts either.
HUB_POINTER_RELPATH = '.claude/hub_pointer.md'
HUB_POINTER_IMPORT_LINE = f'@{HUB_POINTER_RELPATH}'
HUB_DISPATCH_RELPATH = '.claude/hooks/_hub_dispatch.py'
# under SHARED_ROOT (toolkit\hooks\), not templates\ - templates\ is reserved for non-code content
# (check_file_surface.py's file-surface convention rejects a .py file there).
HUB_DISPATCH_TEMPLATE = 'hooks/_hub_dispatch.py'


def merge_bash_allowlist(settings, scope, cfg=None):
    """Merges templates\\bash_allowlist.json's `scope`
    ('hub' or 'consumer') pattern list into settings's own permissions.allow, as both Bash(...)
    and PowerShell(...) forms so the two tool-namespaces can never drift apart. Append-if-missing,
    same shape as new_consumer.py's existing Read(<import base>/**) rule merge. `cfg` is required
    only for scope='hub' (its patterns carry {{PYTHON_LAUNCHER}}; consumer-scope patterns are
    already host-invariant and need no expansion). Mutates settings in place and returns it.
    """
    allowlist_path = Path(__file__).resolve().parent.parent / 'templates' / 'bash_allowlist.json'
    patterns = json.loads(allowlist_path.read_text(encoding='utf-8')).get(scope, [])
    allow_list = settings.setdefault('permissions', {}).setdefault('allow', [])
    for p in patterns:
        expanded = expand_optin_command(p, cfg) if cfg is not None else p
        for rule in (f'Bash({expanded})', f'PowerShell({expanded})'):
            if rule not in allow_list:
                allow_list.append(rule)
    return settings


def ensure_local_read_rule(project_path, import_base, dry_run=False, log=print):
    """Makes `.claude\\settings.local.json` (gitignored, per-host) carry exactly one hub-templates
    Read rule, `Read(<import_base>/**)`, replacing any other rule of that shape left by a previous
    hub location. Returns True if the file changed (or would, in a dry run).
    """
    settings_path = Path(project_path) / '.claude' / 'settings.local.json'
    settings = json.loads(settings_path.read_text(encoding='utf-8')) if settings_path.exists() else {}
    allow_list = settings.setdefault('permissions', {}).setdefault('allow', [])
    read_rule = f"Read({import_base}/**)"
    kept = [a for a in allow_list
            if not (a.startswith('Read(') and a.endswith('/toolkit/templates/**)')) or a == read_rule]
    if read_rule not in kept:
        kept.append(read_rule)
    if kept == allow_list:
        return False
    settings['permissions']['allow'] = kept
    log(f"  {'would write' if dry_run else 'wrote'} {settings_path} (Read rule -> {read_rule})")
    if not dry_run:
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps(settings, indent=2), encoding='utf-8', newline='\n')
    return True


def get_dispatch_optin(optin_path, tool_name, config):
    """Same hooks event/matcher SHAPE as get_expanded_optin() (read from the same canonical
    templates\\optins\\<tool>.json), but every hook's command replaced with a fixed, fully
    host-invariant invocation that looks up python_launcher from THIS host's own
    .claude\\hub_pointer.md at firing time, instead of baking a launcher value into the command
    text. Requires a POSIX shell to run the lookup - every hook entry this produces also carries
    "shell": "bash" (Git Bash on Windows is a locked prerequisite).

    `config` is accepted but no longer read for the launcher (kept for signature stability across
    every existing caller).
    """
    with open(optin_path, 'r', encoding='utf-8') as f:
        optin = json.load(f)
    command = (
        'L=$(grep \'^python_launcher:\' "$CLAUDE_PROJECT_DIR/' + HUB_POINTER_RELPATH + '" | '
        'sed \'s/^python_launcher: *//\'); "$L" "$CLAUDE_PROJECT_DIR/' + HUB_DISPATCH_RELPATH
        + '" ' + tool_name
    )
    if 'hooks' in optin:
        for evt, groups in optin['hooks'].items():
            for grp in groups:
                if 'hooks' in grp:
                    for h in grp['hooks']:
                        if 'command' in h:
                            h['command'] = command
                            h['shell'] = 'bash'
    return optin


def build_dispatch_cmd_map(tools, private_tools, config, optins_dir, private_optins_dir):
    """Dispatch-wrapper analog of build_new_cmd_map() above: tool name -> its dispatch-wrapper
    command (get_dispatch_optin() instead of get_expanded_optin()). Used for a NEW connection only -
    new_consumer.py's host-merge branch, when the joining host is genuinely new."""
    new_cmd = {}
    for t in tools:
        optin_path = Path(optins_dir) / f"{t}.json"
        if not optin_path.exists():
            continue
        optin = get_dispatch_optin(optin_path, t, config)
        for evt, groups in optin.get('hooks', {}).items():
            for grp in groups:
                for h in grp.get('hooks', []):
                    if 'command' in h:
                        new_cmd[t] = h['command']
    for t in private_tools:
        optin_path = Path(private_optins_dir) / f"{t}.json"
        if not optin_path.exists():
            continue
        optin = get_dispatch_optin(optin_path, t, config)
        for evt, groups in optin.get('hooks', {}).items():
            for grp in groups:
                for h in grp.get('hooks', []):
                    if 'command' in h:
                        new_cmd[t] = h['command']
    return new_cmd


def build_hub_pointer_content(config, import_pieces):
    """Renders .claude\\hub_pointer.md's full content for THIS host, right now: a fenced yaml
    block carrying the raw shared_root:/import_base:/python_launcher: values
    config_lib.get_shared_config() just computed, followed by the literal @import lines for every
    mandatory/imported protocol piece this consumer has. Gitignored, one per consumer, one value
    per host - regenerated fresh by new_consumer.py (scaffold/host-merge) and relocate.py, never
    hand-edited.

    python_launcher lives here rather than baked into a tracked hook command for the same reason
    shared_root/import_base already do: it's a per-host value read live by get_dispatch_optin()'s
    command at hook-firing time, never written into anything a second host's `origin` pull could
    inherit and re-break.
    """
    import_base = config['import_base']
    lines = [
        '<!-- Tower Crane hub pointer - auto-regenerated per host, never hand-edit or commit',
        '     (this file is gitignored). Regenerated by new_consumer.py / relocate.py. -->',
        '',
        '```yaml',
        f"shared_root: {config['shared_root']}",
        f"import_base: {import_base}",
        f"python_launcher: {config['python_launcher']}",
        '```',
        '',
    ]
    lines.extend(f"@{import_base}/{p}.md" for p in import_pieces)
    return '\n'.join(lines) + '\n'


def fix_hub_pointer(consumer_path, config, import_pieces, dry_run=False, log=None):
    """Regenerates .claude\\hub_pointer.md for THIS host, but ONLY for a consumer whose CLAUDE.md
    already carries the HUB_POINTER_IMPORT_LINE indirection - an old-style, not-yet-migrated
    consumer is left completely untouched (no unrequested file appears in its working tree). Called by relocate.py
    on every regeneration pass, same as fix_imports()/fix_skill_stubs() above. Returns True if
    written (or would be, under dry_run)."""
    consumer_path = Path(consumer_path)
    claude_path = consumer_path / 'CLAUDE.md'
    if not claude_path.exists() or HUB_POINTER_IMPORT_LINE not in claude_path.read_text(encoding='utf-8'):
        return False
    pointer_path = consumer_path / HUB_POINTER_RELPATH
    expected = build_hub_pointer_content(config, import_pieces)
    current = pointer_path.read_text(encoding='utf-8') if pointer_path.exists() else None
    if current == expected:
        return False
    if log:
        verb = 'would regenerate' if dry_run else 'regenerate'
        log(f"  [{verb}] {HUB_POINTER_RELPATH}")
    if not dry_run:
        pointer_path.parent.mkdir(parents=True, exist_ok=True)
        pointer_path.write_text(expected, encoding='utf-8', newline='\n')
    return True


def fix_hub_dispatch_wrapper(consumer_path, shared_root, dry_run=False, log=None):
    """Refreshes .claude\\hooks\\_hub_dispatch.py against the canonical toolkit\\hooks\\
    _hub_dispatch.py source, but ONLY for a consumer that already has this file (i.e. already
    migrated) - never introduces it to a not-yet-migrated consumer. Content is host-invariant (no substitution), same drift shape as
    fix_skill_stubs() above. Returns True if written (or would be, under dry_run)."""
    dst = Path(consumer_path) / HUB_DISPATCH_RELPATH
    if not dst.exists():
        return False
    src = Path(shared_root) / HUB_DISPATCH_TEMPLATE
    if not src.exists():
        return False
    expected = src.read_text(encoding='utf-8')
    if dst.read_text(encoding='utf-8') == expected:
        return False
    if log:
        verb = 'would regenerate' if dry_run else 'regenerate'
        log(f"  [{verb}] {HUB_DISPATCH_RELPATH}")
    if not dry_run:
        dst.write_text(expected, encoding='utf-8', newline='\n')
    return True


def write_new_connection_files(target_path, config, import_pieces, shared_root, log=None):
    """Writes the three files a genuinely NEW connection needs to use the pointer-indirection
    form: this host's own gitignored .claude\\hub_pointer.md, the tracked
    .claude\\hooks\\_hub_dispatch.py wrapper, and the .gitignore entry for the pointer file.
    Factored out of new_consumer.py's original inline "1a" block so
    migrate_consumer_indirection.py's one-time already-connected-host migration reuses the
    identical write instead of a hand-copied
    duplicate that could drift. Idempotent - a repeat call only rewrites _hub_dispatch.py if its
    content actually differs, and only adds the .gitignore line if absent."""
    target_path = Path(target_path)
    claude_dir = target_path / '.claude'
    claude_dir.mkdir(parents=True, exist_ok=True)

    pointer_path = claude_dir / 'hub_pointer.md'
    pointer_path.write_text(build_hub_pointer_content(config, import_pieces),
                             encoding='utf-8', newline='\n')
    if log:
        log(f"  wrote  {pointer_path} (gitignored, this host only)")

    dispatch_src = Path(shared_root) / HUB_DISPATCH_TEMPLATE
    dispatch_dst = target_path / HUB_DISPATCH_RELPATH
    dispatch_content = dispatch_src.read_text(encoding='utf-8')
    if not dispatch_dst.exists() or dispatch_dst.read_text(encoding='utf-8') != dispatch_content:
        dispatch_dst.parent.mkdir(parents=True, exist_ok=True)
        dispatch_dst.write_text(dispatch_content, encoding='utf-8', newline='\n')
        if log:
            log(f"  wrote  {dispatch_dst}")

    gitignore_path = target_path / '.gitignore'
    gi_text = gitignore_path.read_text(encoding='utf-8') if gitignore_path.exists() else ''
    gi_lines = [l.rstrip('\r') for l in gi_text.split('\n')]
    if HUB_POINTER_RELPATH not in gi_lines:
        new_gi = (gi_text.rstrip('\n') + '\n' if gi_text.strip() else '') + HUB_POINTER_RELPATH + '\n'
        gitignore_path.write_text(new_gi, encoding='utf-8', newline='\n')
        if log:
            log(f"  wrote  {gitignore_path} (added {HUB_POINTER_RELPATH})")


def collapse_imports_to_pointer(claude_md_path, import_pieces, log=None):
    """Collapses whatever direct-form @import lines are present in a consumer's CLAUDE.md into
    the single host-invariant HUB_POINTER_IMPORT_LINE.
    Factored out of new_consumer.py's host-merge branch so migrate_consumer_indirection.py's
    one-time already-connected-host migration reuses the identical collapse logic. Returns 'already' (pointer line already present - nothing to
    do), 'collapsed' (rewrote the file), or 'no-match' (no recognized @import line found to
    collapse - caller should leave CLAUDE.md untouched and tell a human to add the pointer line
    by hand)."""
    claude_md_path = Path(claude_md_path)
    text = claude_md_path.read_text(encoding='utf-8')
    lines = text.split('\n')
    if HUB_POINTER_IMPORT_LINE in (l.rstrip('\r') for l in lines):
        return 'already'
    kept = []
    inserted = False
    any_matched = False
    for line in lines:
        stripped = line.rstrip('\r')
        is_piece_line = any(
            re.match(r'^@.*/' + re.escape(piece) + r'\.md\s*$', stripped) for piece in import_pieces)
        if is_piece_line:
            any_matched = True
            if not inserted:
                kept.append(HUB_POINTER_IMPORT_LINE)
                inserted = True
        else:
            kept.append(line)
    if not any_matched:
        return 'no-match'
    claude_md_path.write_text('\n'.join(kept), encoding='utf-8', newline='\n')
    if log:
        log(f"  patched {claude_md_path} (collapsed @import lines to {HUB_POINTER_IMPORT_LINE})")
    return 'collapsed'


# @import lines are baked into a consumer's CLAUDE.md at register/scaffold time from
# config.local.json's import_base - this brings a consumer's @import lines back in sync with the
# live import_base, the same way apply_hook_command_fixes() does for hooks.
def fix_imports(consumer_path, imports, import_base, dry_run=False, log=None):
    claude_path = Path(consumer_path) / 'CLAUDE.md'
    if not claude_path.exists() or not imports:
        return False
    text = claude_path.read_text(encoding='utf-8')
    lines = text.split('\n')
    changed = False
    for piece in imports:
        pattern = re.compile(r'^@.*/' + re.escape(piece) + r'\.md\s*$')
        expected = f"@{import_base}/{piece}.md"
        for i, line in enumerate(lines):
            if pattern.match(line) and line.rstrip('\r') != expected:
                if log:
                    verb = 'would change' if dry_run else 'change'
                    log(f"  [{verb}] @import {piece}")
                    log(f"      from: {line.rstrip(chr(13))}")
                    log(f"      to:   {expected}")
                lines[i] = expected
                changed = True
    if changed and not dry_run:
        claude_path.write_text('\n'.join(lines), encoding='utf-8', newline='\n')
        if log:
            log(f"  wrote {claude_path}")
    return changed


HUB_POINTER_YAML_RE = re.compile(r'```yaml\s*\r?\n(.*?)\r?\n```', re.DOTALL)


def parse_hub_pointer(path):
    """Reads a consumer's own .claude\\hub_pointer.md (this host's copy) and returns
    {'shared_root':.., 'import_base':.., 'imports': [piece_name, ...]}, or None if the file
    doesn't exist or has no parseable yaml block. `imports` is derived from the literal @import
    lines below the yaml block (the same piece-name extraction CLAUDE.md's own scan already used
    before this indirection existed)."""
    path = Path(path)
    if not path.exists():
        return None
    text = path.read_text(encoding='utf-8')
    m = HUB_POINTER_YAML_RE.search(text)
    if not m:
        return None
    yaml_text = m.group(1)
    result = {'shared_root': None, 'import_base': None, 'imports': []}
    sr = re.search(r'(?m)^shared_root:\s*(.+?)\s*$', yaml_text)
    if sr:
        result['shared_root'] = sr.group(1)
    ib = re.search(r'(?m)^import_base:\s*(.+?)\s*$', yaml_text)
    if ib:
        result['import_base'] = ib.group(1)
    result['imports'] = re.findall(r'(?m)^@.*?templates/(\w+)\.md\s*$', text)
    return result


_LEADING_COMMENT_RE = re.compile(r'^\s*<!--.*?-->\s*', re.DOTALL)
_READ_INSTRUCTION_RE = re.compile(r'\{\{READ_INSTRUCTION:([\w.]+)\}\}')


def _render_read_instruction(target, import_base, use_pointer):
    """The one sentence fragment the skill-stub pointer fix
    actually changes: for a new-connection consumer (use_pointer=True), points the agent at this
    project's own .claude\\hub_pointer.md instead of a baked import_base path - for a
    not-yet-migrated consumer (use_pointer=False, the default - no forced migration), the
    original direct-substitution wording is unchanged. Both forms are independently valid
    canonical shapes; check_tower_crane.py's Pass B accepts either."""
    if use_pointer:
        return (f"Read this project's `.claude/hub_pointer.md`, take its `import_base:` value, "
                 f"and read `<that value>/{target}` in full")
    return f"Read `{import_base}/{target}` in full"


def materialize_skill_stub(canon_path, import_base=None, use_pointer=False):
    """Read a canonical templates\\skills\\<name>\\SKILL.md source and return the content that
    should actually be installed (scaffolded to a consumer, self-hooked into the hub, or applied
    by update_consumers.py): the leading maintainer HTML-comment header stripped, {{IMPORT_BASE}}
    substituted if import_base is given (omit for a private, copy-only stub), and any
    {{READ_INSTRUCTION:<target>}} placeholder rendered per use_pointer (defaults False, i.e. the
    pre-existing direct-substitution wording, so every existing caller that doesn't pass this
    explicitly keeps its current behavior unchanged).

    The header strip matters, not just tidiness: every canonical stub carries that comment BEFORE
    the YAML frontmatter, which breaks the harness's name/description parsing on the installed
    copy - the skill listing shows the raw comment text instead of the real description.
    """
    text = Path(canon_path).read_text(encoding='utf-8')
    text = _LEADING_COMMENT_RE.sub('', text, count=1)
    text = _READ_INSTRUCTION_RE.sub(
        lambda m: _render_read_instruction(m.group(1), import_base, use_pointer), text)
    if import_base is not None:
        text = text.replace('{{IMPORT_BASE}}', str(import_base))
    return text


def build_new_cmd_map(tools, private_tools, config, optins_dir, private_optins_dir, warn=None):
    """tool name -> its current concrete hook command, read from the canonical opt-in snippets.
    Single source of truth for 'what should this tool's hook command be right now' - relocate.py's
    regeneration pass and new_consumer.py's host-merge reuse of it both call this instead of each
    hand-rolling the same walk.

    `warn`, if given, is called with a message for a tool with no canonical opt-in file (public
    tools only - a private "tool" may be a Track-1 skill instead of a hook, so a missing private
    opt-in is silently skipped, matching relocate.py's prior behavior).
    """
    new_cmd = {}
    for t in tools:
        optin_path = Path(optins_dir) / f"{t}.json"
        if not optin_path.exists():
            if warn:
                warn(f"no canonical opt-in for '{t}' - skipping that tool.")
            continue
        optin = get_expanded_optin(optin_path, config)
        for evt, groups in optin.get('hooks', {}).items():
            for grp in groups:
                for h in grp.get('hooks', []):
                    if 'command' in h:
                        new_cmd[t] = h['command']
    for t in private_tools:
        optin_path = Path(private_optins_dir) / f"{t}.json"
        if not optin_path.exists():
            continue
        optin = get_expanded_optin(optin_path, config)
        for evt, groups in optin.get('hooks', {}).items():
            for grp in groups:
                for h in grp.get('hooks', []):
                    if 'command' in h:
                        new_cmd[t] = h['command']
    return new_cmd


def apply_hook_command_fixes(settings, new_cmd, all_tools, dry_run=False, log=None,
                              needs_shell=False):
    """Rewrite, in place, any hook command in `settings` (an already-loaded settings.json dict)
    that references an opted-in tool's hook file - either the direct form (hooks/<tool>.ps1 or
    .py) or the dispatch-wrapper form (hooks/_hub_dispatch.py <tool>, the reference-indirection
    pattern) - to that tool's current command from `new_cmd` (see build_new_cmd_map /
    build_dispatch_cmd_map). Also collapses any hook group that becomes (or already was) a
    byte-exact duplicate of an earlier group under the same event: a stale entry repaired to match
    an already-correct entry (e.g. two hosts with different python_launcher values on an
    already-dispatch-form consumer) would otherwise leave both firing.

    `needs_shell`: set True when `new_cmd` came from build_dispatch_cmd_map - its command text now
    depends on a POSIX shell (the launcher lookup against .claude\\hub_pointer.md), so any entry
    this function rewrites onto that form also needs "shell": "bash" set, same as
    get_dispatch_optin() sets it on a fresh one. build_new_cmd_map's direct-path form needs no
    such key - leave False for that caller.

    Never adds, reorders, or touches an unrelated hook. Returns True if anything changed (or
    would, under dry_run).
    """
    changed = False
    dispatch_file = re.escape(Path(HUB_DISPATCH_RELPATH).name)
    for evt, groups in settings.get('hooks', {}).items():
        for grp in groups:
            for h in grp.get('hooks', []):
                if 'command' not in h:
                    continue
                for t in all_tools:
                    if t not in new_cmd:
                        continue
                    direct_pattern = r'hooks[\\/]' + re.escape(t) + r'\.(ps1|py)'
                    dispatch_pattern = r'hooks[\\/]' + dispatch_file + r'["\']?\s+' + re.escape(t) + r'\s*$'
                    matches = re.search(direct_pattern, h['command']) or re.search(dispatch_pattern, h['command'])
                    if matches and h['command'] != new_cmd[t]:
                        if log:
                            verb = 'would change' if dry_run else 'change'
                            log(f"  [{verb}] {t}")
                            log(f"      from: {h['command']}")
                            log(f"      to:   {new_cmd[t]}")
                        h['command'] = new_cmd[t]
                        if needs_shell:
                            h['shell'] = 'bash'
                        changed = True

        # Collapse byte-exact duplicate groups under this event - see docstring above.
        seen = []
        deduped = []
        for grp in groups:
            key = json.dumps(grp, sort_keys=True)
            if key in seen:
                if log:
                    verb = 'would remove' if dry_run else 'remove'
                    log(f"  [{verb}] duplicate hook group under '{evt}': {grp}")
                changed = True
                continue
            seen.append(key)
            deduped.append(grp)
        groups[:] = deduped
    return changed


_DISPATCH_TOOL_RE = re.compile(r'_hub_dispatch\.py["\']?\s+([A-Za-z0-9_]+)')
# A hub hook script path: .../hooks/<tool>.py|.ps1, but never a project-local .claude/hooks/ script
# (those are the project's own, not the hub's) - the lookbehind skips a '.claude' parent.
_HUB_HOOK_PATH_RE = re.compile(r'(?<!\.claude)[\\/]+hooks[\\/]+([A-Za-z0-9_]+)\.(?:py|ps1)')


def hook_command_tool(command):
    """The hub tool name a hook command runs - dispatch form (_hub_dispatch.py <tool>) or direct
    hub-path form (.../hooks/<tool>.py) - or None for anything else (a project's own script,
    an inline command, the dispatcher itself)."""
    if not isinstance(command, str):
        return None
    m = _DISPATCH_TOOL_RE.search(command)
    if m:
        return m.group(1)
    m = _HUB_HOOK_PATH_RE.search(command)
    if m and not m.group(1).startswith('_hub_dispatch'):
        return m.group(1)
    return None


def dead_hook_tools(settings, shared_root):
    """Sorted tool names that hook entries in `settings` (an already-loaded settings dict) run
    but whose script no longer exists under {shared_root}/hooks/ - a tool the hub retired. Such an
    entry errors on every firing; on UserPromptSubmit a direct `<launcher> <missing>` call exits 2,
    which blocks every prompt in that project. Read-only."""
    hooks_dir = Path(shared_root) / 'hooks'
    dead = set()
    hooks = settings.get('hooks') if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return []
    for groups in hooks.values():
        for grp in groups if isinstance(groups, list) else []:
            for h in grp.get('hooks', []) if isinstance(grp, dict) else []:
                tool = hook_command_tool(h.get('command')) if isinstance(h, dict) else None
                if tool and not (hooks_dir / f'{tool}.py').exists() and not (hooks_dir / f'{tool}.ps1').exists():
                    dead.add(tool)
    return sorted(dead)


def strip_dead_hooks(settings, dead_tools):
    """Remove, in place, every hook entry in `settings` that runs a tool in `dead_tools`; drop a
    group left with no hooks, and an event left with no groups. Never touches any other entry.
    Returns True if anything changed."""
    dead_tools = set(dead_tools)
    hooks = settings.get('hooks') if isinstance(settings, dict) else None
    if not isinstance(hooks, dict) or not dead_tools:
        return False
    changed = False
    for evt in list(hooks):
        groups = hooks[evt]
        if not isinstance(groups, list):
            continue
        kept = []
        for grp in groups:
            if isinstance(grp, dict) and isinstance(grp.get('hooks'), list):
                before = len(grp['hooks'])
                grp['hooks'] = [h for h in grp['hooks']
                                if not (isinstance(h, dict) and hook_command_tool(h.get('command')) in dead_tools)]
                if len(grp['hooks']) != before:
                    changed = True
                    if not grp['hooks']:
                        continue
            kept.append(grp)
        if len(kept) != len(groups):
            changed = True
        if kept:
            hooks[evt] = kept
        else:
            del hooks[evt]
    return changed


def fix_skill_stubs(consumer_path, templates_dir, import_base, dry_run=False, log=None, use_pointer=False):
    """Regenerate every installed .claude\\skills\\<name>\\SKILL.md stub whose content doesn't
    match what materialize_skill_stub() would produce right now from the canonical
    templates\\skills\\<name>\\SKILL.md source. Skips a skill dir with no matching canonical
    source (e.g. a private-tool-managed skill). `use_pointer` selects which of the two valid
    renderings to regenerate TO - the caller decides per-consumer (a migrated consumer's
    CLAUDE.md already carries HUB_POINTER_IMPORT_LINE; an un-migrated one doesn't, and stays on
    the direct-substitution form, the default). Returns True if anything changed (or would, under
    dry_run).
    """
    skills_dir = Path(consumer_path) / '.claude' / 'skills'
    if not skills_dir.is_dir():
        return False
    changed = False
    for skill_dir in sorted(skills_dir.iterdir()):
        if not skill_dir.is_dir():
            continue
        stub_path = skill_dir / 'SKILL.md'
        canon_path = Path(templates_dir) / 'skills' / skill_dir.name / 'SKILL.md'
        if not stub_path.exists() or not canon_path.exists():
            continue
        expected = materialize_skill_stub(canon_path, import_base, use_pointer=use_pointer)
        current = stub_path.read_text(encoding='utf-8')
        if current != expected:
            if log:
                verb = 'would regenerate' if dry_run else 'regenerate'
                log(f"  [{verb}] skill stub: {skill_dir.name}")
            if not dry_run:
                stub_path.write_text(expected, encoding='utf-8', newline='\n')
            changed = True
    return changed


# A shared_resources\-adopted reference/tool skill stub (private-only, no canonical toolkit\
# source - see fix_skill_stubs()'s docstring for that contrast) still needs its embedded path to
# survive a move across hosts. The adoption-marker comment templates\shared_resources.md's Apply
# step writes carries an optional `hub-rel:<path>` field (the entry file's path relative to the
# hub root, e.g. `shared_resources/seo_resources.md`) so this can be recomputed for whichever
# host it runs on, the same way {{IMPORT_BASE}} already is for toolkit-governed stubs - just with
# no whole canonical file to diff against, only this one anchor.
ADOPTED_MARKER_RE = re.compile(
    r'<!--\s*shared_resources:\s*(?P<entry>.+?)\s+adopted\s+\d{4}-\d{2}-\d{2}'
    r'(?:\s+index-sha256:[0-9a-f]{64})?'
    r'(?:\s+hub-rel:(?P<hubrel>\S+))?'
    r'(?:\s+hosts-ignored:(?P<hostsignored>\S+))?'
    r'\s*-->'
)


def hub_root_tilde(hub_root):
    """Home-relative '~/...' form of the hub root (one level above shared_root/toolkit\\) - the
    same form import_base already computes, and the only path shape this mechanism's backtick-
    quoted references (and Claude Code's own @import) ever resolve reliably."""
    rel = Path(hub_root).resolve().relative_to(Path.home().resolve())
    return '~/' + str(rel).replace('\\', '/')


def fix_adopted_stub_paths(consumer_path, hub_root, dry_run=False, log=None):
    """Regenerate a private, shared_resources\\-adopted skill stub's embedded path for THIS host,
    using the hub-relative fragment recorded in its own adoption marker at Apply time. Unlike
    fix_skill_stubs(), there's no canonical templates\\skills\\ source to diff a whole file
    against - an adopted stub's trigger/body is bespoke, private, written once. The marker's
    `hub-rel:` field is the
    only portable anchor: `~/<hub-relative fragment>` recomputed against THIS host's live
    hub_root, substituted for whatever backtick-quoted `~/...shared_resources/...` path currently
    appears in the stub body, only if it differs. A stub with no `hub-rel:` field (an insight
    adoption, or one written before this feature existed) is left untouched - out of scope, not a
    failure. Returns True if anything changed (or would, under dry_run).
    """
    skills_dir = Path(consumer_path) / '.claude' / 'skills'
    if not skills_dir.is_dir():
        return False
    changed = False
    for skill_md in sorted(skills_dir.glob('*/SKILL.md')):
        text = skill_md.read_text(encoding='utf-8')
        m = ADOPTED_MARKER_RE.search(text)
        if not m or not m.group('hubrel'):
            continue
        expected = f"{hub_root_tilde(hub_root)}/{m.group('hubrel')}"
        new_text, n = re.subn(r'`~/[^`]*shared_resources/[^`]*`', f'`{expected}`', text)
        if n and new_text != text:
            if log:
                verb = 'would regenerate' if dry_run else 'regenerate'
                log(f"  [{verb}] adopted stub path: {skill_md.parent.name}")
            if not dry_run:
                skill_md.write_text(new_text, encoding='utf-8', newline='\n')
            changed = True
    return changed


# Shared markers between disconnect_consumer.py (writer) and new_consumer.py (reader, for the
# reconnect branch): the two live sections a disconnect replaces, the pointer heading it replaces
# them with, and the breadcrumb notes file that heading points to. Centralized here so the two
# scripts can't drift out of sync on what marker text means "disconnected".
TC_IN_USE_HEADING = '## Tower Crane In Use'
WORKFLOW_HEADING = '## Shared Workflow Protocol'
DISCONNECTED_HEADING = '## Tower Crane (disconnected)'
DISCONNECT_NOTES_FILENAME = 'TOWER_CRANE_DISCONNECT_NOTES.md'
FIRST_RUN_FILENAME = 'FIRST_RUN.md'

# Per-consumer record of CLAUDE.md block deviations the operator chose to keep (written by
# scan_consumer_update.py's block patcher; lives inside the consumer so it travels with its repo).
EXCEPTIONS_RELPATH = '.claude/tower_crane_exceptions.json'

# short human blurb per known tool for the "Tower Crane In Use" list (falls back to a generic line)
TOOL_BLURBS = {
    'consistency_check': 'AST static analysis on Python writes/edits - undefined names, arg-count, '
                          'string-key spelling (PostToolUse hook).',
}
TOOL_BLURB_FALLBACK = 'see tower_crane MENU.md.'

# The "Adopted Shared Resources" subsection's general paragraph is fixed template text; this is only
# the "what's been adopted" LISTING underneath it, which shared_resources.md's Apply/Forget own.
ADOPTED_SHARED_RESOURCES_NONE = '**Shared resources adopted for this project:** _None yet._'
ADOPTED_LISTING_ANCHOR = '**Shared resources adopted for this project:**'
NO_TOOLS_LINE = '_No shared tools opted in yet._'

_CONSUMER_TMPL_PATH = Path(__file__).resolve().parent.parent / 'templates' / 'consumer_CLAUDE.md.tmpl'


def find_block_region(text):
    """(start, end) character offsets of a consumer CLAUDE.md's Tower Crane block: from
    '## Tower Crane In Use' through the next '## ' heading after '## Shared Workflow Protocol'
    (or EOF). None if either heading is missing - the caller reports [MANUAL], never guesses.
    disconnect_consumer.replace_prose_sections() uses the same region."""
    start = text.find(TC_IN_USE_HEADING)
    if start == -1:
        return None
    wf = text.find(WORKFLOW_HEADING, start)
    if wf == -1:
        return None
    end = len(text)
    for m in re.finditer(r'(?m)^## .+$', text):
        if m.start() > wf:
            end = m.start()
            break
    return start, end


def consumer_claude_md_template():
    """(head, live) halves of consumer_CLAUDE.md.tmpl with its maintainer comment stripped:
    head = everything before '## Tower Crane In Use' (still holding {{PROJECT_NAME}}), live = from
    that heading to EOF (the two Tower-Crane-managed sections)."""
    tmpl = _CONSUMER_TMPL_PATH.read_text(encoding='utf-8')
    tmpl = re.sub(r'^\s*<!--.*?-->\s*', '', tmpl, count=1, flags=re.DOTALL)
    idx = tmpl.find(TC_IN_USE_HEADING)
    if idx == -1:
        return '', f"{TC_IN_USE_HEADING}\n\n{WORKFLOW_HEADING}\n\n{{{{ADOPTED_SHARED_RESOURCES}}}}\n"
    return tmpl[:idx], tmpl[idx:]


def render_claude_md_block(tools, date, adopted, protocol_imports):
    """The two live sections exactly as the current template produces them. The one renderer used
    by new_consumer.py (scaffold/reconnect/adoption) and by the block patcher, so they cannot
    disagree. `tools` is a list of tool names."""
    tools_list = ('\n'.join(f"- `{t}` - {TOOL_BLURBS.get(t, TOOL_BLURB_FALLBACK)}" for t in tools)
                  if tools else NO_TOOLS_LINE)
    _, live = consumer_claude_md_template()
    return (live.replace('{{DATE}}', date)
                .replace('{{SHARED_TOOLS_LIST}}', tools_list)
                .replace('{{ADOPTED_SHARED_RESOURCES}}', adopted)
                .replace('{{PROTOCOL_IMPORTS}}', protocol_imports))


def load_exceptions(project_root):
    """(entries, error). entries is a list of {'kind','text','kept_on'} dicts; error is None, or a
    message when the file exists but isn't valid (never silently treated as empty - that would hide
    earlier choices)."""
    path = Path(project_root) / EXCEPTIONS_RELPATH
    if not path.exists():
        return [], None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        entries = data['exceptions']
        if not isinstance(entries, list) or not all(
                isinstance(e, dict) and e.get('kind') in ('custom', 'missing') and isinstance(e.get('text'), str)
                for e in entries):
            raise ValueError('bad entry shape')
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as e:
        return [], f"{EXCEPTIONS_RELPATH} isn't a valid exceptions file ({e})"
    return entries, None


def save_exceptions(project_root, entries):
    """Write the exceptions file, or delete it when entries is empty."""
    path = Path(project_root) / EXCEPTIONS_RELPATH
    if not entries:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'version': 1, 'exceptions': entries}, indent=2),
                    encoding='utf-8', newline='\n')


# The Tower-Crane-owned paths inside a consumer project's own working tree - every hub-invoked
# writer (relocate.py, update_consumers.py) touches only these (fix_imports/apply_piece ->
# CLAUDE.md; apply_hook_command_fixes/apply_hook/apply_private -> .claude/settings.json;
# fix_skill_stubs/fix_adopted_stub_paths/apply_skill/apply_piece/apply_private -> .claude/skills/).
# disconnect_consumer.py additionally writes DISCONNECT_NOTES_FILENAME (the generated breadcrumb
# manifest a this-only local cleanup leaves behind), and new_consumer.py additionally writes
# FIRST_RUN_FILENAME - harmless no-op for the other writers, which never touch either filename.
# README.md joins this tuple the same way FIRST_RUN.md does: new_consumer.py writes it wholesale,
# once, only when absent, so it's safe to commit alongside everything else here.
# project_progress.md is deliberately NOT here despite new_consumer.py also writing it: unlike
# every path above, it's not wholly hub-owned (the hub only ever prepends one dated note to an
# otherwise user-owned continuity doc), so it needs its own narrower, pre-checked commit path -
# commit_consumer_progress_note() below, never this tuple. HUB_DISPATCH_RELPATH
# is tracked, host-invariant content - a real committable path, unlike HUB_POINTER_RELPATH, which
# is gitignored and must NEVER appear here (an explicit `git add` of a gitignored path stages it
# anyway, bypassing .gitignore).
CONSUMER_OWNED_PATHS = ('CLAUDE.md', 'README.md', '.claude/settings.json', '.claude/skills',
                         HUB_DISPATCH_RELPATH, '.gitignore', DISCONNECT_NOTES_FILENAME,
                         FIRST_RUN_FILENAME, EXCEPTIONS_RELPATH)


def scoped_status_paths(repo_path, candidate_paths):
    """Parsed (forward-slash, repo-relative) paths `git status --porcelain` reports as dirty,
    scoped to candidate_paths. Shared by _commit_scoped()'s own noop check and by a caller building
    a post-commit "what's still left dirty" close-out report -
    evidence over intent: reports what git actually shows right now, not what a code path believes
    it just committed. [] if repo_path has no `.git\\` at all."""
    repo_path = Path(repo_path)
    if not (repo_path / '.git').is_dir():
        return []
    result = subprocess.run(
        ['git', '-C', str(repo_path), 'status', '--porcelain', '--'] + list(candidate_paths),
        capture_output=True, text=True)
    paths = []
    for line in result.stdout.splitlines():
        p = line[3:].strip()  # porcelain: "XY <path>" (or "XY <path> -> <path>" for a rename)
        if ' -> ' in p:
            p = p.split(' -> ', 1)[1]
        paths.append(p)
    return paths


def _commit_scoped(repo_path, candidate_paths, message, log=None):
    """Shared git add/commit/push body for commit_consumer_changes()/commit_hub_changes() below -
    scoped add (candidate_paths only, never `-A`) so an unrelated in-progress edit elsewhere in
    that repo (the user's own client work, mid-edit; an unrelated design-doc draft in the hub's
    own outer repo) is never swept in. `candidate_paths` are checked via `git status --porcelain`
    directly rather than filtered by Path.exists() first, so a path this call deleted (e.g. a
    hard-deleted registry file, a disconnect's removed skill dir) is still committed correctly -
    git reports and stages a deletion for a path that no longer exists on disk just fine.

    Returns one of: 'not-a-repo' (no .git\\ here - nothing this function can do), 'noop' (nothing
    changed under candidate_paths), 'committed-pushed', 'committed-no-remote' (committed locally;
    no 'origin' remote configured to push to), 'commit-failed', 'push-failed'. Never raises on a
    git failure - reports it via the return value / `log` instead, so one repo's git trouble can't
    abort a batch run touching several."""
    repo_path = Path(repo_path)
    if not (repo_path / '.git').is_dir():
        return 'not-a-repo'

    candidate_paths = list(candidate_paths)

    def _git(git_args):
        return subprocess.run(['git', '-C', str(repo_path)] + git_args,
                               capture_output=True, text=True)

    if not scoped_status_paths(repo_path, candidate_paths):
        return 'noop'

    # `git add --` errors out and stages NOTHING AT ALL (even paths that DO exist) the moment any
    # single pathspec matches nothing - a real risk here since candidate_paths is a fixed set that
    # legitimately doesn't exist in full for every repo (e.g. a pre-indirection consumer has no
    # .claude/hooks/_hub_dispatch.py; commit_hub_changes() callers pass just one file, which may
    # since be deleted). `git ls-files --` is lenient about a missing pathspec and still reports an
    # already-tracked-but-now-deleted path (needed for the deletion case, and git add on that exact
    # path correctly stages the removal); union that with what's currently on disk to get exactly
    # what `git add` can safely be pointed at.
    tracked = _git(['ls-files', '--'] + candidate_paths).stdout.splitlines()
    on_disk = [p for p in candidate_paths if (repo_path / p).exists()]
    addable = sorted(set(tracked) | set(on_disk))
    if not addable:
        return 'noop'

    _git(['add', '--'] + addable)
    commit = _git(['commit', '-m', message])
    if commit.returncode != 0:
        if log:
            log(f"  [warn] commit failed in {repo_path}: {commit.stderr.strip() or commit.stdout.strip()}")
        return 'commit-failed'

    remotes = _git(['remote'])
    if 'origin' not in remotes.stdout.split():
        return 'committed-no-remote'

    push = _git(['push'])
    if push.returncode != 0:
        if log:
            log(f"  [warn] push failed in {repo_path}: {push.stderr.strip() or push.stdout.strip()}")
        return 'push-failed'
    return 'committed-pushed'


def _consumer_owned_prefix_match(f):
    """True if changed-file f (forward-slash, repo-relative) falls inside CONSUMER_OWNED_PATHS -
    exact match for a file entry, prefix match for the '.claude/skills' directory entry."""
    return any(f == p or f.startswith(p.rstrip('/') + '/') for p in CONSUMER_OWNED_PATHS)


def sync_consumer_repo(consumer_path, log=None):
    """Fast-forward consumer_path's own git repo to its current 'origin' tip - if a clean fast-
    forward is possible - BEFORE a caller reads/edits any CONSUMER_OWNED_PATHS file there.

    Every writer that regenerates CONSUMER_OWNED_PATHS content (relocate.py, new_consumer.py's
    host-merge/reconnect/adoption branches, disconnect_consumer.py's strip_local_references())
    reads whatever happens to be on disk right now and edits it in place. _reconcile_diverged_push()
    below only reacts to a stale-base commit AFTER it's already made and its push already
    rejected, and it can only cleanly recover when EVERYTHING origin gained in the interim falls
    inside CONSUMER_OWNED_PATHS - not when it also touches something outside that tuple
    (project_progress.md, deliberately excluded since it's user-owned). Pulling FIRST, before the
    edit is even computed, avoids creating the staleness at all in the common case (a clean tree
    that's purely behind, with no unpushed local work of its own) instead of trying to recover
    from it afterward.

    Deliberately conservative - a no-op (never raises, never partially mutates) unless ALL of: a
    real git repo, an 'origin' remote configured, a clean working tree (never pulls over
    in-progress work - the same safety gate _reconcile_diverged_push() already applies), a
    resolvable current branch, and the fetch itself succeeds. When behind, only ever fast-forwards
    (`merge --ff-only`) - never a real merge, so this can never produce a conflict of its own; if
    local has ALSO diverged (its own unpushed commits), the ff-only fails harmlessly and the
    caller proceeds exactly as it did before this function existed - today's push-then-reconcile
    path still catches that case unchanged.

    Returns True if a fast-forward actually happened, False in every no-op/already-current case -
    purely informational, no caller needs to branch on it."""
    repo_path = Path(consumer_path)
    if not (repo_path / '.git').is_dir():
        return False

    def _git(git_args):
        return subprocess.run(['git', '-C', str(repo_path)] + git_args,
                               capture_output=True, text=True)

    if 'origin' not in _git(['remote']).stdout.split():
        return False
    if _git(['status', '--porcelain']).stdout.strip():
        return False
    branch = _git(['rev-parse', '--abbrev-ref', 'HEAD']).stdout.strip()
    if not branch or branch == 'HEAD':
        return False
    if _git(['fetch', 'origin']).returncode != 0:
        return False
    counts = _git(['rev-list', '--left-right', '--count', f'HEAD...origin/{branch}']).stdout.split()
    if len(counts) != 2:
        return False
    _ahead, behind = counts
    if behind == '0':
        return False

    if _git(['merge', '--ff-only', f'origin/{branch}']).returncode != 0:
        return False
    if log:
        log(f"  [git] {repo_path}: fast-forwarded {behind} commit(s) from origin before editing.")
    return True


def _reconcile_diverged_push(consumer_path, message, log, config, imports, shared_root):
    """Real reconciliation for a rejected consumer push: CONSUMER_OWNED_PATHS content is entirely
    regenerable (not hand-authored), so a divergence confined to it never needs a real text merge.

    Only attempted when `config`/`shared_root` are given (a caller that omits them gets a plain
    push-failed report instead). Never raises; never touches the working tree unless BOTH safety
    conditions below hold. Returns
    'reconciled-pushed' on success, or None (caller falls through to reporting 'push-failed' as
    before) otherwise."""
    if shared_root is None:
        return None
    consumer_path = Path(consumer_path)
    shared_root = Path(shared_root)

    def _git(git_args):
        return subprocess.run(['git', '-C', str(consumer_path)] + git_args,
                               capture_output=True, text=True)

    if _git(['fetch', 'origin']).returncode != 0:
        return None
    branch = _git(['rev-parse', '--abbrev-ref', 'HEAD']).stdout.strip()
    if not branch or branch == 'HEAD':
        return None
    origin_tip = _git(['rev-parse', f'origin/{branch}']).stdout.strip()
    merge_base = _git(['merge-base', 'HEAD', f'origin/{branch}']).stdout.strip()
    if not origin_tip or not merge_base:
        return None
    if origin_tip == merge_base:
        # origin hasn't actually moved since our own base - the push failure wasn't caused by a
        # real divergence (network/auth/permissions instead), so there's nothing to reconcile and
        # resetting here would just discard the commit we're trying to push for no reason.
        return None

    # Safety gate: nothing outside what commit_consumer_changes() just committed may be dirty -
    # git reset --hard below would otherwise destroy unrelated in-progress work sitting elsewhere
    # in this same consumer repo.
    if _git(['status', '--porcelain']).stdout.strip():
        if log:
            log(f"  [warn] not auto-reconciling {consumer_path}: unrelated uncommitted changes "
                f"present in this repo - resolve the push conflict by hand.")
        return None

    origin_changed = [f for f in _git(['diff', '--name-only', f'{merge_base}..origin/{branch}'])
                       .stdout.splitlines() if f.strip()]
    outside = [f for f in origin_changed if not _consumer_owned_prefix_match(f)]
    if outside:
        if log:
            log(f"  [warn] not auto-reconciling {consumer_path}: origin's new commit(s) touch "
                f"{', '.join(outside)}, outside Tower-Crane-owned paths - needs a human merge.")
        return None

    if log:
        log(f"  [git] {consumer_path}: push rejected by a real divergence, but origin's side is "
            f"confined to Tower-Crane-owned paths ({', '.join(origin_changed) or '(none)'}) - "
            f"resetting to origin/{branch} and regenerating this host's own values instead of "
            f"merging.")
    if _git(['reset', '--hard', f'origin/{branch}']).returncode != 0:
        return None

    import_base = config.get('import_base')
    fix_imports(consumer_path, imports, import_base, dry_run=False, log=log)
    templates_dir = shared_root / 'templates'
    claude_md = consumer_path / 'CLAUDE.md'
    use_pointer = (claude_md.exists()
                   and HUB_POINTER_IMPORT_LINE in claude_md.read_text(encoding='utf-8'))
    fix_skill_stubs(consumer_path, templates_dir, import_base, dry_run=False, log=log,
                     use_pointer=use_pointer)
    fix_adopted_stub_paths(consumer_path, shared_root.parent, dry_run=False, log=log)
    fix_hub_pointer(consumer_path, config, imports, dry_run=False, log=log)
    fix_hub_dispatch_wrapper(consumer_path, shared_root, dry_run=False, log=log)

    result = _commit_scoped(consumer_path, CONSUMER_OWNED_PATHS, message, log=log)
    if result in ('committed-pushed', 'noop'):
        # 'noop' here means regeneration reproduced exactly what origin already had - already
        # reconciled, nothing further to push.
        return 'reconciled-pushed'
    return None


def commit_consumer_changes(consumer_path, message, log=None, config=None, imports=None,
                             shared_root=None):
    """Commit (and push, if a remote is configured) any pending change under a consumer
    project's OWN Tower-Crane-owned paths, into THAT PROJECT'S OWN git repo - never the hub's.

    A hub-invoked routine pass (relocate.py's path/hook regeneration, update_consumers.py's bulk
    push) writes directly into a consumer's working tree with no live session there to notice and
    checkpoint it, so this function closes that loop itself, every time, as the routine pass's own
    last step for that consumer.

    `config`/`imports`/`shared_root` are optional: when given, a rejected push is followed by one
    real reconciliation attempt via _reconcile_diverged_push() above, instead of a dead end.
    `imports` is the consumer's own list of imported piece names (registry `imported:` entries).

    Returns one of: 'not-a-repo', 'noop', 'committed-pushed', 'committed-no-remote',
    'commit-failed', 'push-failed', or 'reconciled-pushed' (a push conflict was auto-resolved by
    resetting and regenerating this host's own Tower-Crane-owned values - never a text merge).
    Never raises on a git failure - reports it via the return value / `log` instead.
    """
    result = _commit_scoped(consumer_path, CONSUMER_OWNED_PATHS, message, log=log)
    if result == 'push-failed' and config is not None:
        reconciled = _reconcile_diverged_push(consumer_path, message, log, config, imports or [],
                                               shared_root)
        if reconciled:
            return reconciled
    return result


def path_is_clean(repo_path, rel_path):
    """True if rel_path (forward-slash, repo-relative) has no pending changes in repo_path's
    working tree - including the case where rel_path doesn't exist yet at all (nothing to be
    dirty). False if repo_path has no `.git\\` (nothing this can verify, so a caller relying on
    'was it clean before I touched it' must treat unknown as not-safe-to-assume-clean).

    Built for callers that are about to make
    a hub-owned edit to a NOT-wholly-hub-owned file (project_progress.md), which call this immediately
    BEFORE making that edit, so the post-edit diff is guaranteed to be exactly their own addition
    if (and only if) this returned True."""
    repo_path = Path(repo_path)
    if not (repo_path / '.git').is_dir():
        return False
    result = subprocess.run(['git', '-C', str(repo_path), 'status', '--porcelain', '--', rel_path],
                             capture_output=True, text=True)
    return not result.stdout.strip()


def commit_consumer_progress_note(consumer_path, message, log=None):
    """Narrow, single-path companion to commit_consumer_changes() above, for project_progress.md
    specifically. Deliberately not folded into CONSUMER_OWNED_PATHS /
    commit_consumer_changes()'s all-paths-at-once commit, for two reasons:

    1. project_progress.md is not wholly hub-owned like everything in CONSUMER_OWNED_PATHS - the
       hub only ever prepends one dated note to an otherwise user-owned continuity doc. The caller
       MUST have already confirmed (via path_is_clean(), called immediately before making the
       edit) that this path's working tree was clean beforehand, so the diff this stages is
       guaranteed to be exactly that one prepended note and nothing swept-in from the user's own
       unrelated in-progress work. This function does not re-check that itself - the 'before' state
       is gone by the time this runs.
    2. Kept out of _reconcile_diverged_push()'s reconciliation path on purpose: that mechanism
       resets --hard to origin and regenerates only CONSUMER_OWNED_PATHS content on a push
       conflict, which is safe only because everything in that tuple is regenerable. A
       project_progress.md note is NOT regenerable - bundling it into a commit that reconciliation
       might reset away would silently discard real content with no error surfaced. A separate,
       narrower commit (no reconciliation attempted on push failure) avoids that risk entirely.

    Returns the same result vocabulary as _commit_scoped()."""
    return _commit_scoped(consumer_path, ('project_progress.md',), message, log=log)


def commit_hub_changes(project_root, paths, message, log=None):
    """Outer-repo analog of commit_consumer_changes() above: commits (and pushes, if 'origin' is
    configured) a registry-mutating routine's own write(s) into the outer hub repo itself,
    immediately at the point of mutation. `paths` is whatever specific file(s) that routine
    touched (e.g. ['consumers/<slug>.md']) - never a blanket add, same discipline as
    commit_consumer_changes()'s own CONSUMER_OWNED_PATHS scoping. Commit messages from this
    function use a distinct 'Registry: ...' prefix so hub git history stays legible about which
    commits were automatic vs. a human-authored 'Checkpoint: ...'.

    Returns the same result vocabulary as _commit_scoped() (no reconciliation path)."""
    return _commit_scoped(project_root, paths, message, log=log)


def print_diagnose_inline(config, path=None, slug=None, log=print):
    """Best-effort inline invocation of `check_tower_crane.py --diagnose`: shells out rather than
    importing (sidesteps an import cycle, since check_tower_crane.py itself imports from this
    module). Called from
    new_consumer.py's/disconnect_consumer.py's failure paths right before they raise, so the fact
    table prints inline ahead of the error instead of a bare error string. Never raises: a diagnose
    failure here must never mask the original fatal error it exists to add context to.
    """
    if not path and not slug:
        return
    script = Path(config['shared_root']) / 'scripts' / 'check_tower_crane.py'
    cmd = [config['python_launcher'], str(script), '--diagnose']
    if path:
        cmd += ['--path', str(path)]
    if slug:
        cmd += ['--slug', str(slug)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
        log(proc.stdout + proc.stderr)
    except OSError:
        pass
