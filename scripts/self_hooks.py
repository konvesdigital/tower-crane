#!/usr/bin/env python3
"""
self_hooks.py - toggle tower_crane's own hooks on for this repo/machine (self-use / dogfooding),
off by default.

Every available tool has a canonical opt-in snippet at templates\\optins\\<tool>.json.

An opt-in snippet may carry a 'hooks' key (merged into .claude\\settings.local.json) and/or a
'skills' key - a list of Track-1 skill names whose canonical templates\\skills\\<name>\\SKILL.md
gets copied into this hub's own .claude\\skills\\<name>\\SKILL.md. Any {{IMPORT_BASE}} placeholder
in the canonical stub is resolved using this hub's own computed import_base before the copy is
written; a stub with no such placeholder is unaffected.

  --list              (default) show every available tool and whether it's currently on here.
  --enable <tool>     merge templates\\optins\\<tool>.json's hook(s) into .claude\\settings.local.json.
  --disable <tool>    remove them again.
  --check-defaults    read-only; prints [SELF-USE-OFF] <tool> for each DEFAULT_SELF_USE tool that's off,
                       and [SELF-USE-STALE] <tool> for each hook entry whose script was retired.
  --remove-stale      remove those retired-tool hook entries from .claude\\settings.local.json.
  --enable-defaults   --enable every DEFAULT_SELF_USE tool.
  --refresh           replace any enabled hook whose command differs only in launcher/path prefix with
                       the current one (run after a python_launcher change); turns nothing on.

Every run also rewrites .claude\\self_hooks_status.md, a plain human-readable mirror of current
on/off state.

Both .claude\\settings.local.json and .claude\\self_hooks_status.md are gitignored: personal/
per-machine state, never committed, never shipped in a release.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_lib import (
    get_shared_config, get_expanded_optin, materialize_skill_stub, dead_hook_tools, strip_dead_hooks,
    launcher_hint,
)

SHARED_ROOT = Path(__file__).resolve().parent.parent
# Self-use always targets this hub's own repo: .claude\ (where Claude Code writes session state)
# lives at the outer root, one level above SHARED_ROOT (toolkit\).
PROJECT_ROOT = SHARED_ROOT.parent
OPTINS_DIR = SHARED_ROOT / 'templates' / 'optins'
SKILLS_DIR = SHARED_ROOT / 'templates' / 'skills'
CLAUDE_DIR = PROJECT_ROOT / '.claude'
SETTINGS_PATH = CLAUDE_DIR / 'settings.local.json'
STATUS_PATH = CLAUDE_DIR / 'self_hooks_status.md'
SKILLS_INSTALL_DIR = CLAUDE_DIR / 'skills'
DEFAULT_SELF_USE = ('hub_commands', 'capability_relationships')


def write_utf8(path, content):
    # Writes utf-8 with no BOM; newline='\n' keeps embedded '\n' as LF, not CRLF.
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8', newline='\n')


def available_tools():
    return sorted(p.stem for p in OPTINS_DIR.glob('*.json'))


def _localize(optin, config):
    """Self-use hook commands never need to be an absolute, rename-fragile path: self-use always
    runs this same hub's own toolkit\\ nested one level under its own project root (SHARED_ROOT ==
    PROJECT_ROOT / 'toolkit'). Once get_expanded_optin has substituted the concrete
    {{SHARED_ROOT}} path, swaps that absolute prefix back out for Claude Code's own
    $CLAUDE_PROJECT_DIR env var, so the command resolves correctly regardless of where this repo
    is later moved or renamed."""
    prefix = config['shared_root']
    for groups in optin.get('hooks', {}).values():
        for grp in groups:
            for h in grp.get('hooks', []):
                if 'command' in h and prefix in h['command']:
                    h['command'] = h['command'].replace(prefix, '$CLAUDE_PROJECT_DIR/toolkit')
    return optin


def _load_optin(tool, optins_dir, config):
    return _localize(get_expanded_optin(optins_dir / f"{tool}.json", config), config)


def load_settings():
    if SETTINGS_PATH.exists():
        settings = json.loads(SETTINGS_PATH.read_text(encoding='utf-8'))
        if settings is None:
            settings = {}
    else:
        settings = {}
    settings.setdefault('hooks', {})
    return settings


def save_settings(settings):
    write_utf8(SETTINGS_PATH, json.dumps(settings, indent=2))


# Normalize a hook-group dict to a comparable string. Collapses '\\\\' -> '/' so a canonical
# forward-slash command and a compressed-JSON escaped-backslash command compare equal.
def _normalize(entry):
    return json.dumps(entry, separators=(',', ':')).replace('\\\\', '/')


def _hooks_on(optin, settings):
    hooks = settings.get('hooks') if isinstance(settings, dict) else None
    for evt, groups in optin['hooks'].items():
        canon = [_normalize(g) for g in groups]
        have = []
        if isinstance(hooks, dict) and evt in hooks:
            have = [_normalize(e) for e in hooks[evt]]
        if any(entry not in have for entry in canon):
            return False
    return True


def _skills_on(optin, config):
    for name in optin['skills']:
        canon_path = SKILLS_DIR / name / 'SKILL.md'
        installed_path = SKILLS_INSTALL_DIR / name / 'SKILL.md'
        if not installed_path.exists():
            return False
        expected = materialize_skill_stub(canon_path, config['import_base'])
        if installed_path.read_text(encoding='utf-8') != expected:
            return False
    return True


def tool_audience(tool):
    """The opt-in snippet's optional 'audience' note, or '' when it has none."""
    optin = json.loads((OPTINS_DIR / f"{tool}.json").read_text(encoding='utf-8'))
    return optin.get('audience', '')


def tool_status(tool, settings, config):
    """Returns 'on' / 'off' / 'n/a' (n/a = the opt-in snippet has neither a 'hooks' nor a 'skills'
    key - nothing here to toggle yet). 'on' requires every declared hook AND every declared skill
    (whichever keys are present) to already match; a mismatched/missing skill copy counts as 'off',
    same as a missing hook entry."""
    optin = _load_optin(tool, OPTINS_DIR, config)
    has_hooks = 'hooks' in optin
    has_skills = 'skills' in optin
    if not has_hooks and not has_skills:
        return 'n/a'
    if has_hooks and not _hooks_on(optin, settings):
        return 'off'
    if has_skills and not _skills_on(optin, config):
        return 'off'
    return 'on'


def write_status(config, settings=None):
    if settings is None:
        settings = load_settings()
    tools = available_tools()
    lines = [
        "# Self-use hooks status (this machine only)",
        "",
        "Regenerated by `scripts\\self_hooks.py` - do not hand-edit, it is overwritten on the next "
        "run. Mirrors `.claude\\settings.local.json` (gitignored: personal/per-machine, never "
        "committed, never shipped in a release).",
        "",
        "| Tool | Status |",
        "|---|---|",
    ]
    if not tools:
        lines.append("| _(none available yet)_ | |")
    else:
        for t in tools:
            note = f" ({tool_audience(t)})" if tool_audience(t) else ""
            lines.append(f"| {t} | {tool_status(t, settings, config).upper()}{note} |")
    lines += [
        "",
        f"Toggle: `{launcher_hint()} scripts\\self_hooks.py --enable <tool>` / `--disable <tool>`. "
        f"List with `{launcher_hint()} scripts\\self_hooks.py --list`.",
    ]
    write_utf8(STATUS_PATH, '\n'.join(lines) + '\n')


def cmd_list(config):
    settings = load_settings()
    tools = available_tools()
    print("=== self_hooks.py: available tools ===")
    if not tools:
        print("  (none - no templates\\optins\\*.json found)")
    for t in tools:
        note = f"  - {tool_audience(t)}" if tool_audience(t) else ""
        print(f"  [{tool_status(t, settings, config)}] {t}{note}")
    write_status(config, settings)
    print()
    print(f"Status mirror: {STATUS_PATH}")
    print(f"Toggle: {launcher_hint()} scripts\\self_hooks.py --enable <tool> / --disable <tool>")


def _enable_skills(optin, config):
    changed = False
    for name in optin['skills']:
        canon_path = SKILLS_DIR / name / 'SKILL.md'
        if not canon_path.exists():
            raise RuntimeError(f"Canonical skill stub missing for '{name}': {canon_path}")
        installed_path = SKILLS_INSTALL_DIR / name / 'SKILL.md'
        canon_content = materialize_skill_stub(canon_path, config['import_base'])
        if not installed_path.exists() or installed_path.read_text(encoding='utf-8') != canon_content:
            write_utf8(installed_path, canon_content)
            changed = True
    return changed


def _disable_skills(optin):
    changed = False
    for name in optin['skills']:
        installed_path = SKILLS_INSTALL_DIR / name / 'SKILL.md'
        if installed_path.exists():
            installed_path.unlink()
            changed = True
        skill_dir = installed_path.parent
        if skill_dir.exists() and not any(skill_dir.iterdir()):
            skill_dir.rmdir()
    return changed


def _script_of(command):
    """The quoted hook-script path a hook command runs (its last "..." token), '' if none. Two
    commands with the same script but different text differ only in the launcher or path prefix."""
    parts = re.findall(r'"([^"]+)"', command or '')
    return parts[-1].replace('\\', '/') if parts else ''


def refresh_changed_commands(settings, config):
    """For every tool whose hook is present in `settings` under an OLDER command (same script, a
    different launcher or prefix), replace that entry with the current canonical one. Never turns a
    tool on that is off. Returns the tools refreshed. This is what keeps a launcher change from
    leaving a stale `python ...` hook behind next to the new one."""
    refreshed = []
    for tool in available_tools():
        optin = _load_optin(tool, OPTINS_DIR, config)
        for evt, groups in optin.get('hooks', {}).items():
            existing = settings.get('hooks', {}).get(evt)
            if not existing:
                continue
            for canon in groups:
                want = {_script_of(h.get('command')) for h in canon.get('hooks', [])} - {''}
                for i, entry in enumerate(existing):
                    have = {_script_of(h.get('command')) for h in entry.get('hooks', [])} - {''}
                    if have and have == want and _normalize(entry) != _normalize(canon):
                        existing[i] = canon
                        if tool not in refreshed:
                            refreshed.append(tool)
    return refreshed


def cmd_refresh(config):
    settings = load_settings()
    refreshed = refresh_changed_commands(settings, config)
    if refreshed:
        save_settings(settings)
        print("Refreshed hook command(s) for: " + ', '.join(refreshed))
    else:
        print("Every enabled hook already uses the current command - nothing to refresh.")
    write_status(config, settings)


def cmd_enable(tool, config):
    optin_path = OPTINS_DIR / f"{tool}.json"
    if not optin_path.exists():
        raise RuntimeError(f"Unknown tool '{tool}' - no opt-in snippet at {optin_path}. "
                            f"Available: {', '.join(available_tools()) or '(none)'}")
    optin = _localize(get_expanded_optin(optin_path, config), config)
    if 'hooks' not in optin and 'skills' not in optin:
        raise RuntimeError(f"'{tool}' has nothing to enable (no 'hooks' or 'skills' key in {optin_path}).")

    changed = False
    settings = load_settings()
    changed = bool(refresh_changed_commands(settings, config))
    if 'hooks' in optin:
        for evt, groups in optin['hooks'].items():
            existing = settings['hooks'].setdefault(evt, [])
            existing_norm = [_normalize(e) for e in existing]
            for entry in groups:
                if _normalize(entry) not in existing_norm:
                    existing.append(entry)
                    changed = True
        save_settings(settings)
    if 'skills' in optin:
        changed = _enable_skills(optin, config) or changed
    write_status(config, settings)
    if changed:
        print(f"Enabled '{tool}' for this machine.")
    else:
        print(f"'{tool}' was already enabled - no change.")


def cmd_disable(tool, config):
    optin_path = OPTINS_DIR / f"{tool}.json"
    if not optin_path.exists():
        raise RuntimeError(f"Unknown tool '{tool}' - no opt-in snippet at {optin_path}. "
                            f"Available: {', '.join(available_tools()) or '(none)'}")
    optin = _localize(get_expanded_optin(optin_path, config), config)
    if 'hooks' not in optin and 'skills' not in optin:
        raise RuntimeError(f"'{tool}' has nothing to disable (no 'hooks' or 'skills' key in {optin_path}).")

    changed = False
    settings = load_settings()
    if 'hooks' in optin:
        for evt, groups in optin['hooks'].items():
            canon = [_normalize(g) for g in groups]
            have = settings['hooks'].get(evt, [])
            kept = [e for e in have if _normalize(e) not in canon]
            if len(kept) != len(have):
                changed = True
            if kept:
                settings['hooks'][evt] = kept
            else:
                settings['hooks'].pop(evt, None)
        save_settings(settings)
    if 'skills' in optin:
        changed = _disable_skills(optin) or changed
    write_status(config, settings)
    if changed:
        print(f"Disabled '{tool}' for this machine.")
    else:
        print(f"'{tool}' was not enabled - no change.")


def cmd_check_defaults(config):
    settings = load_settings()
    for t in DEFAULT_SELF_USE:
        if tool_status(t, settings, config) != 'on':
            print(f"[SELF-USE-OFF] '{t}' is a default hub self-use tool but is off on this machine "
                  f"- run: {launcher_hint()} toolkit/scripts/self_hooks.py --enable-defaults")
    for t in dead_hook_tools(settings, SHARED_ROOT):
        print(f"[SELF-USE-STALE] .claude\\settings.local.json still runs '{t}', whose hook script no longer "
              f"exists - it errors every time it fires, and on a UserPromptSubmit hook it blocks every "
              f"prompt. Run: {launcher_hint()} toolkit/scripts/self_hooks.py --remove-stale")


def cmd_remove_stale(config):
    settings = load_settings()
    dead = dead_hook_tools(settings, SHARED_ROOT)
    if not dead:
        print("No stale hook entries in .claude\\settings.local.json - no change.")
        return
    strip_dead_hooks(settings, dead)
    save_settings(settings)
    write_status(config, settings)
    print("Removed stale hook entries for: " + ', '.join(dead))


def cmd_enable_defaults(config):
    for t in DEFAULT_SELF_USE:
        cmd_enable(t, config)


def main():
    parser = argparse.ArgumentParser(
        description="Toggle tower_crane's own hooks on for this repo/machine (self-use, off by default)."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--list', action='store_true',
                        help="List available tools and current on/off state here. Default if no flag given.")
    group.add_argument('--enable', metavar='TOOL', help="Turn a tool on for this machine.")
    group.add_argument('--disable', metavar='TOOL', help="Turn a tool off for this machine.")
    group.add_argument('--check-defaults', action='store_true',
                        help="Report default self-use tools that are off here. Read-only.")
    group.add_argument('--remove-stale', action='store_true',
                        help="Remove hook entries whose tool script no longer exists in toolkit\\hooks.")
    group.add_argument('--enable-defaults', action='store_true',
                        help="Turn on every default self-use tool for this machine.")
    group.add_argument('--refresh', action='store_true',
                        help="Replace enabled hooks that still carry an older launcher/prefix.")
    args = parser.parse_args()

    config = get_shared_config(SHARED_ROOT)

    if args.enable:
        cmd_enable(args.enable, config)
    elif args.disable:
        cmd_disable(args.disable, config)
    elif args.check_defaults:
        cmd_check_defaults(config)
    elif args.remove_stale:
        cmd_remove_stale(config)
    elif args.enable_defaults:
        cmd_enable_defaults(config)
    elif args.refresh:
        cmd_refresh(config)
    else:
        cmd_list(config)


if __name__ == '__main__':
    main()
