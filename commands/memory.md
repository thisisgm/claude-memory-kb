---
description: Maintain the OKF memory KB - lint, query, ingest, index, stats
---

# Memory KB (`/memory`)

The project's memory dir is an OKF-format LLM-wiki: one fact per markdown file, YAML
frontmatter, `[[slug]]` wikilinks, `MEMORY.md` + `index.md` as the index, `log.md` as the
history. Engine: `~/.claude/kb/kb.py`. If the KB has a `_SCHEMA.md`, read it first - it is
that KB's own house rules and outranks anything here.

Argument: `$ARGUMENTS` (subcommand). If no subcommand, default to `lint`.

`kb.py` picks its target dir in this order: `--dir`, then `$KB_DIR`, then the memory dir of
the current project. Prefer running it from the project cwd so the default is right; pass
`--dir <memory-dir>` when you need to reach a specific KB from anywhere.

## Subcommands

### `lint` (default)

```bash
python3 ~/.claude/kb/kb.py lint
```

Reports frontmatter drift, dangling/empty `[[links]]`, index drift, missing timestamps.
If it reports auto-fixable issues (nested frontmatter, fixable links, index drift):

```bash
python3 ~/.claude/kb/kb.py heal && python3 ~/.claude/kb/kb.py lint
```

Then hand-resolve any remaining `dangling-link` items - they need judgment: pick the
correct target slug and edit the source file, or write the missing fact. Confirm the final
run prints `CLEAN`, then log it:

```bash
python3 ~/.claude/kb/kb.py log lint '*' "<what was fixed>"
```

### `query <terms>`

```bash
python3 ~/.claude/kb/kb.py query <terms>
```

Ranked matches (score, slug, type, title). Run this BEFORE ingesting anything - it is the
dedup check - and to recall by topic. `--tag <tag>` narrows to files carrying that tag,
`--type <user|feedback|project|reference>` to one type.

### `add` / `ingest <fact...>`

1. `python3 ~/.claude/kb/kb.py query <keywords>` - if an existing file already covers this,
   EDIT that file and bump its `updated:` instead of creating a near-duplicate.
2. Otherwise create `<memory-dir>/<type>_<topic>.md` with full frontmatter: `name` (= the
   filename slug), `title`, `description`, `type`, `updated: <today>`. Body = the fact
   itself; for `feedback`/`project` facts add **Why:** and **How to apply:** lines; link
   related facts with `[[slug]]`.
3. `python3 ~/.claude/kb/kb.py heal`, then
   `python3 ~/.claude/kb/kb.py log ingest <slug> "<one-line why>"`.
   Use `heal`, not `index --apply`: a just-written file can carry a harness `modified:`
   frontmatter stamp, and only the migrate pass inside `heal` strips it. `index` alone
   leaves the KB non-idempotent, and `lint` does not detect that (`audit.py` does).
4. `python3 ~/.claude/kb/kb.py lint` - confirm `CLEAN`.

### `index`

```bash
python3 ~/.claude/kb/kb.py heal
```

Normalise frontmatter and regenerate `MEMORY.md` + `index.md` from the files. Run after any
add/edit/delete. `heal` is migrate + index + migrate; a bare `index --apply` regenerates the
index but leaves frontmatter drift behind.

### `stats`

```bash
python3 ~/.claude/kb/kb.py stats
```

Counts by type, plus the oldest and newest facts - the quickest read on which corner of the
KB is going stale.

## Rules

- Never hand-edit fact *content* in `MEMORY.md` or `index.md`; they are generated from the
  fact files. Edit the fact files, then `heal`. The one exception: a title you edit in the
  index is read back and preserved across regeneration, unless the fact file declares its
  own `title:`, which always wins.
- `name` == filename slug. Links use slugs. Dates are absolute ISO (`2026-07-30`), never
  "last week".
- One fact per file. If a file needs the word "also", it is probably two facts.
- Always end an ingest or lint session with `kb.py lint` showing `CLEAN` and a `kb.py log`
  entry recording what changed.
