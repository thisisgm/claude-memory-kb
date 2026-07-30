#!/usr/bin/env python3
"""
audit.py - fast health gate for the OKF memory KBs. Cheap (seconds), no network,
no LLM. Exit 0 = healthy, 1 = a problem a human/agent must look at.

Checks every ~/.claude/projects/*/memory KB for:
  - lint CLEAN (no frontmatter/link/index drift)
  - idempotent (a dry-run migrate would rewrite 0 files -> already normalised)
  - valid YAML frontmatter (if PyYAML present)
  - MEMORY.md within the session-loader budget

Run standalone (`python3 audit.py`) or import audit.gate() -> (ok: bool, lines: list).
Set $KB_ROOTS to a colon-separated list of memory dirs to audit those instead.
"""
import glob, io, os, re, contextlib, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kb

try:
    import yaml
    _HAVE_YAML = True
except Exception:
    _HAVE_YAML = False


class _A:            # argparse stand-in
    apply = False


def _quiet(fn, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*a)
    return rc, buf.getvalue()


def kbs():
    """Every memory dir to audit: $KB_ROOTS if set, else all Claude Code project KBs."""
    roots = os.environ.get("KB_ROOTS")
    if roots:
        cand = [os.path.expanduser(p) for p in roots.split(":") if p]
    else:
        cand = glob.glob(os.path.expanduser("~/.claude/projects/*/memory"))
    return sorted(d for d in cand if os.path.isdir(d) and kb.mem_files(d))


def check_dir(d):
    """Return (ok, problems[]) for one KB dir."""
    probs = []
    rc, _ = _quiet(kb.cmd_lint, d, _A())
    if rc != 0:
        probs.append("lint not CLEAN")
    _, out = _quiet(kb.cmd_migrate, d, _A())
    m = re.search(r"would rewrite (\d+)/", out)
    if not m or int(m.group(1)) != 0:
        probs.append(f"not idempotent ({m.group(0) if m else 'parse-fail'}) -> heal drift")
    if _HAVE_YAML:
        bad = 0
        for p in kb.mem_files(d):
            fm = re.match(r"^---\n(.*?)\n---", kb.read_text(p), re.S)
            if fm:
                try:
                    yaml.safe_load(fm.group(1))
                except Exception:
                    bad += 1
        if bad:
            probs.append(f"{bad} invalid-YAML frontmatter")
    # Loader-budget check: cmd_index's over-budget WARNING goes to stdout, which a
    # SessionStart hook discards; the gate is the one place a breach must surface.
    mp = os.path.join(d, "MEMORY.md")
    if os.path.exists(mp):
        mem = kb.read_text(mp)
        if (len(mem.encode("utf-8")) > kb.MEMORY_BYTE_BUDGET
                or mem.count("\n") > kb.MEMORY_LINE_BUDGET):
            probs.append(
                f"MEMORY.md over loader budget "
                f"({len(mem.encode('utf-8'))}B/{mem.count(chr(10))} lines vs "
                f"{kb.MEMORY_BYTE_BUDGET}B/{kb.MEMORY_LINE_BUDGET}) -> split/merge facts")
    return (not probs), probs


def gate():
    lines, ok = [], True
    for d in kbs():
        good, probs = check_dir(d)
        ok = ok and good
        name = kb.kb_title(d)
        lines.append(f"  {'OK  ' if good else 'FAIL'} {name:24s} {'' if good else '; '.join(probs)}")
    return ok, lines


def main():
    ok, lines = gate()
    print("KB health gate:")
    print("\n".join(lines) or "  (no KBs found)")
    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
