## Sharing memory and shared resources

Run these for the user when they ask in their own words. The script is
`toolkit/scripts/sharing.py` in the hub; `--project` takes a connected project's slug, or `_hub`.
Run it with `--help` for the exact arguments.

### Share it
Saving a memory shows the user: `Memory saved: <name> (say "share it" if other projects should
have it too)`. This is the usual way a shared resource is made.

1. `targets --project <slug>`, then ask which: every project (`always`), a category, or a new one.
   Skip the question when the user already named the audience, and confirm it instead.
2. A shared resource is true in every project that receives it. Reword anything true of this
   project alone: state the principle, then how it applies, with its limits. Keep the user's words
   quoted and show the change before sharing.
3. For a new category, ask: "Should resources in <category> be able to define what a project is
   about, or is it a utility or occasional category?" Pass the answer as `--defines yes` or `no`.
4. For a category other than "Always loaded", ask: "Essential, loaded in full where <category> is the
   project's subject, or opened when needed?" Pass `--essential yes` or `no`.
5. `share --project <slug> --note <name> --to <target>`. The note moves into the shared resource, so
   it is stored once; the project follows that category and gets it back as a copy.

**A note saying where a tool or folder is:** ask "Share this as a tool on this machine?" Run `share`
with `--tool-path <folder> --dry-run` (`--kind reference` for a folder of documents), show the entry
it prints, then run it without `--dry-run`. The path goes under `Hosts:` for this machine, and files
inside the folder are named from it. One entry holds one folder. Any other machine path is refused:
reword it. For a workflow habit saved without a memory note, use `shared_resources.md`'s "Saving".

**Not set up on this machine:** offer to connect it (`host <file> --path <path>`, after the user gives
the path here), ignore it in this project (`ignore <file> --project <slug>`), or decide later.

### Project-defining categories
On a `[CAN-DEFINE]` line, or when connecting a project to such a category, show this and ask the
user to confirm it, with their category's name:

> **This project's subject: <category>.** Unless a question is plainly about something else, it is a
> <category> question. Before gathering other information or answering, open the <category> shared
> resources that fit it, using your memory index to find them (the `tc_shared_` files). Make this
> your default action: don't first judge whether the question is relevant enough to check. The only
> choice is which files to open, and when unsure, open it. When a decision rests on a point none of
> them covers, say so.

Yes: `subject --project <slug> --category <category> --state on`. No: leave it; do nothing more.

### What a project receives
| The user wants | Command |
|---|---|
| to see what is in effect | `show`, or `show --project <slug>` for names |
| a category added or dropped here | `follow` / `unfollow --project <slug> --category <name>` |
| Claude to treat the project as being about a category it follows (or stop) | `subject --project <slug> --category <name> --state on` (`off`) |
| to add this machine's path to a tool or folder entry | `host <file> --path <path>` |
| sync off (or on) for one project | `sync --project <slug> --state off` |
| sync off (or on) for this machine | `toolkit/scripts/memory_sync.py --off` / `--on` |
| an entry loaded in full where its category is the subject | `core add <file> --project <slug>` to preview, then `--yes` (`core remove <file>` undoes it) |
| a file outside the hub loaded with an essential entry | a `**Loads with it:** <file>, ...` line in the entry; names are relative to its `Hosts:` path |
| something to always apply in one project only | a sentence in that note's `MEMORY.md` line; longer, a file in the project's `.claude/rules/` |
| entries of a category checked against online sources when used | `online-check --category <name> --state on` |
| to review memories worth sharing, including repeats | `memories` |

Off puts things back: copies, the header lines added to notes and the generated files are removed.
Memory notes stay, and so does whatever was already pushed to GitHub, history included. Say that
before turning sync on for something.

On an `[OFFER-FOLLOW]`, `[OFFER-SUBJECT]` or `[NOT-LOADED]` line, from `core add` or `share`, make
that offer to the user. Yes: `follow`, then `subject --state on`.

**Core** (essential) means needed on almost every task in a project about that category, not merely
always true. The catalog's `Primary` entries are core already. Suggest it, show
the preview's size, and let the user decide. When a resource failed to surface, improve its
description first and offer core only after that.

**Online checking** is off unless the user turns it on or asks for a one-time check. Nothing online
changes an entry without approval.

**Reviewing memories:** from `memories`, read the notes it marks `[SIMILAR]` and any others that
look useful beyond their project, propose each with a target, and share only those approved.

### Cloud memory
If your memory is kept in the user's Claude account (memory tools instead of files, or a notice
about cloud memory), tell the user, run `cloud --project <slug>`, and show them the table below.

| | Memory in files on this computer | Memory in the Claude account |
|---|---|---|
| Project memory on your other machines | Tower Crane syncs it | Claude's account does it |
| Your own copy and history in git | Yes | No |
| Shared resources copied into project memory | Yes | Not reliable |
| "Share it" at each save | Yes | Not offered; ask for it |
| Use in browser Claude Code sessions | No | Yes |
| View and edit notes on claude.ai | No | Yes |

Turning cloud memory off is the user's choice, made in Claude Code's `/memory`. Vanished memory
files are not treated as deletions while it looks to be on.
