#!/usr/bin/env python3
# _run_if_present.py - runs the hook script named by the first argument, or does nothing when it
# is not there. Copied to <Claude folder>\tower_crane\ by scripts\user_hook.py, outside the hub:
# a user-wide UserPromptSubmit hook whose script is missing blocks every prompt in every project,
# which a moved or deleted hub would otherwise cause.

import os
import runpy
import sys

if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
    sys.argv = sys.argv[1:]
    runpy.run_path(sys.argv[0], run_name='__main__')
