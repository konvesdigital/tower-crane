# Session continuity — rarer verbs (AGENTS.md companion)

Full mechanics for `"checkpoint"`, `"archive"`, `"update"`, `"propose upstream"`, `"curate shared
resources"`, and `"update consumers"`, named in `AGENTS.md`'s Procedures section. `"resume"` and
`"quick resume"` stay in `AGENTS.md` itself (they fire at session start, so deferring them here
would pay the lookup cost with no benefit) — read this file only when one of the verbs above is
actually invoked.

**"checkpoint"**
1. Update `project_progress.md`:
   - **`## Current Status` and `## Next Up` are two distinct headings, not one blended section.**
     Current Status is a dashboard: recent state deltas (not true at the start of last session),
     work genuinely in progress (designed-not-built, built-not-tested, tested-and-found-buggy), and
     known standing defects a session needs to not trip over — even ones with no plan yet. Next Up
     is a queue: work identified but not yet started, deferred until its time comes. An item
     graduates Next Up → Current Status the session someone actually starts it, and out of Current
     Status → Work Log the session it's done — never sideways.
   - **A finished item is deleted, never relabeled.** When this session completes an item in
     Current Status or Next Up, remove it from the list entirely (the Work Log entry carries the
     "done" fact); never leave it in place marked `DONE`/`REMOVED`/`BUILT`/`DROPPED`. A partly
     finished item is rewritten to describe only what remains.
   - **Fold in what changed this session** — edit the existing text in place to match what's true
     right now, or add a line only for something this session discovered that doesn't already fit
     an existing one. When you add a Next Up item, put it where its priority puts it: under the
     matching `###` heading if Next Up has them, or above the first heading if it's a do-first
     item. Never append a bullet narrating what this session did (that's the Work Log
     entry's job). A session with no present-tense change needs no edit here at all (Work Log entry
     still always gets added). Do not re-scan the whole section for calcified or misplaced content
     here — that full audit (the Inclusion Test) is `"archive"`'s job below, not paid at every
     checkpoint.
   - Move resolved Decisions rows from Open → Locked.
   - **A new or edited Decisions row's Notes column is a pointer.** If the decision is operative
     (should govern a future action), write the actual rule in whichever procedure/companion file
     enforces that action and point there; historical rationale with no other home goes in
     `decisions_detail.md` (created on first use), one short section per row, pointed to from
     here. The Item + Status
     columns stay resident and readable at a glance; full detail is always one click away, never
     inline — same shape as a skill stub vs. its template.
   - Prepend **one** dated Work Log entry, newest on top, in this fixed shape: a header line
      `**YYYY-MM-DD — <host_id> / <repo> session (<topic>):**` (`<host_id> / <repo>` is the value of
      the `Cell:` line `resume` printed this session) followed on the same line by the first
      sentence, then the rest in this order — what changed (name files/scripts, not process), what
      was NOT run or verified (omit if everything was), and a final `Next:` sentence. Total cap:
      10 lines including the header, wrapped at 100 columns. Then run
      `<python_launcher> toolkit/scripts/work_log_entry_check.py --project-root "<this hub's absolute root>"`; on `[OVER-CAP]`/`[BAD-HEADER]`,
      shorten or fix the entry and re-run until it prints `[OK]`; on `[STALE-MARKER]`, delete or
      rewrite the named item per the rule above and re-run.
   - Do NOT prune or move older entries automatically — only "archive" does that.
2. Git mechanics for both repos — mechanized (mechanical
   steps live in the script, same split as `update_toolkit.py` keeps below):
   `<python_launcher> toolkit/scripts/checkpoint_git.py --message "<summary>"` (`<summary>` = the title of the Work
   Log entry step 1 just prepended, copied verbatim). Handles, for
   both the outer project repo and the inner `toolkit\` repo in one call: staging, the
   leak-scan-first gate, the Standing Constraints disclosure guardrail, commit, push, and (after a
   successful `toolkit\` push) the `last_reviewed_sha` self-heal.
   - **Untracked-file safety**: never a blind `git add -A`. Tracked-file modifications are staged
     automatically (`git add -u`, always safe). A genuinely untracked file in either repo — a real
     new design doc/script this session wrote, or a stray temp/report file dropped in a repo root —
     looks identical to git either way, so nothing here guesses: an `[UNTRACKED]` report blocks
     (exit 2, nothing touched) until each one is resolved. Per file: if this session created or
     edited it, include it; if this session did not touch it, ask the user before including it.
     Then re-run with `--include <path...>` (stage
     specific ones, exactly as printed in the report), `--include-all` (stage everything listed),
     and/or `--skip-untracked` (leave everything else alone this round).
   - **Leak-scan FAIL** (check_file_surface.py, hard checks only): exit 1, `toolkit\` left
     unstaged/uncommitted — the outer repo is unaffected and still commits/pushes normally. Fix the
     flagged content (likely belongs in `shared_resources\` instead), re-run.
   - **Standing Constraints `[CHANGED]`** with no note given: exit 1, `toolkit\` left
     unstaged/uncommitted. Surface the printed before/after text to the user as an explicit notice
     — never skip silently — then re-run with `--standing-constraints-note "<one-line reason>"`
     (lands as a `Standing-Constraints-changed:` commit trailer).
   - **A push failure** (either repo): the script prints `[BLOCKED] ... not pushed (<kind>)` with the
     cause — `no-write-access` (use `propose upstream`), `credentials`/`sign-in` (sign in to git),
     `rejected`, `server`, or `network` (possibly transient) — and keeps the commit local. A later
     `checkpoint` retries that push even when it has nothing new to stage. A `diverged` result means
     the remote has commits this clone lacks: run `update` (toolkit\) or `git pull` (outer), then
     re-run. On a `toolkit\` push failure specifically: correct step 1's
     already-written `project_progress.md` text to say "committed locally only, blocked on:
     `<reason>`" (with the SHA), never leave a stray "built"/"pushed" claim standing — amend with a
     second small outer-repo commit once fixed.
   - Exit 0 = both repos committed/pushed cleanly (or nothing to do). Re-running is always safe
     (idempotent) if a further edit lands dirty afterward — e.g. correcting this same Work Log
     entry once more — no separate verify-clean loop to operationalize by hand; just run it again.
   - **Success also closes the loop, symmetrically with the failure branch above**: if step 1's
     Work Log entry or Current Status text carries any git-commit-state language describing *this*
     checkpoint's own work ("not yet committed," "pending `checkpoint`," "committed locally only,
     blocked on...," etc. — written truthfully while a prior blocked/partial run left it that way),
     and this run's git mechanics now succeed, that language is stale the instant it lands — commit
     status is exactly the kind of fact step 1's own Inclusion test already excludes (re-derivable
     via `git status` in seconds). Strike it, or fold in the commit SHA in its place, as part of
     this same checkpoint — never leave a "pending checkpoint" claim standing inside a commit that
     the checkpoint which just ran already made. Do not write this kind of language pre-emptively
     in the first place (step 2 is about to resolve it in the same invocation, or fails and the
     branch above documents the correction); it belongs only for a state that's actually still
     open when the entry is written, e.g. a run genuinely blocked on untracked files/leak-scan/
     standing constraints and left to resume later. The same closing applies to a `change_requests\`
     ticket's own `## Round-trip log` line left reading `commit: pending checkpoint` by "Applying a
     fix"/"Registration tickets" (`agents_change_requests.md`) earlier this session — fold in the
     real commit SHA there too, same as any other pending-checkpoint text this step closes.
3. Confirm to the user in one line: `Checkpoint: outer <short sha> pushed | toolkit <short sha> pushed
   / skipped clean / failed: <reason> | both working trees clean`.
4. **Suggest archiving** (one extra line, a prompt only, never automatic) if `project_progress.md`
   is past **400 lines** or its Work Log holds more than **10** entries.

**"archive"** (user-initiated only — never automatic, never during "checkpoint")

Two legs, run together every time: Work Log relocation (1-5) and Current Status/Next Up triage
(6-10) — the latter is where the Inclusion Test actually gets enforced now that `"checkpoint"`
only does a light fold-in. Only Work Log, Current Status, and Next Up are ever touched — the
Decisions table stays live state in `project_progress.md` always.

Run `<python_launcher> toolkit/scripts/archive_candidates.py --project-root "<absolute project root>"` as one
bare command first; its output drives both legs.

Work Log leg:
1-3. Read the script's `=== WORK LOG ===` list (one verdict per entry, newest first). `[ARCHIVE]` =
   complete and nothing depends on it; `[KEEP]` = the newest entry, one cited by title in Current
   Status/Next Up/Decisions, or one naming a non-DONE ticket; `[ASK]` = holds an open-work phrase or
   sits beside a Work Log pointer. Archive every `[ARCHIVE]` entry without waiting, never moving a
   `[KEEP]` one. For each `[ASK]` entry, read its text and ask the user about that entry by name
   (never "where's the cutoff"); archive it only on a yes.
4. Move every entry being archived into `project_progress_archive.md`, appended in chronological order
   (oldest first) regardless of which entries were skipped in between. Create the file if it
   doesn't exist yet.
5. Remove those entries from `project_progress.md`.

Current Status / Next Up triage leg:
6. **Inclusion test**, applied to every remaining line in both headings: would a session miss this
   fact by re-deriving it itself (reading the code, running the action, reading a design doc), and
   would missing it degrade this session's decisions? If Claude would learn it anyway by doing the
   thing the fact describes, or it's inspectable in seconds (e.g. who's registered — read
   `consumers\`, don't restate the roster), it doesn't belong here. Neither heading is a capability
   inventory — a fully-built feature with no open caveat belongs in `README.md`; a settled call
   belongs in the Decisions table.
7. Classify every item with the script's `=== CURRENT STATUS / NEXT UP ===` table (it applies the
   rules below in this order, first match wins), trimming a mixed item to its residue first, since a
   real open fact is often wrapped inside otherwise-historical narration:
   | Bucket | The item holds | Fixed word lists |
   |---|---|---|
   | **In-progress** | an open-caveat word, or no completion verb/acceptance phrase/date to place it elsewhere | not yet, still, unconfirmed, unproven, not started, unexercised, hasn't, has not, no design, not decided, not scoped, pending, todo, open, unfixed, no plan, unknown |
   | **Standing fact** (non-re-derivable, settled or accepted, nobody pursuing it) | an acceptance phrase | deliberately, not a bug, accepted, either way, by design, intentionally, left as is |
   | **Calcified** | a completion verb AND a `YYYY-MM-DD` date, with no open-caveat word | built, fixed, verified, confirmed, found, resolved, done, live-tested, audited |
   An item that matches the Decisions table's `Locked`/`Locked and BUILT` row for the same fact and
   date is Calcified too (a redundant restatement) — the script cannot see that; check it by eye.
8. Present the classification to the user as a table before moving anything — this is judgment,
   not a mechanical diff, and a standing fact's destination (step 9) needs a human call.
9. Act per bucket:
   - **Calcified** → delete from Current Status/Next Up, append to `project_progress_archive.md`
     (same append-only, chronological pattern as the Work Log leg).
   - **Standing fact** → ask the user where it belongs: `project_progress_archive.md` by default,
     `decisions_detail.md` when it's operative rationale with no other home, or another
     project-specific log this project already maintains when one fits better. Don't default
     silently.
   - **In-progress** → stays in Current Status/Next Up, trimmed to its present-tense residue only.
10. Confirm with exactly this line (counts only): `Archived: <n> Work Log entr(y/ies) | Calcified: <n>
    archived | Standing: <n> relocated | In-progress: <n> kept`.

**"update"** — pulls `toolkit\`'s `origin` remote under a diff-review trust gate. User-initiated
only; mechanical steps live in `scripts\update_toolkit.py`, diff review/assessment below is manual
judgment.
1. Run `<python_launcher> toolkit/scripts/update_toolkit.py --check`.
2. "Already up to date": nothing else to do.
3. `[ABORT]` (remote-identity mismatch — `origin`'s URL no longer matches upstream): stop, report
   verbatim, get explicit confirmation before anything else. Never assume it's benign.
4. `[BLOCKED]` (a mechanical gate failed — golden suite, `consistency_check.py`, or
   `check_file_surface.py`): stop, report the failure verbatim. Hard block, no override. Offer to
   help investigate or file a fork+PR fix upstream; do not attempt `--approve`.
5. `=== PENDING COMMITS ===` / `=== BEGIN DIFF ===`…`=== END DIFF ===` (gates passed, review
   pending): present the pending-commit list first. Ask how many leading items the user wants to
   decide now; for those, read the diff and write your own plain-language assessment — benign, or
   destructive/obfuscated/exfiltration-shaped/inconsistent with the file's stated purpose? **Show
   both the literal diff and your assessment together, always** (`trust_and_values_draft.md` Part 1
   §4) — quoted verbatim in your own chat-visible response (a fenced code block for anything non-trivial), never tool output alone.
6. Ask whether to approve. Everything shown: `<python_launcher> toolkit/scripts/update_toolkit.py --approve` (also
   runs a post-merge `check_tower_crane.py`, auto-rolling back on failure before
   `last_reviewed_sha` advances). Only the leading items: `--approve --through <n>` (`<n>` = last
   approved item's 1-based index) — the rest stay queued. On no: `--reject` — a fully supported,
   indefinite steady state ("tools go stale but stay safe"), not a holdout to re-nag about:
   it records the `origin/main` it declined, and `resume`'s `--notify` stays silent about exactly
   that state, speaking again only once `origin/main` moves past it. Run `update` any time to
   review it after all.
7. Close with exactly this line: `Update: <approved all | approved through <n> | rejected |
   already up to date | blocked> | commits: <n applied> of <n pending> | last_reviewed_sha: <7-char sha>`.

**"propose upstream"** — sends a hand-built local fix in `toolkit\` back to the public repo
(`konvesdigital/tower-crane`) as a fork + PR. **For a clone
without direct write access to `origin`** (an external contributor's fork, or any downloaded copy
of the public repo) — the operator's own hub clone has real write access (branch-protection admin
bypass) and lands `AGENTS.md`/companion-file edits through the ordinary `"checkpoint"` procedure's
guardrail-gated push instead, never needing this flow. User-initiated only, run from inside
`toolkit\` — ordinary `git`/`gh` steps. **If the change touches `AGENTS.md`**, step 2a adds an
authoring-assistant behavior described below.
1. Check for a `fork` remote: `git remote get-url fork`. If it errors, this clone isn't pointed at
   one yet (don't assume no GitHub fork exists):
   a. `gh repo fork konvesdigital/tower-crane --remote=false` (idempotent; `--remote=false` keeps
      this clone's `origin` untouched).
   b. `gh api user -q .login` for the username, then
      `git remote add fork https://github.com/<username>/tower-crane.git`.
2. Pick a descriptive branch name (step 3's script creates the branch). Work from a `toolkit\` clone
   that is on `main` with the fix as its only uncommitted change.
2a. **If this change touches `AGENTS.md`** — run before committing (skipping risks rework at
   Checkpoint 2, `scripts/check_agents_pr_gate.py`):
   a. **Silently auto-fix the frontmatter** (`scope`/`capabilities`/`human_review_required`) to
      match the new content. Never touch Standing Constraints wording here — governed by (b).
   b. Run `<python_launcher> toolkit/scripts/check_standing_constraints.py` (verbatim compare against `main`).
      `[UNCHANGED]`: continue silently. `[CHANGED]`: a standing-constraint edit — surface the
      before/after text as a warning and get explicit confirmation this is deliberate.
      **Overridable warning, not a hard block.**
   c. Ask the contributor "what changed?" and "why?", and separately write your own independent
      read of the diff. Render both into the PR body under `### Contributor statement` and
      `### Independent read` (never blended) — Phase 3's mechanical gate greps for these two exact
      headings on any PR touching `AGENTS.md`.
3. Commit and push to the fork in one call:
   `<python_launcher> toolkit/scripts/git_publish.py --repo . --remote fork --new-branch <branch-name> --tracked [--path <new file> ...] --message "<plain-language message: what changed and why>"`.
   The script creates the branch, stages the tracked changes (plus any `--path` new files), commits,
   and pushes to `fork`. `[COMMITTED-PUSHED]` means it landed. `[UNPUSHED]` keeps the commit local:
   report the printed reason, and re-running the same command (without `--new-branch`) retries it.
4. Confirm the branch is on the fork (the `[COMMITTED-PUSHED]` line is that confirmation).
5. Draft a PR title/body in the user's own words — or, when 2a applied, the Contributor
   statement/Independent read structure (both shown, neither alone). Get explicit approval before
   opening anything.
6. On approval: `gh pr create --repo konvesdigital/tower-crane --head <username>:<branch-name>
   --title "<title>" --body "<body>"`.
7. Nothing further here — the PR runs the "AGENTS.md Fix 3 gate" GitHub Actions check
   (`scripts/check_agents_pr_gate.py`, via `.github\CODEOWNERS`). Ordinary GitHub PR review, not
   the `change_requests\` ticket system — don't file a ticket.

**"curate shared resources"** — occasional bulk distribution of `shared_resources\` entries to
every (or one) registered consumer, via `scripts/broadcast_guidance.py --broadcast`. Lands one
pointer-only notice in a consumer's `COMPLIANCE_GUIDANCE.md` `## Broadcast` section — never the
full entry content. User-initiated only, never triggered by `checkpoint`.
1. **Curate** — list `shared_resources\CATALOG.md` (skip anything `Archived`). Ask the user which
   entries are worth pushing right now.
2. **Author a pointer-only file** — one line per selected entry (e.g. `<Name> — <one-line hook>,
   say "shared resources" to review`). Never the full entry content.
3. **Push**: `<python_launcher> toolkit/scripts/broadcast_guidance.py --broadcast <file.md>` (all consumers, or
   `--consumer <slug>` for one). Confirm the drafted file with the user first.
4. **Land** — nothing further here; the resume-time compliance check surfaces it on its own.

**"register host"** — bulk-registers THIS machine into every `shared_resources\` entry it's missing
from, instead of waiting for `check_shared_resource_refs.py`'s per-adoption `[HOST-GAP]` check to
catch each one separately, one already-adopting consumer project at a time. User-initiated, any
time — also run automatically as `setup_machine.md` Step 8a on a newly connected machine.
1. Run `<python_launcher> toolkit/scripts/check_shared_resource_hosts.py` — notify-only,
   catalog-wide, exit 0 always. Buckets every non-`Archived`, non-`insight` catalog row as `[OK]`
   (already registered here — skip silently), `[UNREGISTERED]` (has a `Hosts:` block, this host
   isn't in it), `[ANY]` (carries `**Hosts:** any` — skip silently), `[BAD-ANY]` (a `tool` with the
   `any` marker — fix it to a real `Hosts:` block), or `[NO-HOSTS-BLOCK]` (neither form — ambiguous).
2. For every `[NO-HOSTS-BLOCK]` hit: ask the user to resolve the ambiguity. Genuinely self-contained
   (nothing to ever register) → write `**Hosts:** any` under its `Kind` line. An unmigrated pointer entry → migrate it to `Hosts:` block form first
   (same shape as `seo_resources.md`'s 2026-08-20 fix — including a quick existence check on any
   pre-existing flat path before trusting it, since that's exactly what caught that entry's own
   drift), then treat it as `[UNREGISTERED]` below.
3. For every `[UNREGISTERED]` hit (including one just migrated): ask whether this host wants/has
   this entry. **Yes** — ask for the real path on **this** machine specifically (never assume it
   matches another host's path), confirm it exists on disk, then write a new `hosts.<this host>`
   entry into that entry's own `Hosts:` block, and update the host tag at the start of its
   `CATALOG.md` row's `Description` to match (`templates\shared_resources.md`, "Host tag in the
   catalog row"). **No** — leave it unregistered; this pass re-asks
   next time it's run (no suppression marker — on-demand, not run automatically every session).
4. One combined propagation commit+push against the hub's own outer repo, scoped to
   `shared_resources\` (`templates\shared_resources.md`'s "Every write here ends with the same
   propagation step") — not one commit per entry.
5. Close with exactly this line: `Register host: <n> registered | <n> declined | <n> self-contained`.

**"update consumers"** — push-side of `update`: same scope as a consumer's own pull-side `update`
skill (hooks, Track-1 skills, mandatory pieces; never `shared_resources`). User-initiated only. It also
offers the reverse of adding a hook: a `Retired hooks to remove` item for every consumer hook entry
whose tool script no longer exists in `toolkit\hooks\`; applying it deletes the entry and the
registry's `opted_in:` row. It also lists every deviation in each consumer's `CLAUDE.md`
`## Tower Crane In Use` / `## Shared Workflow Protocol` block from what the current template would produce
(`CLAUDE.md block deviations`), each with the exact text that patching removes and what goes in; the
consumer's own `update` lists the same items (same code, `scan_consumer_update.py`).
1. `<python_launcher> toolkit/scripts/update_consumers.py` (optionally `--consumer <slug>`) — indexed list across
   every locally-reachable consumer (Federate: other hosts skip silently); show it with its
   REMOVE / REPLACE / ADD / FIX BY HAND headings intact, ask what to apply. Private tools a consumer
   never opted into are not numbered (one "Optional, not listed" line per consumer, relayed as
   information only; `--include-optional`, on the `--apply` call too, lists them).
   For block deviations say plainly that patching removes the custom text shown (custom text can break
   Tower Crane) and that `all` is the recommended answer.
2. `<python_launcher> toolkit/scripts/update_consumers.py --apply <numbers-or-'all'>` — writes each touched project
   plus its `consumers\<slug>.md` registry entry directly (no filing ticket needed), commits and pushes
   in the consumer's own repo, then run `toolkit/scripts/check_tower_crane.py` to confirm it validates
   clean.
   - To keep a block deviation instead: `--apply all --keep <n>` (or `--keep <n>` alone). It records the
     text in that project's `.claude\tower_crane_exceptions.json`, prints a warning that Tower Crane may
     not behave 100% as expected, and never offers it again.
   - "reset exceptions" (all consumers in the run) / "reset exceptions for <slug>": `--reset-exceptions`
     (with `--consumer <slug>`) clears the record and commits it, then the listing shows the former
     exceptions as ordinary deviations; ask, then `--apply` as above.
3. Close with exactly this line: `Update consumers: <n> applied | <n> skipped | check_tower_crane: <pass|fail>`.
   While any consumer has recorded exceptions the scripts end with one reminder line per consumer; relay
   it after the close line. It is never a question and needs no answer.
