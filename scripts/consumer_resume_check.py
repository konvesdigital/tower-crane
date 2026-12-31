#!/usr/bin/env python3
"""
consumer_resume_check.py - the consumer-side `resume`'s already-scripted, notify-only checks,
chained into one call: a connected project's own `resume` asks "has the hub toolkit\\ I import
from fallen behind its own upstream" and "is this project ready on this machine," not the hub's own
host-perspective checks (this machine's own hook activation, the consumers\\ registry, other
consumers' stale paths - none of which a consumer session can meaningfully run against another
project's registry entry).

Runs, in order:
  1. update_toolkit.py --notify --consumer   (toolkit\\ dirty / incoming state - never
                                               merges; --consumer rephrases every message as
                                               informational-only, since none of --notify's hub-only
                                               fix verbs are reachable from here)
  2. check_tower_crane.py --write-guidance --consumer <slug>
                                             (this project only - its registry slug on this host;
                                               skipped if unregistered, which step 3 reports)
  3. readiness.py --project-root <root>      (what this project still needs on this machine)
  4. ticket_scan.py --project <name> <slug>  (open hub tickets mentioning this project; name and
                                               slug come from the registry - skipped if unregistered)
  5. shared_resource_resume_check.py --project-root <root>
                                             (adopted shared-resource references: broken/drifted)
  6. check_unpushed.py --project-root <root>
                                             (commits this project made, or sent to the hub as a ticket
                                               or shared-resource save, that never reached their remote)
  7. resume_digest.py --project-root <root>  (project_progress.md's live-state sections, capped,
                                               absent sections stated, plus the STATUS LIST, NEXT: line and NEXT LIST block)

Starts with a `Cell:` line (`Cell: <host_id> / <repo>`; --quick, for `quick resume`, prints that
line and the project_progress.md digest and runs none of the checks), prints each step's output
verbatim under a numbered header, and ends with a RESUME SUMMARY block: one line per area, each
either "clean" or what needs the operator, naming the section number to read for detail. The
summary also reports whether COMPLIANCE_GUIDANCE.md exists in the project - checked here, after
step 2 may have just written it.

All are guaranteed side-effect-free from this project's own perspective (none pulls/merges/
pushes toolkit\\ - that's the gated `update` action, run only in a session opened directly in the
hub) and always exit 0. Run this AFTER `git pull`, as its own call: step 2 audits project files and
step 6 reads project_progress.md, both of which a pull can change.

Usage: <python_launcher> consumer_resume_check.py [--project-root <path>]   (defaults to the current directory)
Run from anywhere; resolves the hub's toolkit\\ folder relative to this script's own location, not
the caller's cwd.
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_lib import get_shared_config, cell_line, check_launcher, running_interpreter
import resume_digest
from readiness import registry_slug_for, registry_entry_for

SHARED_ROOT = Path(__file__).resolve().parent.parent  # toolkit\


def _run(python_launcher, script_name, extra_args=None):
    script = SHARED_ROOT / 'scripts' / script_name
    proc = subprocess.run(
        [python_launcher, str(script)] + (extra_args or []),
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
    )
    output = (proc.stdout + proc.stderr).strip()
    if proc.returncode != 0 and 'Traceback' in proc.stderr:
        output = f"[CRASHED: {script_name} exited {proc.returncode}]" + chr(10) + output
    return output if output else '(nothing to report)'


def _toolkit_current(output):
    """Whether section 1 leaves nothing to look at. The update check prints nothing for a version
    the hub rejected, and can print a warning above its `up to date` line. Uncommitted hub changes
    are not a consumer's to act on."""
    if '[WARN]' in output:
        return False
    rest = [l for l in output.splitlines() if 'has uncommitted changes' not in l]
    return all('is up to date' in l or l == '(nothing to report)' for l in rest)


def _summary_lines(outputs, project_root, slug):
    """One line per area from the numbered step outputs (list of str, steps 1-7, '' if skipped)."""
    out = []
    crashed = [str(i) for i, o in enumerate(outputs, 1) if o.startswith('[CRASHED:')]
    if crashed:
        out.append("script crashes: section(s) " + ", ".join(crashed) + " - their checks did not complete")
    upd, comp, ready, tick, shared, unpushed = (outputs[0], outputs[1], outputs[2], outputs[3],
                                                outputs[4], outputs[5])

    out.append("hub toolkit: " + ("current (nothing to review)" if _toolkit_current(upd)
                                  else "NEEDS A LOOK - read section 1"))

    m = re.search(r'Summary: (\d+) passed, (\d+) warning\(s\), (\d+) failure\(s\)', comp)
    if not slug:
        out.append("compliance: SKIPPED (project unregistered on this host)")
    elif m:
        passed, warn, fail = (int(x) for x in m.groups())
        out.append("compliance: " + ("clean" if not (warn or fail) else
                                     f"{fail} failure(s), {warn} warning(s) - read section 2"))
    else:
        out.append("compliance: NO VERDICT - read section 2")
    guidance = Path(project_root) / 'COMPLIANCE_GUIDANCE.md'
    out.append("compliance guidance file: " + (f"PRESENT at {guidance} - read it per the compliance "
                                              "protocol" if guidance.exists() else "absent"))

    flags = [l for l in ready.splitlines() if l.startswith(('[TODO]', '[UNKNOWN]', '[HUB-MISMATCH]'))]
    out.append("readiness: " + ("clean" if not flags else f"{len(flags)} line(s) need the operator - read section 3"))

    m = re.search(r"needs this project's attention \((\d+)\)", tick)
    if tick.startswith('[CRASHED:'):
        out.append("tickets: SCAN CRASHED - read section 4")
    elif m is None:
        out.append("tickets: " + ("SKIPPED (project unregistered on this host)" if not slug
                                  else "NO VERDICT - read section 4"))
    else:
        hits = re.findall(r'^\s+\[(awaiting_consumer|unknown_state|verify_request)\] .*\n.*\n'
                          r'\s+names this project: (yes|NO)', tick, re.MULTILINE)
        mine = [label for label, names in hits if names == 'yes']
        out.append(f"tickets: {len(mine)} awaiting this project"
                   + (f" ({', '.join(mine)}) - detail in section 4" if mine else "")
                   + (f"; {len(hits) - len(mine)} other flagged ticket(s) do not name it" if len(hits) > len(mine) else ""))

    closed = [l for l in tick.splitlines() if l.strip().startswith('[CLOSED-FOLLOWUP]')]
    if closed:
        out.append(f"closed tickets still listed as open work: {len(closed)} - read section 4")

    sflags = [l for l in shared.splitlines() if l.startswith(('[FAIL]', '[HOST-GAP]', '[DRIFT]'))]
    out.append("shared resources: " + ("clean" if not sflags else f"{len(sflags)} flagged line(s) - read section 5"))
    stranded = [l for l in unpushed.splitlines() if l.startswith('[UNPUSHED]')]
    out.append("unpushed commits: " + ("none" if not stranded else
                                       f"{len(stranded)} - read section 6 for the fix command"))
    return out


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description="Consumer-side resume checks, chained.")
    parser.add_argument('--project-root', default=str(Path.cwd()),
                         help="This project's root. Defaults to the current directory.")
    parser.add_argument('--quick', action='store_true',
                         help="`quick resume`: print the Cell line and the project_progress.md "
                              "digest, and run none of the checks.")
    args = parser.parse_args()
    # Resolve once, before any use or forwarding to sub-scripts: a relative value ("." / "..\Foo")
    # would otherwise read as "unregistered" instead of resolving.
    args.project_root = str(Path(args.project_root).expanduser().resolve())
    if args.quick:
        print(cell_line(args.project_root))
        sys.argv = [sys.argv[0], '--project-root', args.project_root]
        resume_digest.main()
        return

    cfg = get_shared_config(SHARED_ROOT)
    launcher = cfg['python_launcher']
    launcher_status, launcher_detail = check_launcher(launcher)
    if launcher_status != 'ok':
        # The interpreter running this script is proof a working one exists; use it for the checks.
        launcher = running_interpreter() or launcher
    slug = registry_slug_for(args.project_root)
    entry = registry_entry_for(args.project_root)
    # Both forms a ticket's text uses (display name + slug), taken from the registry - never guessed.
    ticket_args = (['--project', entry['name'], slug, '--project-root', args.project_root]
                   if entry and entry.get('name') else None)

    checks = [
        ('update_toolkit.py --notify --consumer', 'update_toolkit.py', ['--notify', '--consumer']),
        (f'check_tower_crane.py --write-guidance --consumer {slug or "(unregistered)"}',
         'check_tower_crane.py',
         ['--write-guidance', '--consumer', slug] if slug else None),
        ('readiness.py', 'readiness.py', ['--project-root', args.project_root]),
        (f'ticket_scan.py --project {slug or "(unregistered)"}', 'ticket_scan.py', ticket_args),
        ('shared_resource_resume_check.py', 'shared_resource_resume_check.py',
         ['--project-root', args.project_root]),
        ('check_unpushed.py', 'check_unpushed.py', ['--project-root', args.project_root]),
        ('resume_digest.py', 'resume_digest.py', ['--project-root', args.project_root]),
    ]

    print("=== consumer_resume_check.py - consolidated consumer resume checks ===")
    print(cell_line(args.project_root))
    if launcher_status != 'ok':
        print(f"[LAUNCHER-STALE] the hub's python_launcher is not usable on this host "
              f"({launcher_status}): {launcher_detail}.")
        print(f"  Fix (run from the hub): `{running_interpreter()} <hub root>/toolkit/scripts/"
              f"setup_machine_preflight.py --reset-launcher`.")
    if not slug:
        print(f"[UNREGISTERED] no consumers\\ entry lists this host at {args.project_root} - "
              "steps that need the registry are skipped (check the path, or run `connect project`).")
    outputs = []
    for i, (label, script_name, extra_args) in enumerate(checks, 1):
        print(f"\n--- {i}/{len(checks)}: {label} ---")
        if extra_args is None:
            print("(skipped - this project isn't registered on this host; see readiness below)")
            outputs.append('')
            continue
        text = _run(launcher, script_name, extra_args)
        outputs.append(text)
        print(text)
    print("\n=== RESUME SUMMARY ===")
    for line in _summary_lines(outputs, args.project_root, slug):
        print(line)
    print("\n=== end resume checks ===")


if __name__ == '__main__':
    main()
