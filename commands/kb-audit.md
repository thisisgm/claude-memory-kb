---
description: Continuous OKF memory-KB health audit (cheap when clean, deep only when needed)
---

# `/kb-audit` - memory-KB health audit

Self-contained and safe to run cold: a fresh session with no memory of prior work can run
this. Cheap when healthy; the expensive review runs ONLY when the code changed or you pass
`deep`. Argument: `$ARGUMENTS` (`deep` forces the full review).

## What this audits

- Engine `~/.claude/kb/kb.py`, tests `~/.claude/kb/test_kb.py`, gate `~/.claude/kb/audit.py`
- The auto-heal hook: the `SessionStart` entry in `~/.claude/settings.json` (runs `kb.py heal`)
- Command wiring: `~/.claude/commands/memory.md` and any project commands that query the KB
- Every KB the gate can see: `~/.claude/projects/*/memory`, or the dirs in `$KB_ROOTS`

## Step 1 - FAST GATE (always; seconds, no LLM)

```bash
python3 ~/.claude/kb/test_kb.py | tail -1      # must end "N passed, 0 failed"
python3 ~/.claude/kb/audit.py                  # per-KB lint + idempotency + YAML; exit 0 = PASS
```

GATE PASS = every test passes AND `audit.py` prints `PASS` (every KB CLEAN, idempotent,
valid YAML, `MEMORY.md` within the loader budget).

## Step 2 - CHANGE DETECTION

```bash
cat ~/.claude/kb/kb.py ~/.claude/kb/test_kb.py ~/.claude/kb/audit.py \
    ~/.claude/commands/memory.md ~/.claude/commands/kb-audit.md \
    2>/dev/null | shasum -a 256 | cut -d' ' -f1
```

Compare against `~/.claude/kb/.audit_state` (create it on the first run). CHANGED = the hash
differs.

## Step 3 - DECIDE

- **Gate FAILED** -> go to FIX.
- **Gate PASSED, code UNCHANGED, arg != `deep`** -> CONVERGED. Log it with
  `python3 ~/.claude/kb/kb.py log audit '*' 'clean (gate pass, no change)'`, report
  "CLEAN - converged, nothing to do", and STOP. Do not run the review. Do not invent edits.
- **Gate PASSED, code CHANGED or arg == `deep`** -> go to DEEP REVIEW.

## Step 4 - FIX (gate failed = stop the line)

Find the specific failing check. Fix it with the smallest readable change in `kb.py` (or in
the offending data file), **add a regression test to `test_kb.py`** that reproduces the
failure, and re-run Step 1 until green. A data-loss diff (see Step 6) is never acceptable.

## Step 5 - DEEP REVIEW (code changed, or `deep`)

Review adversarially, with every finding **verified before it counts**: default it to
FALSE_POSITIVE unless you can construct a concrete input that triggers it. Four angles, all
reading the real files:

1. **Engine** - data loss and corruption, the quote round-trip invariant
   (`unquote(render_scalar(x)) == x`), regex safety and backtracking, `split_fm` /
   `fm_simple` agreement, idempotency, `write_atomic` failure paths.
2. **Retrieval** - does `query` actually surface the right fact for a plausible question?
   Hunt for tags that no longer match how facts are named, and for facts unreachable by any
   realistic search.
3. **Hook** - `auto_dir` matches the harness project key exactly; `cmd_heal` cannot touch or
   corrupt the wrong dir, hang, or exceed the SessionStart timeout.
4. **Data + tests** - every KB lints CLEAN, frontmatter is valid YAML, `MEMORY.md` is
   consistent with the files, and named test-coverage gaps.

Apply ONLY verified findings. **Add a regression test per fix.** Re-run Step 1 until green,
then refresh the hash from Step 2 into `~/.claude/kb/.audit_state`.

## Step 6 - DATA-LOSS GUARD (deep runs)

**Take the snapshot BEFORE editing anything.** Nothing creates these automatically, and a
stale baseline makes the guard useless: every legitimate edit since then shows up as a
"difference" you have to disprove one file at a time.

```bash
M="${KB_DIR:?set KB_DIR to the memory dir being audited}"
mkdir -p "$M/../memory_backups"
tar czf "$M/../memory_backups/kbaudit-$(date +%Y%m%d-%H%M%S).tgz" -C "$M/.." "$(basename "$M")"
```

After the fixes, diff the current prose against that snapshot; the count must be 0. Extract
the snapshot to a temp dir, strip frontmatter, `[[links]]`, markdown-link targets and
whitespace from both sides, then diff the bodies. Strip link TARGETS too: migrate retargets
`[[slug]]` and `slug.md` links whenever facts are merged or renamed, which is intended
normalisation.

Any prose difference beyond intended link/frontmatter normalisation = STOP, investigate, do
not proceed. A file whose body grew without its `updated:` being bumped is a hygiene miss,
not data loss.

## Step 7 - REPORT (honest, terse)

- Converged: "CLEAN - N tests, M KBs healthy, 0 changes."
- Fixed: list each fix and the regression test that now guards it.

Never manufacture low-value churn. "Nothing to fix" is the success case. Log the outcome
either way.

## Run continuously

- Daily light gate (deep only when the code changed): `/loop 1d /kb-audit`
- Weekly full review regardless: `/loop 7d /kb-audit deep`
