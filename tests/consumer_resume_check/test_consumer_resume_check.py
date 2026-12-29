#!/usr/bin/env python3
"""
test_consumer_resume_check.py - the `hub toolkit:` line of the consumer resume summary.

Usage: <python_launcher> tests\\consumer_resume_check\\test_consumer_resume_check.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import consumer_resume_check as crc  # noqa: E402

CURRENT = '[update check] toolkit\\ is up to date - nothing to review.'
DIRTY = "[update check] the hub's toolkit\\ has uncommitted changes - informational only."
MISMATCH = "[update check] [WARN] the hub's toolkit\\ 'origin' remote does not match its upstream."
AHEAD = "[update check] toolkit\\'s public upstream has moved ahead (2 commit(s))."
REJECTED = '(nothing to report)'  # what _run returns when the check prints nothing

FAILS = []


def check(name, output, current):
    lines = crc._summary_lines([output] + [''] * 6, '.', None)
    line = next(l for l in lines if l.startswith('hub toolkit:'))
    good = line == ('hub toolkit: current (nothing to review)' if current
                    else 'hub toolkit: NEEDS A LOOK - read section 1')
    print(f'{"PASS" if good else "FAIL"}: {name}')
    if not good:
        FAILS.append(name)


def main():
    check('up to date', CURRENT, True)
    check('rejected update prints nothing', REJECTED, True)
    check('uncommitted changes, up to date', DIRTY + '\n' + CURRENT, True)
    check('uncommitted changes, rejected update', DIRTY, True)
    check('origin mismatch, up to date', MISMATCH + '\n' + CURRENT, False)
    check('origin mismatch, rejected update', MISMATCH, False)
    check('upstream ahead', AHEAD, False)
    check('script crashed', '[CRASHED: update_toolkit.py exited 1]\nTraceback', False)
    print(f'\n{len(FAILS)} failure(s)')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
