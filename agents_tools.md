# Tool lifecycle procedures (AGENTS.md companion)

Full mechanics for the `"new tool"` / `"new private tool"` / `"self hooks"` / `"modify tool"`
triggers named in `AGENTS.md`'s Procedures section. Read this file when one of those triggers
fires — it is not preloaded.

## Adding a new tool
**Trigger: "new tool" — ask public or private first** (or jump straight in via `"new private
tool"`). Public reaches every consumer via the shared `toolkit\` repo; private reaches every
consumer the same automatic way but stays in this machine's own outer repo, never touching
`toolkit\`'s public GitHub origin.

**Language:** consumer-runtime scripts (hooks, subagents) are cross-platform Python by default;
this repo's maintainer scripts are Python throughout too.

**File comparisons:** compare file contents through `config_lib.py`'s `normalize_crlf` or
`newline_variant_hashes`, since a checkout may use different line endings from the file that was
written.

**Comments:** input/output logic only — no why-this-exists, no history, no worked examples, no
citation of the design doc or incident that motivated it. A script is only ever reached by way of a
prose procedure that already carries that context ("run `X.py`"); it never needs to re-justify
itself. Applies to every edit, not just new scripts — don't add narrative to a script you're
touching for an unrelated reason, and strip it opportunistically when you're already in the file
for something else.

**Skill triggers, if this tool is a Track-1 skill:** a short, closed-form command the user would
say verbatim ("checkpoint," "archive") gets an **exact-phrase** trigger — fuzzy matching on that
shape risks colliding with `capability_relationships`' own broad description-matching.
Open-ended/no-single-phrase asks (e.g. filing a bug report) can stay fuzzy. `capability_relationships`
itself is the catch-all for anything broader than one named command; don't add a second one.

**Public branch:**
1. Build and test it like normal project work.
2. Strip anything project-specific — no hardcoded paths, project names, or repo-structure
   assumptions. Must work unmodified for any future project.
2a. If wired as an automatic hook (`hooks\`, or a future `agents\` subagent): on failure, exit
   code **2**, write the report to **stderr** — never exit 1 (see README.md "Why hooks exit 2, not
   1"; `hooks\consistency_check.py` is the reference implementation). Doesn't apply to a
   manually-invoked script.
3. Place it in `hooks\`, `agents\`, or `scripts\`.
4. Add a row to `MENU.md` (name, file, what it does, trigger if a hook) and write the exact opt-in
   snippet a consuming project needs (literal absolute path, matching MENU.md's existing style).
5. Leave it uncommitted — building a tool is ordinary user-requested work, not correctness-critical
   state, so it waits for the user to say `"checkpoint"` like
   any other task. Do not call `checkpoint_git.py` or commit/push here.

**Private branch** (`toolkit_private\`, outer repo, sibling of `toolkit\`):
1. Build and test it the same way.
2. Skip the generalize/strip-project-specifics step — it never leaves this machine, so
   `check_file_surface.py`'s leak-scan doesn't apply. 2a's exit-2/stderr contract still applies.
3. Place it in `toolkit_private\hooks\` / `scripts\`, or `toolkit_private\templates\skills\<name>\
   SKILL.md` for a Track-1 skill.
4. Add a row to `toolkit_private\MENU.md` and an opt-in at
   `toolkit_private\templates\optins\<name>.json` (`{{PRIVATE_ROOT}}` in place of
   `{{SHARED_ROOT}}`). A consumer opts in via `update`/`update consumers`, never by hand-editing
   its own `.claude\settings.json`.
5. Leave it uncommitted, same as the public branch — waits for `"checkpoint"`. (When it does run,
   the ordinary outer-repo commit+push already covers this — no leak-scan gate.)

**Migrating private → public:** re-run the public branch with the content copied over (same
generalize pass any new public tool needs). Default: delete the `toolkit_private\` copy once the
public version works; "keep both" is a per-tool choice, not the default.

## Self-use (dogfooding)
**Trigger: "self hooks".**
This repo is not a registered consumer of itself. `scripts/self_hooks.py` turns a tool on for THIS
repo/machine only: `--list` (default), `--enable <tool>`, `--disable <tool>`. State lives in
gitignored `.claude\settings.local.json`; a mirror auto-regenerates at
`.claude\self_hooks_status.md` (open directly to check state). A `templates\optins\<tool>.json`
only makes a tool *available* for self-use; nothing turns it on except `--enable`. Exception — the
default self-use set (`self_hooks.py`'s `DEFAULT_SELF_USE`: `hub_commands`,
`capability_relationships`) should be on for every hub machine: `setup_machine.md`'s Step 7b turns
them on with `--enable-defaults`, and `resume` flags `[SELF-USE-OFF]` on any machine where one is
off. An opt-in snippet with an `audience` key (today: `blind_clone`, for people modifying Tower
Crane itself) shows that note in `--list` and the status mirror; it stays off until `--enable`.

## Changing or removing an existing tool
**Trigger: "modify tool".**
1. Check the consumer registry (`consumers\`, the source of truth) for who's opted in first.
2. If any project uses it, confirm with the user before editing — a consuming project can't see
   this repo's Work Log. Exception: a minor benevolent change (prose/workflow refinement or
   strictly-additive guardrail) propagates silently, logged in the Work Log only.
3. Update `MENU.md`. If the opt-in snippet itself changed, say so clearly in the Work Log entry
   so it's obvious which consuming projects need to update their own `.claude\settings.json`.
4. When the change deletes a tool's hook script, delete its `templates\optins\<tool>.json` in the
   same change, then run `"update consumers"` and apply the `Retired hooks to remove` items so no
   consumer keeps an entry for the deleted script. On this hub's own machine run
   `<python_launcher> toolkit/scripts/self_hooks.py --remove-stale`. A machine that is not connected here
   (another host) gets the same item the next time `update consumers` runs there, so name each
   such consumer in the Work Log entry. An entry left behind errors on every firing, and a
   `UserPromptSubmit` one blocks every prompt in that project.
