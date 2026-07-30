# claude-memory-kb

A maintenance engine that treats a Claude Code memory directory as a real knowledge base
instead of a pile of notes: one fact per markdown file, YAML frontmatter, `[[slug]]`
wikilinks forming a concept graph, a generated index, and an append-only history.

Seven subcommands - `lint`, `migrate`, `index`, `query`, `stats`, `log`, `heal` - plus a
health gate (`audit.py`) you can run from cron or a slash command. Pure Python 3 standard
library, no dependencies, every write atomic.

```
python3 kb.py lint      # what has rotted?
python3 kb.py heal      # fix everything that can be fixed mechanically
```

---

## The problem

Agent memory rots in specific, boring ways. If you have used Claude Code's memory for more
than a few weeks you have seen all of these:

- **Duplicates.** The same fact gets written three times under three names, because nothing
  checked before appending. Now the agent has three slightly different versions of the truth
  and no way to tell which is current.
- **Dialect drift.** The harness writes new memories with the frontmatter nested under a
  `metadata:` block and an extra `node_type:`/`modified:` stamp. Files you wrote by hand are
  flat. Two dialects, one directory, and any tool that reads the frontmatter has to guess.
- **Dangling references.** You rename or merge a fact; every `[[old_slug]]` pointing at it
  silently becomes a lie. Nothing errors. The agent just follows a link into nothing.
- **Index skew.** `MEMORY.md` is what actually gets loaded into the session. Facts written
  after it was last generated are invisible - present on disk, absent from the context. The
  reverse also happens: the index lists facts that were deleted months ago.
- **Silent staleness.** A fact's body gets extended in March; its `updated:` still says
  January. It reads fresher than it is.
- **Context budget.** `MEMORY.md` is dumped verbatim into every session. Past a certain size
  the loader truncates it - from the tail, so the last N facts disappear without a warning.

None of this needs an LLM to fix. It needs a linter and a normaliser. That is what this is.

## The model: one fact per file

The memory directory is treated as an Open Knowledge Format (OKF v0.1) bundle. In practice
that means five rules:

1. **One fact per markdown file.** If a file needs the word "also", it is two facts. The
   filename is the slug and the primary key.
2. **YAML frontmatter** on every file. `type` is required and is one of `user`, `feedback`,
   `project`, `reference`. `name`, `title`, `description`, `tags`, `updated` are optional but
   the engine fills them in.
3. **`[[slug]]` wikilinks** form the concept graph. Links inside code fences and inline code
   spans are never touched - your shell examples are safe.
4. **`index.md`** is the canonical index, generated from the files. **`MEMORY.md`** is a
   length-capped mirror of it for the Claude Code session loader.
5. **`log.md`** is the history: ISO date headings, newest first, one line per event.

A fact file after normalisation:

```markdown
---
name: feedback_name_every_magic_number
title: Name every magic number
description: Bare numeric literals in code get a named constant. **Why:** the next reader cannot tell 1048576 from a typo....
type: feedback
updated: 2026-07-30
originSessionId: 9f2c
---

# Name every magic number

Bare numeric literals in code get a named constant.

**Why:** the next reader cannot tell 1048576 from a typo.
**How to apply:** `kib_per_gib = 1048576`, then use the name.

Related: [[reference_atomic_writes_on_posix]]
```

The four types earn their own index sections, and they behave differently in the graph:
`reference` facts are the ones that accumulate inbound links (they are what other facts cite),
while `user`/`feedback`/`project` facts are leaves by design. The linter knows this and only
reports isolated `reference` pages.

Files whose names start with `_` (for example `_SCHEMA.md`, a KB's own house rules) are
**sidecars**: documentation that lives in the bundle but is not a concept. They stay out of
the index and the link graph, but still have to carry valid top-level frontmatter.

## Install

No packaging, no dependencies. Copy three files (plus two optional slash commands):

```bash
mkdir -p ~/.claude/kb
cp kb.py audit.py test_kb.py ~/.claude/kb/
cp commands/memory.md commands/kb-audit.md ~/.claude/commands/    # optional slash commands
python3 ~/.claude/kb/test_kb.py | tail -1                          # sanity check
```

Requires Python 3 and nothing else. PyYAML is optional: `audit.py` uses it to verify that
every frontmatter block parses as real YAML, and a handful of tests use it for the same
check. Both degrade gracefully when it is absent - the tests report those checks as skipped.

### Which directory does it operate on?

In this order:

1. `--dir <path>` - explicit, always wins.
2. `$KB_DIR` - useful for a KB that lives outside the Claude Code tree.
3. The current project's memory dir, derived the way the harness derives it: the working
   directory (or `$CLAUDE_PROJECT_DIR`) with every non-alphanumeric character replaced by
   `-`, looked up under `~/.claude/projects/<key>/memory`.

Every subcommand except `heal` exits 2 with a clear message when the resolved directory does
not exist. `heal` prints a one-line no-op instead, because it runs unattended from a hook:

```console
$ python3 kb.py --dir /nope/nothing/here lint
kb.py: no memory dir at /nope/nothing/here
       pass --dir <memory-dir> or set KB_DIR=<memory-dir>

$ echo $?
2
```

`heal` never falls back to a different KB. Healing one project's memory from inside another
project is worse than doing nothing.

---

## Usage

All output below is real, captured from a four-fact demo KB.

### `lint` - what has rotted?

Read-only. Exits 1 if there is anything to fix, so it works as a gate in a script.

```console
$ python3 kb.py lint
KB: /path/to/memory
files=4  frontmatter-dialect: nested=1 needs-normalise
missing type=0  missing updated=2  missing description=2  no-frontmatter=1
links: empty=0  dangling(manual)=1  auto-fixable=1  dangling-mdlink=0
index MEMORY.md: orphans(file not indexed)=4  ghosts(indexed,no file)=0
okf: index.md-bad=1  legacy-log=0  sidecar-frontmatter=0
  orphans: feedback_name_every_magic_number, project_kb_engine, reference_atomic_writes_on_posix, user_prefers_small_diffs

action items:
  [missing-updated] feedback_name_every_magic_number
  [no-description] feedback_name_every_magic_number
  [no-frontmatter] reference_atomic_writes_on_posix
  [missing-updated] user_prefers_small_diffs
  [no-description] user_prefers_small_diffs
  [dangling-link] project_kb_engine [[does_not_exist_yet]]
  [okf-index] index.md missing or lacks okf_version frontmatter -> kb.py index --apply

9 issues -> run: kb.py migrate --apply && kb.py index --apply
```

Reading that report:

| Signal | Meaning |
| --- | --- |
| `nested=N` | files still in the harness `metadata:` dialect; `migrate` flattens them |
| `auto-fixable` | a `[[link]]` that resolves to a real fact under a near-miss spelling; `migrate` rewrites it |
| `dangling(manual)` | a link to nothing. Needs judgment - pick the right target or write the fact |
| `orphans` / `ghosts` | file exists but is not indexed / indexed but the file is gone |
| `okf: index.md-bad` | `index.md` is missing, lacks its `okf_version` frontmatter, or has drifted from the concept set |
| `body-newer-than-updated` | a past date in the body is newer than `updated:`. Informational - the date may be a citation |
| `graph: isolated` | `reference` facts nothing links to. Informational graph hygiene |

Two deliberate design choices in that list. `no-description` and `missing-updated` are
**listed but not gated**: OKF keeps both optional and `migrate` seeds them, so a survivor
means `migrate` skipped the file - worth a human's eyes, not a hard failure. Undecodable
UTF-8, on the other hand, **is** gated, because no writer will touch such a file until a
human re-encodes it (see Design notes).

### `migrate` - normalise frontmatter and links

Dry run by default. Nothing is written without `--apply`.

```console
$ python3 kb.py migrate
  would rewrite feedback_name_every_magic_number
  would rewrite project_kb_engine
  would rewrite reference_atomic_writes_on_posix
  would rewrite user_prefers_small_diffs
would rewrite 4/4 files
dry-run. add --apply to write.

$ python3 kb.py migrate --apply
rewrote 4/4 files
```

What it does per file: flattens a nested `metadata:` block to top level, drops harness
artifacts (`node_type`, `modified`), sets `name` to the filename slug, derives `title` and
`description` when absent, seeds `updated` from the file's mtime, emits keys in a canonical
order, preserves any custom key you added by hand, and rewrites near-miss wikilinks to the
canonical slug. `dry-run count == 0` is also the KB's idempotency check - that is exactly
what `audit.py` asserts.

### `index` - regenerate the index

```console
$ python3 kb.py index --apply
wrote /path/to/memory/MEMORY.md + index.md (4 entries, mirror flat 15 lines)
```

Writes two files. `index.md` is canonical: full descriptions, no size limit, and the
`okf_version` declaration in its frontmatter. `MEMORY.md` is the mirror that Claude Code
actually loads, and it is fitted to a budget (below).

```markdown
# demo-kb memory KB

> Index of this memory KB (OKF v0.1 bundle). Auto-generated by `kb.py index` (edit facts in the files, not here). ...

## User
- [prefers small diffs](user_prefers_small_diffs.md) - Prefers small, reviewable diffs over large refactors in one commit.

## Feedback
- [Name every magic number](feedback_name_every_magic_number.md) - Bare numeric literals in code get a named constant. ...

## Projects
- [Memory-KB engine](project_kb_engine.md) - The OKF maintenance engine backing this memory dir.

## Reference
- [Atomic writes on POSIX](reference_atomic_writes_on_posix.md) - Write to a temp file in the *same* directory, then `os.replace()`. ...
```

Hand-curated titles in `MEMORY.md` survive regeneration: a title you edited in the index is
read back and kept, unless the fact file itself declares a `title:`, which always wins.

### `query` - find the fact before you write a duplicate

```console
$ python3 kb.py query atomic write
  34  reference_atomic_writes_on_posix.md  (reference)  Atomic writes on POSIX
   1  feedback_name_every_magic_number.md  (feedback)  Name every magic number
   1  project_kb_engine.md  (project)  Memory-KB engine
```

Scoring is deliberately crude and deliberately asymmetric: a hit in the curated fields
(slug, title, description) is worth 5 and matches as a substring, so a prefix like `post`
still finds `postgres`. A hit in the body is worth 1 and is **word-bounded**, so a short
term like `red` does not score on `reddish`, `predator`, or `shredded` - without that, one
long file full of incidental substring matches outranks the file the term is actually about.

`--tag <tag>` narrows to files carrying that tag; with no search terms it just lists them.
`--type user|feedback|project|reference` narrows to one type. `-n` caps the result count.

### `stats` - where is the KB going stale?

```console
$ python3 kb.py stats
KB: /path/to/memory
files: 4
by type: {'feedback': 1, 'project': 1, 'reference': 1, 'user': 1}
oldest: 2026-07-28 project_kb_engine, 2026-07-30 feedback_name_every_magic_number, ...
newest: 2026-07-30 feedback_name_every_magic_number, ...
```

### `log` - append to the history

```console
$ python3 kb.py log ingest reference_atomic_writes_on_posix "why os.replace beats writing in place"
logged: - **Ingest** reference_atomic_writes_on_posix: why os.replace beats writing in place
```

```markdown
# KB log

History of KB events (ingest / lint / migrate / audit), date-grouped, newest first (OKF `log.md`).

## 2026-07-30

- **Ingest** reference_atomic_writes_on_posix: why os.replace beats writing in place
```

Appends are surgical: the file is not reparsed or re-rendered, one line is inserted under
today's heading (creating the heading if needed). Hand-written preambles, continuation
lines, sub-bullets, and annotated headings like `## 2026-07-10 (audit pass)` survive
byte-for-byte. A purely legacy flat log (`- DATE event slug note` lines) is converted to the
date-grouped form once - but only if it is *purely* legacy. One sub-bullet anywhere in it and
the converter refuses and leaves the bytes alone, because the rebuild would drop that line.

### `heal` - the one command to run

```console
$ python3 kb.py heal
```

`migrate --apply` -> `index --apply` -> `migrate --apply` again. The third pass matters: the
second `migrate` settles titles that were derived from the `MEMORY.md` the `index` pass just
rewrote. Without it the file and the index disagree and the KB is left non-idempotent.

`heal` also normalises a legacy `log.md` and re-flattens `_`-prefixed sidecars before it
starts, and it bails out silently on a KB with more than 5000 files or more than 50 MB of
content - it regex-processes every body several times, and a `SessionStart` hook has about
30 seconds before the harness kills it.

---

## SessionStart hook integration

The point of `heal` is that you never run it. Wire it into `~/.claude/settings.json` and
every session starts against a normalised KB:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          { "type": "command", "command": "python3 $HOME/.claude/kb/kb.py heal" }
        ]
      }
    ]
  }
}
```

With no `--dir`, `heal` resolves the *current project's* memory dir, so one global hook heals
whatever project it fires in and no-ops in projects that have no KB. The harness discards
the hook's stdout, which is why the size guards above exist and why `audit.py` is a separate
gate - a warning nobody reads is not a warning.

## The health gate

`audit.py` is the cheap, no-LLM check that everything is actually fine. It walks every
`~/.claude/projects/*/memory` (or the colon-separated dirs in `$KB_ROOTS`) and asserts four
things per KB: lint is CLEAN, a dry-run `migrate` would rewrite **0** files (i.e. the KB is
idempotent - `heal` has nothing left to do), every frontmatter block parses as YAML, and
`MEMORY.md` is inside the loader budget.

```console
$ KB_ROOTS=/path/to/memory python3 audit.py
KB health gate:
  OK   demo-kb
PASS

$ KB_ROOTS=/path/to/memory python3 audit.py     # with one dangling link
KB health gate:
  FAIL demo-kb                  lint not CLEAN
FAIL
```

Exit 0 = PASS, 1 = FAIL, so it drops straight into cron or a pre-commit hook. The
idempotency check is the one that catches what `lint` cannot: a freshly written fact
carrying a harness `modified:` stamp lints perfectly CLEAN but is not normalised, and the
next `heal` will rewrite it. `audit.py` sees the pending rewrite.

Import it instead of shelling out if you want the result programmatically:

```python
import audit
ok, lines = audit.gate()
```

## Slash commands

`commands/memory.md` and `commands/kb-audit.md` are Claude Code slash commands wrapping the
engine. `/memory` gives the agent the ingest discipline (query first, edit-don't-duplicate,
`heal`, confirm CLEAN, log it). `/kb-audit` is a self-contained health audit that is cheap
when the KB is healthy: it runs the fast gate, hashes the code to detect changes, and only
escalates to a full adversarial review when something actually changed or you pass `deep`.
It also carries a data-loss guard - snapshot before editing, diff prose after - because the
one unacceptable outcome for a maintenance tool is losing a fact.

---

## Design notes

### Why atomic writes everywhere

Every write goes through `write_atomic`: a temp file in the *same directory*, then
`os.replace`. Rename within one filesystem is atomic, so a crash, a full disk, or an over-
quota `EDQUOT` mid-write leaves the original file completely intact. Writing in place
truncates first, and a failure in that window destroys the file.

This is not theoretical for this tool. `heal` rewrites the whole KB from a session-start
hook, unattended, on every session. The failure mode it must not have is "truncated half a
fact and nobody noticed for three weeks".

Two details that are easy to get wrong and are handled: the temp file inherits the original's
mode (`mkstemp` creates `0600`, which would silently tighten permissions on every heal; new
files get `0644`), and the `except BaseException` cleanup unlinks the temp file so a failed
write does not leave `.kbtmp-*` litter behind.

### Never rewrite what you cannot round-trip

The strongest rule in the codebase. Two guards implement it:

- **`fm_simple()`** returns False for frontmatter that the flat-key parser cannot represent
  losslessly: block scalars (`|`, `>`), wrapped continuation lines, non-`tags` block
  sequences, and duplicate top-level keys. `migrate` *skips* those files entirely and reports
  the count. It never partially parses and rewrites them.
- **`decodes_utf8()`** guards every writer. `read_text` decodes with `errors="replace"`, so a
  latin-1 byte in a file body becomes `U+FFFD`; writing that text back would burn the
  replacement character over the real bytes with no backup and no way to recover them. So
  writers leave the file byte-untouched and `lint` gates on it until a human re-encodes it.

Only `tags` is accepted as a YAML block sequence, and the reason is round-tripping, not
convenience: `tags` is a flat list of short scalars, so the inline `[a, b]` form the renderer
emits reads back identically. An arbitrary custom block sequence would render inline, read
back as a plain *string*, and re-quote itself on the next pass - non-idempotent churn
forever. Those are refused instead.

### Why the quoting is its own small subsystem

The invariant is `unquote(render_scalar(x)) == x` for **every** `x`, and there is a fuzz
test asserting exactly that. Getting there means quoting more aggressively than looks
necessary:

- YAML-reserved tokens - `true`, `null`, `yes`, `123`, `1.5`, `~` - must be quoted or they
  come back as a bool, `None`, or a number instead of your string.
- A value *ending* in `:` (`"Run the following:"`) is invalid bare YAML.
- A value is only treated as quoted if it is a **single balanced** quoted scalar. `'foo'
  beats 'bar'` starts and ends with a quote but is not quoted, and stripping it would delete
  the apostrophes on every heal.
- Flow context (inside `[a, b]`) needs strictly more quoting than block context: an unquoted
  comma would split one tag into two.

There is no "preserve the original bytes if they look fine" heuristic. Values are always
re-encoded canonically, because a heuristic is the thing that eventually eats a quote
character that was part of someone's content.

### Why one fact per file

Because the unit of retrieval, the unit of editing, and the unit of staleness are the same
thing. A file that holds three facts cannot have one `updated:` date that is true, cannot be
linked to precisely, and cannot be superseded without rewriting the two facts that were
still correct. One fact per file also makes deduplication a filename problem rather than a
diffing problem, and makes `git log` per fact actually mean something.

The cost is a lot of small files. That is what the generated index is for.

### Why wikilinks

`[[slug]]` is cheap enough that an LLM will actually write it mid-sentence, which is the
whole game - a graph nobody populates is worth nothing. Because the slug is the filename,
resolution is a dictionary lookup, and the resolver additionally accepts near-miss spellings
(kebab vs snake case, the title, the title with spaces) and `migrate` rewrites them to the
canonical form. Ambiguous spellings - two facts claiming the same title - are dropped from
the alias table rather than resolved arbitrarily, so they surface as dangling links for a
human instead of silently pointing at the wrong fact.

Link rewriting is code-aware: fenced blocks (backtick fences and `~~~` fences alike) and inline code spans are
split out and passed through untouched, so a `[[placeholder]]` in a shell example is never
"fixed".

Markdown links to local `.md` files are also checked, with the OKF citation convention
respected: a link into a real subdirectory (`references/external_paper.md`) is fine, a link
to a `.md` that does not exist anywhere is dangling.

### Why `MEMORY.md` has a size budget

`MEMORY.md` is dumped verbatim into the session context, and the loader truncates it - from
the tail, silently. Losing the tail means losing whole facts. So the index generator fits the
mirror to a byte budget (22 KB) and a line budget (155 lines) by degrading in a defined
order:

1. Shrink descriptions: 120 -> 90 -> 60 -> 42 -> 28 -> 18 characters.
2. Still over? Group the `Reference` section - comma-joined title links, several per line,
   no descriptions - and try the description ladder again.
3. Still over? Group `Feedback` and `Projects` too.

`User` facts are never grouped: there are few of them and they carry the highest-value
retrieval hooks. If even the fully-grouped, shortest-description tier does not fit, the
index is still written and a `WARNING` is printed - and because a hook's stdout goes
nowhere, `audit.py` checks the same budget so the breach actually reaches a human.

`index.md` has no budget at all. It is the canonical artifact; the cap belongs only to the
harness mirror.

### Why idempotency is a tested property, not a hope

`heal` runs on every session start. If it is not idempotent, it rewrites files forever: every
session dirties the git status of a directory nobody edited, and real edits get lost in the
churn. So "a second `migrate` rewrites 0 files" is asserted after every scenario in the test
suite, and it is one of the four things the health gate checks.

## Tests

```console
$ python3 test_kb.py | tail -1
==== 288 passed, 0 failed ====
```

Plain assertions, no framework, throwaway temp dirs, no side effects on real KBs. Exits 1 if
anything failed. Without PyYAML installed it reports 283 passed and 5 skipped.

The suite is mostly regression tests, and they read like a list of things that actually went
wrong: block sequences swallowing every frontmatter key that followed them, a list-valued
`title:` crashing the whole heal instead of just its own file, a `# comment` inside a code
fence being adopted as a document heading, an apostrophe-bearing value losing its quotes on
every pass, a parenthesised `(CLAUDE.md)` inside a description being harvested as a ghost
index entry, a legacy-log converter that would have eaten sub-bullets.

## License

MIT. See [LICENSE](LICENSE).
