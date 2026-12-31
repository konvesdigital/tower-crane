# Adding / removing a consumer (AGENTS.md companion)

Full mechanics for the `"connect project"`, `"disconnect project"`, `"remove"`/`"uninstall"`, and
`"migrate consumer to reference-indirection"` triggers named in `AGENTS.md`'s Procedures section.
Read this file when any of those fire — it is not preloaded.

## Adding a consumer
**Trigger: "connect project".** Ask new-from-scratch vs. existing project first, then always ask
**local to this machine only, or available to all connected machines?** — the answer is never
assumed and never depends on how many machines the hub already has. Either path, the consumer ends
up in the registry (`consumers\<slug>.md`) and floats on this repo's HEAD.
1. **New project from scratch** — `toolkit/scripts/new_consumer.py --target-path <abs path> --project-name
   "<Full Title>" --scope local|multi_machine` (per the question above; default `local`). Writes ALL
   consumer files (`.claude\settings.json`, `CLAUDE.md` with `@import` lines, skeleton
   `project_progress.md`) plus the registry entry. Defaults: opts into
   `consistency_check` and `memory_sync_hook`, imports `filing` + `compliance` + `continuity`. Flags (real `argparse`
   form): `--tools` (space-separated list; pass with no values for a consumer with no hooks) for
   which shared tools to opt into, `--private-tools` (space-separated list) for which
   `toolkit_private\` hooks/skills to opt into, `--no-memory-sync` to leave the project out of
   sync (see "Memory sync" below), `--no-continuity` to skip the continuity
   protocol piece, `--force` to overwrite an existing `CLAUDE.md`/`project_progress.md`. Ends
   with a readiness report (see "What's left after connecting," below).
2. **Existing (hand-copied) project, never Tower-Crane-shaped** — same `toolkit/scripts/new_consumer.py`
   invocation as #1, pointed at the project's existing local folder, run directly from this hub
   session (register.md's old courier-and-ticket detour is retired — this used to require copying
   that file into the target project and filing a ticket back here from a separate session).
   `new_consumer.py` detects a `CLAUDE.md` with no `## Tower Crane In Use`
   heading and no protocol-piece `@import` line and treats it as a recognized, safe-to-automate
   shape: the entire existing file (project overview, any hand-added content) is left untouched
   and the live "Tower Crane In Use" / "Shared Workflow Protocol" sections are appended, the same
   way item 4's reconnect branch works. Before invoking it, inventory the project by hand first:
   read `.claude\settings.json` for any hook already pointing at `tower_crane\hooks\` and pass
   those tool names via `--tools` so they land in the registry's `opted_in:` list. Also ask **local
   to this machine only, or available to all connected machines?** the same as #1 (`--scope`).
   **Routing check first:** if the target `CLAUDE.md` already contains `## Tower Crane
   (disconnected)`, this is NOT this case — it's a previously disconnected project; route through
   item 4 instead. If it already carries live Tower Crane content but no registry entry, that's
   registry drift, not adoption — `new_consumer.py` refuses to guess and points at
   `troubleshoot_project_connection.md` instead of silently forcing a match.
3. **Already registered, connecting another machine** — same `new_consumer.py` invocation as #1,
   pointed at wherever this project lives on THIS machine. The slug collision is detected
   automatically and routes into an additive `hosts.<this_host_id>` merge instead of erroring or
   overwriting — `scope`
   self-corrects to `multi_machine` the moment a 2nd host lands, regardless of what was asked at
   original registration. If the target folder already has files (a physical copy, a hand-recovered
   clone), the host-merge branch patches only what's stale in place — `CLAUDE.md`'s `@import`
   lines, `settings.json`'s hook command(s), and any drifted `.claude\skills\` stub — via
   `relocate.py`'s own regeneration logic, and never touches `project_progress.md` or (re)writes
   `FIRST_RUN.md`. If the target folder is empty and the registry has a `remote:` on record,
   it's cloned from there before any scaffolding runs; pass
   `--no-clone` to scaffold a blank folder instead. If the target folder is empty and the registry
   has **no** `remote:` on record (an older registration, or the project was never pushed
   anywhere), **ask the user for the project's git remote URL**, then `git clone <url>
   <target-path>` directly before calling `new_consumer.py` — the folder is no longer empty at
   that point, so the same patch-in-place branch above handles it, and the registry-write step
   backfills `remote:` from the freshly cloned `.git\` automatically (seed-once, never overwrites
   an existing value), so future connects for this project skip the question. If the user has no
   remote either, fall back to asking them to get the files onto this machine themselves (copy or
   clone) before repeating this same invocation. Recovering a lost/corrupted local clone is the
   same flow — empty the broken folder first, then run this same invocation.
4. **Reconnecting a previously disconnected project** — same `new_consumer.py` invocation as #1,
   pointed at the project's existing local folder (its registry entry is gone — a full disconnect
   hard-deletes it — but the local files, including real project history, are still there).
   `new_consumer.py` detects the `## Tower Crane (disconnected)` marker in `CLAUDE.md`, strips just
   that section, and re-appends the live "Tower Crane In Use" / "Shared Workflow Protocol" sections
   — everything else in `CLAUDE.md` (the real project overview, any hand-added content) is left
   untouched, and the stale `TOWER_CRANE_DISCONNECT_NOTES.md` is deleted (superseded — the
   connection is live again). Never needs `--force`; this is a recognized shape, not the ambiguous
   collision that gate exists to protect against. A fresh registry entry is written, but the
   original `registered:` date is recovered where possible rather than always stamped with today
   (read from a surviving
   `TOWER_CRANE_DISCONNECT_NOTES.md`, else the oldest hub-git-log commit touching
   `consumers\<slug>.md`, else today as a last resort). The per-host `since:` date is still always
   today, since that genuinely reflects when *this host* connected.

**Every file `new_consumer.py` touches decides its own fate from its own most-direct signal — a
per-file model, not a shared classification tied to specific numbered items above:**
`.claude\settings.json` and
`.claude\skills\*` key off their own path's existence; `CLAUDE.md` decides its own content from
its own signal chain (does *this file* carry the disconnected marker, or does a surviving
`TOWER_CRANE_DISCONNECT_NOTES.md` prove it was connected before); `project_progress.md` keys on
its own presence alone (present → always preserved with a dated note, absent → skeleton built);
`TOWER_CRANE_DISCONNECT_NOTES.md` is deleted unconditionally the moment a connection succeeds,
regardless of which branch fired.

**What's left after connecting** is never a static checklist: `new_consumer.py` no longer writes
`FIRST_RUN.md`. Its close-out ends with `readiness.py`'s report for the target path — git present,
`origin` set (optional), Tower Crane setup files committed, folder trust and CLAUDE.md
import approval (read best-effort from `~/.claude.json`, an undocumented Claude Code file — a
missing key reports `[UNKNOWN]`, never a guess), overview placeholder (`<!-- FIRST_RUN:` marker)
filled in, and the registry agreeing with this machine. Only what's actually missing is listed, on
every branch. The same check re-runs at every `resume`: the consumer's own
(`consumer_resume_check.py`) and the hub's (`resume_check.py`, via `readiness.py --hub`, for every
consumer registered on this host) — so a project that reached a half-set-up state any other way
(hand-copied, cloned onto a new machine, old disconnect) is caught too. A legacy `FIRST_RUN.md`
still on disk is reported for deletion.

**Shared-resource categories.** Ask this for every project not yet in the registry (items 1, 2 and
4), the same way whether or not it was ever connected before. Do not look up what it followed earlier.
1. Run `toolkit/scripts/new_consumer.py --list-categories`. No categories → skip the rest.
2. Read the project's own `CLAUDE.md` and `README.md`, if any, and ask which categories apply,
   suggesting those the files point to. None is a valid answer.
3. Pass the answer as `--categories <names>` on the `new_consumer.py` run. It records the
   subscription and installs those categories' private skills.
4. After the run, update the project's "Adopted Shared Resources" listing for them
   (`templates\shared_resources.md`, "Backfilling").

**Memory sync.** Every project not yet in the registry gets `memory_sync_hook`, even when
`--tools` lists other tools. Tell the user before the run: this project's Claude memory and the
shared resources it follows will travel through the hub's private remote to their other machines,
what is pushed stays in that repo's git history, and they can leave the project out
(`--no-memory-sync`). A registered project keeps what its registry entry records. After the run,
report sync from `toolkit/scripts/sharing.py show --project <slug>`: on, off on this machine, not
installed, or broken.

Either path: run `toolkit/scripts/check_tower_crane.py` to confirm the consumer validates clean.

## Disconnecting a consumer
**Trigger: "disconnect project"** — reciprocal with `"connect project"`. Runs
`toolkit/scripts/disconnect_consumer.py --slug <slug> --mode this-only|all-but-this|all`:
it drops the target host(s)' `hosts.<id>` entries from the registry, and — for this
machine's own connection specifically — strips `CLAUDE.md`'s `@import` lines,
`.claude\settings.json`'s hook entries + the `Read` permission rule, and every
`.claude\skills\<name>\` directory from the local copy, then prints a close-out summary of exactly
what it found and removed. That summary is the authoritative record — relay it, don't predict it in
advance. It also removes the skills made by adopting a shared resource and the shared-resource copies
in this machine's memory for the project. The project's own memory, anything it made from an insight
and `COMPLIANCE_GUIDANCE.md`'s broadcast section stay.

Two things are required to run it — ask for whichever isn't already stated in the request:
1. **Which consumer.** Identify from the registry (`consumers\<slug>.md`) — never infer from a Next
   Up/Work Log entry or other conversational context.
2. **Which mode.** This machine only, every other machine (keep this one), or everywhere.

First run `toolkit/scripts/sharing.py show --project <slug>`. If it lists core entries, say they
stop loading there, and that the user may first have that project save the ones they want as
ordinary memories.

State the consumer, mode, and target host(s) back to the user, plus the reversibility note — no
dedicated undo, but running `"connect project"` again on the same path re-registers or host-merges
correctly (fresh `registered:`/`since:` date, re-clone if the local folder is also gone) — and get
explicit go-ahead before running.

## Removing this machine
**Trigger: "remove" / "uninstall"** — reciprocal with `setup_machine`. Reverses this machine's
setup entirely: disconnects every consumer connected here (this-only, so any other machine's own
connection to the same consumer is untouched), sends the hub's memory a last time and removes the
`~/.claude/rules/` file of "Always loaded" shared resources and the hook for it in the user-wide
`~/.claude/settings.json`, clears this machine's own gitignored state
(`config.local.json`, `.claude\settings.local.json`, `.claude\self_hooks_status.md`,
`.claude\automation_state.json`, `.claude\skills\`), and removes the `origin` remote from **both**
the outer hub repo and `toolkit\` — local-only and reversible (`git remote add origin <url>`
reattaches, but the URLs are not recorded anywhere, so a reinstall needs the user to supply both
remotes again), never touching GitHub or any other machine's own clone. Never touches
`.claude\hooks\` (tracked personal content, not this hub's to delete) or any tracked file content in
either repo, apart from removing this host from each disconnected consumer's registry file
(`consumers\<slug>.md`), which it commits and pushes.

This command works like "Safely Remove Hardware", not like a typical uninstaller: it makes the
hub's folders (the outer hub and `toolkit\`) safe to delete but never deletes them — physically
deleting stays a manual step the user does themselves. Connected consumer projects are separate
folders: they stay in place, with their own repos, merely disconnected. Nothing of the user's (project files, git history) is deleted; the only files removed are
this machine's own regenerable per-machine ones listed above. What changes is that this machine no
longer has a backup path: anything not committed and pushed exists only on this disk. The script
never checks for unsaved work and never stops partway, which is why the warning below comes first.
Deleting the actual GitHub repos, if ever wanted, is a separate decision outside this command's
scope entirely — running `"uninstall"` on every machine that has this hub is what "stopped using
Tower Crane everywhere" already means.

**Before running:** run `toolkit/scripts/sharing.py originals`, show its list so the user can copy
anything they want before deleting the folder (core entries stop loading in every project), then say
all of the following, and stop and wait for the user's reply.
1. Every consumer that will be disconnected here, by name (or that none are connected).
2. Both repos' `origin` will be removed (reversible).
3. Memory and shared resources: a last sync runs first. Claude's memory notes stay on this machine.
   Shared-resource copies leave the connected projects, and the "Always loaded" file and its
   user-wide hook are removed (the small script that hook called, in `~/.claude/tower_crane/`, stays
   for sessions still open); the originals stay in the hub. What was already pushed stays on GitHub, history included.
4. This warning, as a fixed message every time, whatever the repos' actual state: "**Uninstall
   doesn't delete your files.** It disconnects this machine from Tower Crane and from the remote, so
   you can safely delete the hub's folders yourself afterward, like 'Safely Remove Hardware' before
   you unplug a drive. Anything not committed and pushed will exist only on this disk, with no
   backup anywhere else. Reply `checkpoint` to save first, or `proceed`." (A `checkpoint` on
   already-clean repos just reports nothing to commit.)
5. The reversal path: `setup_machine.md` run again on this machine, where the user supplies both
   remote URLs again to re-attach `origin`, then reconnecting whichever consumers are wanted via
   `"connect project"` — a rebuild, not a restore.

Then act on the reply. `checkpoint` → run it, then ask again. A question such as "do I have
uncommitted changes?" → look (`git status` in both repos) and answer, then ask again. `proceed` →
run `toolkit/scripts/remove_hub.py` (no args — operates on this machine via its own
`config.local.json`).

## Migrating an already-connected host to reference-indirection
**Trigger: "migrate consumer to reference-indirection"** — a one-time, explicit action, distinct
from `"connect project"` on purpose: a command already run routinely on an already-connected
consumer shouldn't silently start rewriting shared, tracked content that affects every other
connected host too. Applies only to a consumer/host combination that's still on the old
direct-baked-path form — the original "new connections
only" scope left an already-connected host on that form indefinitely, which this closes.

**Before running: state exactly what will be rewritten and get explicit go-ahead** — CLAUDE.md's
`@import` lines collapse to the single pointer line, `.claude\settings.json`'s hook command(s)
switch to the dispatch-wrapper form, and every `.claude\skills\<name>\SKILL.md` stub regenerates to
pointer-indirection wording. All of that is shared, tracked content — every OTHER host still
connected to this consumer picks it up automatically on its own next `relocate.py`/`resume` pass,
no separate action needed there.

Then run `toolkit/scripts/migrate_consumer_indirection.py --slug <slug>`. No-ops
cleanly (prints a message, changes nothing) if this host is already on pointer form. Run
`toolkit/scripts/check_tower_crane.py` afterward to confirm the consumer still validates clean.
