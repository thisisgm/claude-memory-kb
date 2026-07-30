#!/usr/bin/env python3
"""Edge-case test suite for kb.py. Runs against throwaway temp dirs. No side effects on real KBs.

Run: python3 test_kb.py     (exit 0 = all passed).
PyYAML is optional: the YAML-conformance checks are skipped, and reported as skipped,
when it is not installed.
"""
import importlib.util, os, re, sys, tempfile, shutil, io, contextlib, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
spec = importlib.util.spec_from_file_location("kb", os.path.join(HERE, "kb.py"))
kb = importlib.util.module_from_spec(spec); spec.loader.exec_module(kb)

try:
    import yaml
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False

today = datetime.date.today().isoformat()

P = F = S = 0
def check(name, cond):
    global P, F
    if cond: P += 1; print(f"  ok  {name}")
    else:    F += 1; print(f"FAIL  {name}")

def skip(name):
    global S
    S += 1; print(f"skip  {name} (PyYAML not installed)")

def mk(d, slug, text):
    open(os.path.join(d, slug + ".md"), "w", encoding="utf-8").write(text)

class A:  # fake argparse namespace
    def __init__(self, **k): self.__dict__.update(k)

def run(fn, d, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(d, A(**kw))
    return buf.getvalue()

# ---------------------------------------------------------------- split_fm
print("\n== split_fm ==")
fm, raw, body = kb.split_fm("---\nname: x\ntype: reference\n---\n\nhello")
check("basic frontmatter parsed", fm["name"] == "x" and fm["type"] == "reference" and body.strip() == "hello")

fm, raw, body = kb.split_fm("---\nname: x\nmetadata:\n  type: feedback\n  originSessionId: abc\n---\nbody")
check("nested metadata promoted", fm.get("type") == "feedback" and fm.get("originSessionId") == "abc")

fm, raw, body = kb.split_fm("# heading\n\nno frontmatter here")
check("no-frontmatter returns None", fm is None and body.startswith("# heading"))

fm, raw, body = kb.split_fm("---\nline one of a thematic break section\n---\nmore prose")
check("body-leading '---' with no key:val treated as no-FM", fm is None)

# split_fm itself expects \n; read_text normalises CRLF upstream. Simulate normalised:
fm2, _, _ = kb.split_fm("---\nname: x\ntype: user\n---\nbody")
check("crlf handled upstream by read_text (normalised parses)", fm2["type"] == "user")

fm, raw, body = kb.split_fm('---\nname: x\ndescription: "a: b \\"q\\""\ntype: reference\n---\nbody')
check("quoted value with colon+escaped-quote kept raw", fm["description"] == '"a: b \\"q\\""')
check("unquote() strips+unescapes for display", kb.unquote(fm["description"]) == 'a: b "q"')

print("\n== read_text normalises line endings + BOM ==")
d = tempfile.mkdtemp(prefix="kbtestread-")
try:
    p = os.path.join(d, "crlf.md")
    open(p, "wb").write("﻿---\r\nname: x\r\ntype: user\r\n---\r\nbody\r\n".encode("utf-8"))
    fm, _, _ = kb.split_fm(kb.read_text(p))
    check("BOM + CRLF file still parses its frontmatter", fm and fm.get("type") == "user")
finally:
    shutil.rmtree(d, ignore_errors=True)

# ---------------------------------------------------------------- code-aware links
print("\n== code-aware links ==")
body = "see [[real_link]] and `[[in_code]]` and\n```\n[[in_fence]]\n```\ntail [[second]]"
got = kb.links_in(body)
check("links outside code extracted", "real_link" in got and "second" in got)
check("inline-code link ignored", "in_code" not in got)
check("fenced link ignored", "in_fence" not in got)
rw = kb.rewrite_links(body, lambda t, w: "[[FIXED]]" if t == "real_link" else w)
check("rewrite touches prose link", "[[FIXED]]" in rw)
check("rewrite leaves code link intact", "`[[in_code]]`" in rw and "[[in_fence]]" in rw)
check("tilde fences are code too", "[[in_tilde]]" not in kb.links_in("~~~\n[[in_tilde]]\n~~~"))

# ---------------------------------------------------------------- render_scalar / quoting
print("\n== frontmatter quoting ==")
check("plain value unquoted", kb.render_scalar("simple text") == "simple text")
check("colon-space value quoted", kb.render_scalar("a: b") == '"a: b"')
check("canonical: logical value with quotes as content is re-encoded (no verbatim preserve)",
      kb.render_scalar('a "x" b') in ('a "x" b', '"a \\"x\\" b"') and
      kb.unquote(kb.render_scalar('"already"')) == '"already"')
check("leading-# value quoted", kb.render_scalar("#hash").startswith('"'))
check("empty value quoted", kb.render_scalar("") == '""')
rt = kb.unquote(kb.render_scalar("has: colon and \"quotes\""))
check("quote->unquote round-trips", rt == 'has: colon and "quotes"')

# ---------------------------------------------------------------- migrate + idempotency + atomic
print("\n== migrate / idempotency / atomic ==")
d = tempfile.mkdtemp(prefix="kbtest-")
try:
    mk(d, "reference_widget_thing",
       "---\nname: reference_widget_thing\nmetadata:\n  type: reference\n  tags:\n    - hardware\n"
       "  originSessionId: sid1\n---\nwidget body, link to [[reference-gadget-thing]] and [[ ]] empty")
    mk(d, "reference_gadget_thing", "# Gadget Thing\n\nbody with colon: value and no frontmatter")
    mk(d, "feedback_some_rule", "---\nname: Some Rule\ntype: feedback\n---\nrule body")
    run(kb.cmd_migrate, d, apply=True)
    run(kb.cmd_index, d, apply=True)
    run(kb.cmd_migrate, d, apply=True)      # settle
    out2 = run(kb.cmd_migrate, d, apply=True)
    check("migrate idempotent (2nd pass 0 rewrites)", "rewrote 0/3" in out2)

    recs = {r["slug"]: r for r in kb.load(d)}
    q = recs["reference_widget_thing"]
    check("nested type promoted + name=slug", q["fm"]["type"] == "reference" and q["fm"]["name"] == "reference_widget_thing")
    check("originSessionId preserved", q["fm"].get("originSessionId") == "sid1")
    check("hand-set tag survives migrate", "tags" in q["fm"] and "hardware" in str(q["fm"]["tags"]))
    check("near-miss kebab link auto-fixed to slug", "[[reference_gadget_thing]]" in q["body"])
    check("empty [[ ]] link removed", "[[ ]]" not in q["body"] and "[[]]" not in q["body"])
    nc = recs["reference_gadget_thing"]
    check("no-FM file got frontmatter", nc["has_fm"] and nc["fm"]["type"] == "reference")
    check("no-FM title from heading", kb.derive_title(nc["fm"], nc["slug"], nc["body"]) == "Gadget Thing")
    check("colon body -> quoted description in file", nc["fm"]["description"].startswith('"'))
    fb = recs["feedback_some_rule"]
    check("file that declares no tags gets no tags key", "tags" not in fb["fm"])
    check("feedback name normalised to slug", fb["fm"]["name"] == "feedback_some_rule")

    lint = run(kb.cmd_lint, d)
    check("lint CLEAN after migrate", "CLEAN" in lint)
    check("no leftover .kbtmp temp files", not any(x.startswith(".kbtmp-") for x in os.listdir(d)))

    # dangling link surfaces
    mk(d, "reference_has_dangling", "---\nname: reference_has_dangling\ntype: reference\ndescription: x\nupdated: 2026-01-01\n---\nlink [[does_not_exist_anywhere]]")
    lint2 = run(kb.cmd_lint, d)
    check("true dangling link flagged", "does_not_exist_anywhere" in lint2 and "dangling" in lint2)
finally:
    shutil.rmtree(d, ignore_errors=True)

# ---------------------------------------------------------------- atomic write preserves original on failure
print("\n== atomic write failure safety ==")
d = tempfile.mkdtemp(prefix="kbtest2-")
try:
    fp = os.path.join(d, "keep.md")
    open(fp, "w").write("ORIGINAL")
    try:
        # force a failure mid-write: pass a non-serialisable object
        kb.write_atomic(fp, 12345)   # .write(int) raises TypeError
    except Exception:
        pass
    check("original intact after failed write", open(fp).read() == "ORIGINAL")
    check("no temp file leaked", not any(x.startswith(".kbtmp-") for x in os.listdir(d)))
    kb.write_atomic(fp, "NEW CONTENT")
    check("successful atomic write replaces content", open(fp).read() == "NEW CONTENT")
finally:
    shutil.rmtree(d, ignore_errors=True)

# ---------------------------------------------------------------- flat index by type
print("\n== index sections are the four OKF types ==")
d = tempfile.mkdtemp(prefix="kbtest3-")
try:
    mk(d, "reference_plain_thing", "---\nname: reference_plain_thing\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nbody")
    run(kb.cmd_migrate, d, apply=True)
    recs = {r["slug"]: r for r in kb.load(d)}
    check("a file that declares no tags stays untagged", "tags" not in recs["reference_plain_thing"]["fm"])
    run(kb.cmd_index, d, apply=True)
    idx = open(os.path.join(d, "MEMORY.md")).read()
    check("references land under a single flat '## Reference' section",
          "## Reference" in idx and idx.count("## Reference") == 1)
finally:
    shutil.rmtree(d, ignore_errors=True)

# ---------------------------------------------------------------- dir resolution
print("\n== auto_dir / resolve_dir ==")
os.environ["CLAUDE_PROJECT_DIR"] = "/srv/work/notes"
check("auto_dir maps cwd->project memory key",
      kb.auto_dir() == os.path.expanduser("~/.claude/projects/-srv-work-notes/memory"))
os.environ["CLAUDE_PROJECT_DIR"] = "/srv/work/notes/"   # trailing slash
check("auto_dir strips trailing slash",
      kb.auto_dir() == os.path.expanduser("~/.claude/projects/-srv-work-notes/memory"))
check("explicit dir wins over everything", kb.resolve_dir("/tmp/explicit") == "/tmp/explicit")
check("explicit dir expands ~", kb.resolve_dir("~/kbdir") == os.path.expanduser("~/kbdir"))
os.environ[kb.ENV_DIR_VAR] = "/tmp/from-env"
check("env var beats auto_dir", kb.resolve_dir(None) == "/tmp/from-env")
check("explicit dir still beats the env var", kb.resolve_dir("/tmp/explicit") == "/tmp/explicit")
del os.environ[kb.ENV_DIR_VAR]
check("no env var -> auto_dir", kb.resolve_dir(None) == kb.auto_dir())
del os.environ["CLAUDE_PROJECT_DIR"]

# ---------------------------------------------------------------- quoting hardening
print("\n== balanced-quote handling ==")
check("is_quoted: balanced double true", kb.is_quoted('"a b"'))
check("is_quoted: balanced single true", kb.is_quoted("'a b'"))
check("is_quoted: unbalanced false", not kb.is_quoted("'foo' beats 'bar'"))
check("is_quoted: double with inner unescaped quote false", not kb.is_quoted('"a" x "b"'))
check("unquote leaves unbalanced value intact (no apostrophe loss)", kb.unquote("'foo' beats 'bar'") == "'foo' beats 'bar'")
check("unquote strips a truly balanced single scalar", kb.unquote("'balanced value'") == "balanced value")
check("render_scalar quotes the unbalanced value to valid YAML", kb.render_scalar("'foo' beats 'bar'") == '"\'foo\' beats \'bar\'"')
check("unbalanced round-trips without loss", kb.unquote(kb.render_scalar("'foo' beats 'bar'")) == "'foo' beats 'bar'")

print("\n== canonical quote invariant ==")
_fuzz = ['', 'plain', 'a: b', '#c', '"already"', "'single'", "'foo' beats 'bar'",
         'ends"', '"starts', 'back\\slash', 'mix "a" \'b\'', 'trailing ', ' leading',
         'x:', 'Steps:', 'Run the following:', 'true', 'false', 'null', 'yes', '123', '1.5', '~',
         'a:b', 'http://x', 'emoji ok']
inv_ok = all(kb.unquote(kb.render_scalar(x)) == x for x in _fuzz)
check("unquote(render_scalar(x)) == x for all fuzz cases", inv_ok)
check("HIGH bug: value ending in ':' is quoted (valid YAML)", kb.render_scalar("Run the following:") == '"Run the following:"')
if HAVE_YAML:
    yaml_ok = True
    for x in _fuzz:
        try:
            if yaml.safe_load("k: " + kb.render_scalar(x) + "\n")["k"] != x:
                yaml_ok = False
        except Exception:
            yaml_ok = False
    check("render_scalar output is valid YAML decoding back to the string", yaml_ok)
    check("YAML-reserved 'null' quoted (stays a string)", yaml.safe_load("k: "+kb.render_scalar("null")+"\n")["k"] == "null")
    check("YAML-reserved 'true' quoted", yaml.safe_load("k: "+kb.render_scalar("true")+"\n")["k"] == "true")
    check("YAML-reserved '123' quoted", yaml.safe_load("k: "+kb.render_scalar("123")+"\n")["k"] == "123")
else:
    for _n in ("render_scalar output is valid YAML decoding back to the string",
               "YAML-reserved 'null' quoted (stays a string)",
               "YAML-reserved 'true' quoted", "YAML-reserved '123' quoted"):
        skip(_n)

print("\n== render_fm preserves custom keys ==")
_fmtxt = kb.render_fm({"name": "x", "type": "reference", "custom_key": "val", "aliases": "y"})
check("custom_key kept", "custom_key: val" in _fmtxt)
check("aliases kept", "aliases: y" in _fmtxt)

print("\n== fm_simple detects multi-line frontmatter ==")
check("flat is simple", kb.fm_simple("name: x\ntype: reference"))
check("metadata block is simple", kb.fm_simple("name: x\nmetadata:\n  type: reference"))
check("continuation line NOT simple", not kb.fm_simple("description: line one\n  line two\ntype: reference"))
check("block scalar NOT simple", not kb.fm_simple("description: >\n  folded text"))
check("tags block sequence IS simple (flat scalars, round-trips)", kb.fm_simple("tags:\n  - a\n  - b"))
check("NON-tags block sequence NOT simple (custom list can't round-trip inline)",
      not kb.fm_simple("aliases:\n  - a\n  - b"))

print("\n== migrate skips complex fm + preserves it ==")
d = tempfile.mkdtemp(prefix="kbtest5-")
try:
    complex_txt = "---\nname: reference_x\ntype: reference\ndescription: line one\n  DO NOT LOSE THIS\nupdated: 2026-01-01\n---\nbody"
    open(os.path.join(d, "reference_x.md"), "w").write(complex_txt)
    out = run(kb.cmd_migrate, d, apply=True)
    check("migrate reports a skipped complex file", "1 skipped" in out)
    check("complex file left byte-for-byte untouched (no data loss)",
          open(os.path.join(d, "reference_x.md")).read() == complex_txt)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== build_resolver drops ambiguous aliases ==")
_recs = [dict(slug="reference_a", fm={"name": "reference_a", "title": "Dup Title"}),
         dict(slug="reference_b", fm={"name": "reference_b", "title": "Dup Title"})]
_slugs, _alias = kb.build_resolver(_recs)
check("ambiguous title alias dropped", "dup title" not in _alias)
check("exact slug still resolves despite ambiguity", kb.resolve("reference_a", _slugs, _alias)[0] == "ok")
check("ambiguous near-miss -> dangling (surfaced by lint)", kb.resolve("Dup Title", _slugs, _alias)[0] == "dangling")

print("\n== cmd_query / cmd_log coverage ==")
d = tempfile.mkdtemp(prefix="kbtest7-")
try:
    open(os.path.join(d, "reference_widget_x.md"), "w").write("---\nname: reference_widget_x\ntype: reference\ndescription: widget knob stuff\nupdated: 2026-01-01\n---\nwidget knob body")
    qout = run(kb.cmd_query, d, terms=["widget"], n=5, tag=None, type=None)
    check("cmd_query returns a match", "reference_widget_x" in qout)
    qnone = run(kb.cmd_query, d, terms=["zzzznomatch"], n=5, tag=None, type=None)
    check("cmd_query no-match message", "no matches" in qnone)
    # relevance: a short term must not match as a SUBSTRING of unrelated body words
    # ("red" inside "reddish"/"predator"/"shredded" must not score a body hit).
    mk(d, "reference_widget_red_marker", "---\nname: reference_widget_red_marker\ntype: reference\ndescription: widget red marker missing\nupdated: 2026-01-01\n---\nwidget shows a red marker, marker missing")
    mk(d, "reference_bulk_noise", "---\nname: reference_bulk_noise\ntype: reference\ndescription: bulk invariants\nupdated: 2026-01-01\n---\n" + ("reddish predator hundreds shredded fired " * 40))
    top = run(kb.cmd_query, d, terms=["widget", "red", "marker"], n=5, tag=None, type=None).splitlines()[0]
    check("query 'widget red marker' top-hits the widget file, not substring-noise", "reference_widget_red_marker" in top)
    noise = run(kb.cmd_query, d, terms=["red"], n=5, tag=None, type=None)
    check("bare 'red' does NOT match reddish/shredded (word-boundary body)", "reference_bulk_noise" not in noise)
    check("prefix query still works via slug/desc (recall kept)", "reference_widget_red_marker" in run(kb.cmd_query, d, terms=["widget"], n=5, tag=None, type=None))
    lp = os.path.join(d, "log.md")
    run(kb.cmd_log, d, event="ingest", slug="reference_widget_x", note="n1")
    first = open(lp).read()
    run(kb.cmd_log, d, event="lint", slug="*", note="n2")
    second = open(lp).read()
    check("cmd_log never loses entries", "n1" in second and "n2" in second and "reference_widget_x" in second)
finally:
    shutil.rmtree(d, ignore_errors=True)

# ---------------------------------------------------------------- OKF section 7 log format
print("\n== OKF log.md format (spec section 7) ==")
d = tempfile.mkdtemp(prefix="kbtestlog-")
try:
    lp = os.path.join(d, "log.md")
    # legacy flat dialect, oldest-first, two dates
    open(lp, "w").write("# KB log\n\nAppend-only history of KB events "
                        "(ingest / lint / migrate / delete).\n\n"
                        "- 2026-07-07  migrate  *  big normalise\n"
                        "- 2026-07-07  ingest  reference_a  first fact\n"
                        "- 2026-07-10  audit  *  clean pass\n")
    run(kb.cmd_log, d, event="ingest", slug="reference_b", note="new fact")
    txt = open(lp).read()
    _heads = all(h in txt for h in (f"## {today}", "## 2026-07-10", "## 2026-07-07"))
    check("log has ISO date headings", _heads)
    check("log groups are newest-first",
          _heads and txt.index(f"## {today}") < txt.index("## 2026-07-10") < txt.index("## 2026-07-07"))
    check("no legacy flat lines remain", not re.search(r"^- \d{4}-\d{2}-\d{2}\s", txt, re.M))
    check("all legacy entries survived migration", "big normalise" in txt and "first fact" in txt and "clean pass" in txt)
    check("new entry present with bold event word", "**Ingest** reference_b" in txt and "new fact" in txt)
    # second write same day: entry lands under the existing today heading, no dup heading
    run(kb.cmd_log, d, event="audit", slug="*", note="second today")
    txt2 = open(lp).read()
    check("same-day write reuses the day group", txt2.count(f"## {today}") == 1 and "second today" in txt2)
    check("newest entry first within the day group",
          "second today" in txt2 and "**Ingest** reference_b" in txt2
          and txt2.index("second today") < txt2.index("**Ingest** reference_b"))
    check("nothing lost across rewrites", all(s in txt2 for s in ("big normalise", "first fact", "clean pass", "new fact")))
finally:
    shutil.rmtree(d, ignore_errors=True)

# ---------------------------------------------------------------- OKF section 7 log: LOSSLESS append
print("\n== OKF log.md is lossless ==")
d = tempfile.mkdtemp(prefix="kbtestlog2-")
try:
    lp = os.path.join(d, "log.md")
    # already-conformant log with rich OKF prose: continuation lines, sub-bullets,
    # a prose entry whose text begins with an ISO date, and an annotated date heading.
    rich = ("# KB log\n\nHand-written preamble that must survive.\n\n"
            "## 2026-07-10 (audit pass)\n\n"
            "- **Update** foo: did a thing\n"
            "  with a continuation line\n"
            "  - nested sub-bullet detail\n"
            "- **Note**: 2026-01-01 was the ship date\n\n"
            "## 2026-07-07\n\n"
            "- **Creation** bar: seeded\n")
    open(lp, "w").write(rich)
    run(kb.cmd_log, d, event="ingest", slug="baz", note="brand new")
    txt = open(lp).read()
    check("continuation line preserved", "with a continuation line" in txt)
    check("nested sub-bullet preserved", "- nested sub-bullet detail" in txt)
    check("date-leading prose entry not mangled/moved", "**Note**: 2026-01-01 was the ship date" in txt)
    check("annotated date heading preserved verbatim", "## 2026-07-10 (audit pass)" in txt)
    check("hand-written preamble preserved", "Hand-written preamble that must survive" in txt)
    check("all prior entries survive", all(s in txt for s in ("did a thing", "seeded", "brand new")))
    check("new entry under today's heading", f"## {today}" in txt and "**Ingest** baz: brand new" in txt)
    check("today's group is first (newest)", txt.index(f"## {today}") < txt.index("## 2026-07-10"))
    check("no duplicate today heading", txt.count(f"## {today}") == 1)
    check("no legacy flat line introduced", not re.search(r"^- \d{4}-\d{2}-\d{2}\s", txt, re.M))
    # a second same-day append keeps everything and stays newest-first within the day
    before = txt
    run(kb.cmd_log, d, event="lint", slug="*", note="pass two")
    txt2 = open(lp).read()
    check("second same-day append loses nothing", all(l in txt2 for l in before.split("\n") if l.strip() and not l.startswith("## ")))
    check("newest-first within day after 2nd append", txt2.index("pass two") < txt2.index("baz: brand new"))
    check("still single today heading", txt2.count(f"## {today}") == 1)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== OKF log: conformant file with no legacy lines is byte-stable except the insert ==")
d = tempfile.mkdtemp(prefix="kbtestlog3-")
try:
    lp = os.path.join(d, "log.md")
    conf = f"# KB log\n\nblurb\n\n## {today}\n\n- **Audit** *: earlier today\n\n## 2026-01-05\n\n- **Creation** x: old\n"
    open(lp, "w").write(conf)
    run(kb.cmd_log, d, event="ingest", slug="y", note="later")
    txt = open(lp).read()
    check("no legacy migration churn on a conformant log", "earlier today" in txt and "old" in txt)
    check("new entry newest within existing today group", txt.index("later") < txt.index("earlier today"))
    check("old date group untouched", "## 2026-01-05" in txt and txt.count("## 2026-01-05") == 1)
finally:
    shutil.rmtree(d, ignore_errors=True)

# ---------------------------------------------------------------- OKF index.md + okf_version
print("\n== OKF index.md generation (spec sections 6/11) ==")
d = tempfile.mkdtemp(prefix="kbtestidx-")
try:
    mk(d, "reference_solo_fact", "---\nname: reference_solo_fact\ntype: reference\ndescription: a fact\nupdated: 2026-01-01\n---\nbody")
    run(kb.cmd_index, d, apply=True)
    ip = os.path.join(d, "index.md")
    check("cmd_index writes index.md alongside MEMORY.md", os.path.exists(ip) and os.path.exists(os.path.join(d, "MEMORY.md")))
    idx = open(ip).read() if os.path.exists(ip) else ""
    check("index.md declares okf_version in root frontmatter", idx.startswith("---\n") and 'okf_version: "0.1"' in idx.split("---")[1])
    check("index.md enumerates concepts with descriptions", "reference_solo_fact.md" in idx and "a fact" in idx)
    mem = open(os.path.join(d, "MEMORY.md")).read()
    check("MEMORY.md (harness mirror) has NO frontmatter", not mem.startswith("---"))
    check("index.md and MEMORY.md enumerate the same concepts",
          "reference_solo_fact.md" in idx and "reference_solo_fact.md" in mem)
    check("mem_files excludes index.md (reserved, not a concept)",
          [os.path.basename(p) for p in kb.mem_files(d)] == ["reference_solo_fact.md"])
    # migrate must not treat index.md as a fact even after it exists
    out = run(kb.cmd_migrate, d, apply=True)
    check("migrate ignores index.md", "0/1" in out or "1/1" in out)  # only the fact counted
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== index.md keeps full descriptions past the MEMORY.md budget ==")
d = tempfile.mkdtemp(prefix="kbtestidx2-")
try:
    longdesc = "x" * 260   # much longer than INDEX_FULL_DESC and any MEMORY tier
    # enough concepts to blow past the 22KB MEMORY budget and force description shrink
    for i in range(180):
        mk(d, f"reference_bulk_{i:03d}", f"---\nname: reference_bulk_{i:03d}\ntype: reference\ndescription: {longdesc}\nupdated: 2026-01-01\n---\nb")
    out = run(kb.cmd_index, d, apply=True)
    idx = open(os.path.join(d, "index.md")).read()
    mem = open(os.path.join(d, "MEMORY.md")).read()
    check("index.md not byte-capped (>22KB allowed)", len(idx.encode()) > kb.MEMORY_BYTE_BUDGET)
    check("MEMORY.md respects its budget", len(mem.encode()) <= kb.MEMORY_BYTE_BUDGET)
    check("index.md descriptions much fuller than MEMORY.md", "x" * 120 in idx and "x" * 120 not in mem)
    check("both list all 180 concepts", idx.count("reference_bulk_") >= 180 and mem.count("reference_bulk_") >= 180)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== OKF sidecar frontmatter conformance (spec section 9 rule 2) ==")
d = tempfile.mkdtemp(prefix="kbtestside-")
try:
    # a `_`-prefixed sidecar re-nested by the harness (type buried in metadata:) -
    # a generic OKF/YAML consumer sees NO top-level type. Body has a `---` YAML example
    # inside a fence that must NOT be mistaken for frontmatter and must survive verbatim.
    nested_side = ("---\nname: _SCHEMA\ndescription: the schema\nmetadata:\n  node_type: memory\n"
                   "  title: Schema\n  type: schema\n  updated: 2026-07-12\n---\n\n"
                   "# Schema doc\n\nExample:\n```yaml\n---\ntype: reference\n---\n```\nend.\n")
    sp = os.path.join(d, "_SCHEMA.md")
    open(sp, "w").write(nested_side)
    mk(d, "reference_a_fact", "---\nname: reference_a_fact\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nb")
    check("raw top-level type is missing on the nested sidecar (the bug)", kb._top_level_type(kb.split_fm(nested_side)[1]) is None)
    lout = run(kb.cmd_lint, d)
    check("lint flags a sidecar lacking top-level type", "[sidecar-frontmatter]" in lout and "_SCHEMA.md" in lout)
    # heal must re-flatten it
    _orig = kb.auto_dir; kb.auto_dir = lambda: d
    try:
        kb.cmd_heal(d, A())
    finally:
        kb.auto_dir = _orig
    healed = open(sp).read()
    _tl_raw = re.match(r"^---\n(.*?)\n---", healed, re.S).group(1)
    check("heal promoted type to top level", kb._top_level_type(_tl_raw) == "schema")
    check("heal dropped node_type harness artifact from sidecar", "node_type" not in _tl_raw)
    if HAVE_YAML:
        tl = yaml.safe_load(_tl_raw)
        check("healed sidecar frontmatter is valid flat YAML", isinstance(tl, dict) and tl.get("type") == "schema")
    else:
        skip("healed sidecar frontmatter is valid flat YAML")
    check("sidecar body preserved verbatim (fenced --- example intact)",
          "```yaml\n---\ntype: reference\n---\n```" in healed and "end." in healed)
    check("mem_files still excludes the sidecar", "_SCHEMA.md" not in [os.path.basename(p) for p in kb.mem_files(d)])
    lout2 = run(kb.cmd_lint, d)
    check("healed sidecar clears the lint issue and KB is CLEAN", "[sidecar-frontmatter]" not in lout2 and "CLEAN" in lout2)
    # idempotent: a second heal does not rewrite the now-flat sidecar
    b1 = open(sp).read()
    _orig = kb.auto_dir; kb.auto_dir = lambda: d
    try: kb.cmd_heal(d, A())
    finally: kb.auto_dir = _orig
    check("sidecar normalisation idempotent", open(sp).read() == b1)
    # a plain-prose sidecar (no frontmatter, e.g. a README) is allowed, not flagged
    open(os.path.join(d, "_NOTES.md"), "w").write("# Notes\n\njust prose, no frontmatter\n")
    check("plain-prose sidecar (no frontmatter) is not flagged", "_NOTES.md" not in run(kb.cmd_lint, d))
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== per-KB index heading ==")
check("kb_title derives the project name from the project key",
      kb.kb_title("/x/.claude/projects/-Users-alice-code-notes/memory") == "code-notes")
check("kb_title handles a linux home prefix",
      kb.kb_title("/x/.claude/projects/-home-dev-src-widgets/memory") == "src-widgets")
check("kb_title of a standalone dir is the dir's own name", kb.kb_title("/tmp/whatever") == "whatever")
check("kb_title of a bare 'memory' dir climbs to its parent", kb.kb_title("/srv/notes/memory") == "notes")
check("kb_title falls back to 'Memory' at the filesystem root", kb.kb_title("/") == "Memory")

# ---------------------------------------------------------------- lint: OKF additions
print("\n== lint OKF additions ==")
d = tempfile.mkdtemp(prefix="kbtestlint-")
try:
    mk(d, "reference_lonely", "---\nname: reference_lonely\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nno links here, and a broken [md link](reference_gone.md)")
    mk(d, "reference_linked", "---\nname: reference_linked\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\npoints at [[reference_lonely]]")
    lout = run(kb.cmd_lint, d)
    check("lint flags missing index.md as an issue", "[okf-index]" in lout)
    check("lint flags a dangling markdown link", "[dangling-mdlink]" in lout and "reference_gone.md" in lout)
    check("lint reports isolated pages (no inbound links) as info", "isolated" in lout and "reference_linked" in lout)
    run(kb.cmd_index, d, apply=True)
    mk(d, "reference_lonely", "---\nname: reference_lonely\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nno links here, plus a good [md link](reference_linked.md)")
    lout2 = run(kb.cmd_lint, d)
    check("index.md write clears the okf-index issue", "[okf-index]" not in lout2)
    check("valid local markdown link is not flagged", "[dangling-mdlink]" not in lout2)
    # legacy log detected
    open(os.path.join(d, "log.md"), "w").write("# KB log\n\n- 2026-07-07  ingest  reference_lonely  old line\n")
    lout3 = run(kb.cmd_lint, d)
    check("lint flags legacy log.md dialect", "[legacy-log]" in lout3)
    run(kb.cmd_log, d, event="lint", slug="*", note="normalise")
    lout4 = run(kb.cmd_lint, d)
    check("cmd_log write clears the legacy-log issue", "[legacy-log]" not in lout4 and "legacy-log=0" in lout4)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== lint OKF refinements ==")
d = tempfile.mkdtemp(prefix="kbtestref-")
try:
    os.makedirs(os.path.join(d, "references"), exist_ok=True)
    open(os.path.join(d, "references", "external_paper.md"), "w").write("# Paper\n\nmirrored source")
    # markdown link into a real subdirectory (OKF citation) must NOT be flagged dangling
    mk(d, "reference_cite", "---\nname: reference_cite\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\ncites [paper](references/external_paper.md) and [absent](reference_nope.md)")
    mk(d, "feedback_leaf", "---\nname: feedback_leaf\ntype: feedback\ndescription: d\nupdated: 2026-01-01\n---\na leaf rule, never linked")
    run(kb.cmd_index, d, apply=True)
    lout = run(kb.cmd_lint, d)
    check("md-link to existing subdir file NOT flagged", "external_paper.md" not in lout)
    check("md-link to truly-absent .md IS flagged", "[dangling-mdlink]" in lout and "reference_nope.md" in lout)
    check("isolated metric counts only reference pages (feedback leaf excluded)",
          "feedback_leaf" not in lout.split("graph:")[1].split("\n")[0] if "graph:" in lout else True)
    # an index.md that mentions okf_version only in BODY prose, not frontmatter, is flagged
    ip = os.path.join(d, "index.md")
    open(ip, "w").write("# demo memory KB\n\nthis index has no frontmatter but says okf_version in prose\n")
    check("okf-index checks frontmatter, not whole-file substring", "[okf-index]" in run(kb.cmd_lint, d))
    # a grouped (conformant) log with a date-leading prose entry is NOT flagged legacy
    open(os.path.join(d, "log.md"), "w").write("# KB log\n\n## 2026-07-10\n\n- **Note** *: 2026-01-01 shipped\n")
    check("grouped log with date-leading prose NOT flagged legacy", "[legacy-log]" not in run(kb.cmd_lint, d))
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== hand-edited title survives heal ==")
d = tempfile.mkdtemp(prefix="kbtesttitle-")
try:
    mk(d, "reference_widget_thing", "---\nname: reference_widget_thing\ntitle: Old Title\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nb")
    run(kb.cmd_index, d, apply=True)          # MEMORY.md now curates "Old Title"
    # user hand-edits the concept file's title; MEMORY.md still says Old Title
    mk(d, "reference_widget_thing", "---\nname: reference_widget_thing\ntitle: New Better Title\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nb")
    run(kb.cmd_migrate, d, apply=True)
    r = {x["slug"]: x for x in kb.load(d)}["reference_widget_thing"]
    check("hand-edited fm title wins over stale MEMORY.md curation", r["fm"].get("title") == "New Better Title")
    check("derive_title returns the new title", kb.derive_title(r["fm"], r["slug"], r["body"]) == "New Better Title")
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== heal respects explicit --dir, else current project ==")
d = tempfile.mkdtemp(prefix="kbtestheal-")
d2 = tempfile.mkdtemp(prefix="kbtestheal2-")
try:
    mk(d, "reference_explicit_target", "---\nname: reference_explicit_target\nmetadata:\n  type: reference\n  tags:\n    - networking\n  updated: 2026-07-12\n---\nb")
    # explicit --dir d heals d even though auto_dir points elsewhere (d2)
    _orig = kb.auto_dir; kb.auto_dir = lambda: d2
    try:
        kb.cmd_heal(d, A())                    # explicit target d
    finally:
        kb.auto_dir = _orig
    healed = open(os.path.join(d, "reference_explicit_target.md")).read()
    check("explicit --dir heals THAT dir (not auto_dir)", "metadata:" not in healed and "tags: [networking]" in healed)
    # no explicit dir (None) -> heal targets auto_dir
    mk(d2, "reference_auto", "---\nname: reference_auto\nmetadata:\n  type: reference\n  updated: 2026-07-12\n---\nb")
    _orig = kb.auto_dir; kb.auto_dir = lambda: d2
    try:
        kb.cmd_heal(None, A())                 # no explicit dir -> auto_dir (d2)
    finally:
        kb.auto_dir = _orig
    check("no --dir heals the current project (auto_dir)", "metadata:" not in open(os.path.join(d2, "reference_auto.md")).read())
finally:
    shutil.rmtree(d, ignore_errors=True); shutil.rmtree(d2, ignore_errors=True)

print("\n== index.md staleness drift detector ==")
d = tempfile.mkdtemp(prefix="kbtestdrift-")
try:
    mk(d, "reference_one", "---\nname: reference_one\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nb")
    run(kb.cmd_index, d, apply=True)
    check("fresh index.md is clean", "[okf-index]" not in run(kb.cmd_lint, d))
    # a new concept appears (e.g. harness auto-write) without regenerating index.md
    mk(d, "reference_two", "---\nname: reference_two\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nb")
    lout = run(kb.cmd_lint, d)
    check("stale index.md (new concept, not reindexed) is flagged", "[okf-index]" in lout and "stale" in lout)
    run(kb.cmd_index, d, apply=True)
    check("reindex clears the staleness", "[okf-index]" not in run(kb.cmd_lint, d))
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== heal normalises a legacy log ==")
d = tempfile.mkdtemp(prefix="kbtesthealog-")
try:
    mk(d, "reference_x_fact", "---\nname: reference_x_fact\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nb")
    open(os.path.join(d, "log.md"), "w").write("# KB log\n\n- 2026-07-07  ingest  reference_x_fact  seeded\n")
    _orig = kb.auto_dir; kb.auto_dir = lambda: d
    try:
        kb.cmd_heal(d, A())
    finally:
        kb.auto_dir = _orig
    lt = open(os.path.join(d, "log.md")).read()
    check("heal migrated legacy log to date-grouped form", "## 2026-07-07" in lt and not re.search(r"^- \d{4}-\d{2}-\d{2}\s", lt, re.M))
    check("heal log migration lossless", "seeded" in lt and "reference_x_fact" in lt)
    check("heal wrote index.md with okf_version", 'okf_version: "0.1"' in open(os.path.join(d, "index.md")).read())
    lint_out = run(kb.cmd_lint, d)
    check("healed KB lints CLEAN incl OKF checks", "CLEAN" in lint_out)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== cmd_heal end-to-end ==")
d = tempfile.mkdtemp(prefix="kbtest8-")
try:
    # dirty nested-dialect file with a near-miss link
    open(os.path.join(d, "reference_alpha_502.md"), "w").write(
        "---\nname: reference_alpha_502\nmetadata:\n  type: reference\n  node_type: memory\n---\nlink [[reference-beta-x]] body")
    open(os.path.join(d, "reference_beta_x.md"), "w").write("# Beta X\n\nbody")
    os.environ["CLAUDE_PROJECT_DIR"] = "__NOPE__"    # force auto_dir to a nonexistent dir
    check("heal no-ops when project has no KB", kb.cmd_heal(None, A()) == 0)
    del os.environ["CLAUDE_PROJECT_DIR"]
    # drive heal directly against this dir by monkeypatching auto_dir
    _orig = kb.auto_dir
    kb.auto_dir = lambda: d
    try:
        kb.cmd_heal(d, A())
    finally:
        kb.auto_dir = _orig
    recs = {r["slug"]: r for r in kb.load(d)}
    check("heal normalised nested dialect (node_type dropped)", "node_type" not in recs["reference_alpha_502"]["fm"])
    check("heal fixed the near-miss link", "[[reference_beta_x]]" in recs["reference_alpha_502"]["body"])
    lint_out = run(kb.cmd_lint, d)
    check("heal left the KB lint-CLEAN", "CLEAN" in lint_out)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== first_heading skips code fences ==")
check("`# comment` in leading fence not taken as heading",
      kb.first_heading("```\n# not a heading\nx=1\n```\n\nreal prose") is None)
check("real heading after fence still found",
      kb.first_heading("```\n# code comment\n```\n\n# Real Heading\n") == "Real Heading")

print("\n== auto_dir mirrors the harness key sanitiser ==")
os.environ["CLAUDE_PROJECT_DIR"] = "/srv/work/my_proj.v2"
check("non-alnum (._) all map to '-'", kb.auto_dir() == os.path.expanduser("~/.claude/projects/-srv-work-my-proj-v2/memory"))
del os.environ["CLAUDE_PROJECT_DIR"]

print("\n== write_atomic preserves file mode ==")
d = tempfile.mkdtemp(prefix="kbtest4-")
try:
    fp = os.path.join(d, "m.md"); open(fp, "w").write("x"); os.chmod(fp, 0o644)
    kb.write_atomic(fp, "y")
    check("existing 0644 mode preserved after atomic write", (os.stat(fp).st_mode & 0o777) == 0o644)
    fp2 = os.path.join(d, "new.md")
    kb.write_atomic(fp2, "z")
    check("new file gets 0644 (not mkstemp 0600)", (os.stat(fp2).st_mode & 0o777) == 0o644)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== sidecar heal never rewrites lossy YAML (block scalars) ==")
d = tempfile.mkdtemp(prefix="kbtestaud1-")
try:
    sp = os.path.join(d, "_SCHEMA.md")
    orig = "---\nname: _SCHEMA\ntype: schema\ndescription: >\n  line one\n  line two\n---\n\nbody\n"
    open(sp, "w").write(orig)
    changed = kb._normalise_sidecar(sp)
    check("block-scalar sidecar left byte-identical", not changed and open(sp).read() == orig)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== quoted scalars decode once, then idempotent (no escape inflation) ==")
d = tempfile.mkdtemp(prefix="kbtestaud2-")
try:
    mk(d, "reference_quoted", '---\nname: reference_quoted\ntype: reference\ndescription: d\nupdated: "2026-01-13"\ncustom: "hello world"\n---\nbody')
    run(kb.cmd_migrate, d, apply=True)
    t1 = open(os.path.join(d, "reference_quoted.md")).read()
    check("quoted updated decoded to bare scalar", "updated: 2026-01-13" in t1 and '\\"' not in t1)
    check("quoted custom key decoded (no re-escape)", "custom: hello world" in t1)
    out = run(kb.cmd_migrate, d, apply=True)
    check("second migrate pass is a no-op (idempotent)", "rewrote 0/" in out)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== blank line inside metadata/tags block: keys survive ==")
d = tempfile.mkdtemp(prefix="kbtestaud3-")
try:
    mk(d, "reference_blank", "---\ntype: reference\nmetadata:\n\n  description: precious text\n  originSessionId: abc-123\n---\nBody prose here")
    fm, raw, _ = kb.split_fm(open(os.path.join(d, "reference_blank.md")).read())
    check("split_fm keeps keys after blank line in metadata", fm.get("description") == "precious text" and fm.get("originSessionId") == "abc-123")
    run(kb.cmd_migrate, d, apply=True)
    t = open(os.path.join(d, "reference_blank.md")).read()
    check("migrate preserves both values", "precious text" in t and "abc-123" in t)
    fm2, _, _ = kb.split_fm("---\ntype: reference\ntags:\n\n  - alpha\n---\nb")
    check("split_fm keeps tags items after blank line", fm2.get("tags") == ["alpha"])
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== hand-set tags survive migrate on every type ==")
d = tempfile.mkdtemp(prefix="kbtestaud4-")
try:
    mk(d, "reference_handtags", "---\nname: reference_handtags\ntype: reference\ndescription: d\nupdated: 2026-01-01\ntags:\n  - homelab\n  - storage\n---\nb")
    mk(d, "feedback_handtags", "---\nname: feedback_handtags\ntype: feedback\ndescription: d\nupdated: 2026-01-01\ntags: [style]\n---\nb")
    run(kb.cmd_migrate, d, apply=True)
    recs = {r["slug"]: r for r in kb.load(d)}
    check("block-seq hand tags survive on a reference", "homelab" in str(recs["reference_handtags"]["fm"].get("tags")))
    check("inline hand tags survive on a feedback fact", "style" in str(recs["feedback_handtags"]["fm"].get("tags")))
    out = run(kb.cmd_migrate, d, apply=True)
    check("hand-tag preservation is idempotent", "rewrote 0/" in out)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== hand-set title outranks name==slug on hyphen-named facts ==")
d = tempfile.mkdtemp(prefix="kbtestaud5-")
try:
    mk(d, "github-two-accounts-ssh", "---\nname: github-two-accounts-ssh\ntitle: Two GitHub accounts over SSH\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nb")
    run(kb.cmd_migrate, d, apply=True)
    t = open(os.path.join(d, "github-two-accounts-ssh.md")).read()
    check("explicit title survives migrate on hyphen slug", "title: Two GitHub accounts over SSH" in t)
    out = run(kb.cmd_migrate, d, apply=True)
    check("title fix idempotent", "rewrote 0/" in out)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== log normalise refuses impure legacy logs (no prose loss) ==")
d = tempfile.mkdtemp(prefix="kbtestaud6-")
try:
    p = os.path.join(d, "log.md")
    impure = "# old log\n\n- 2026-01-01  ingest  slug_a  note\n  - sub-bullet annotation\n- 2026-01-02  lint  *  clean\n"
    open(p, "w").write(impure)
    kb._log_normalise(d)
    check("impure legacy log left byte-identical", open(p).read() == impure)
    pure = "# old log\n\n- 2026-01-01  ingest  slug_a  note\n- 2026-01-02  lint  *  clean\n"
    open(p, "w").write(pure)
    kb._log_normalise(d)
    t = open(p).read()
    check("pure legacy log still converts to date groups", "## 2026-01-02" in t and "**Ingest** slug_a" in t)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== harness modified: artifact stripped by migrate ==")
d = tempfile.mkdtemp(prefix="kbtestaud7-")
try:
    mk(d, "reference_modkey", "---\nname: reference_modkey\ntype: reference\ndescription: d\nupdated: 2026-01-01\nmodified: 2026-07-18T10:00:00Z\n---\nb")
    run(kb.cmd_migrate, d, apply=True)
    t = open(os.path.join(d, "reference_modkey.md")).read()
    check("modified: dropped as harness artifact", "modified:" not in t)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== heal byte cap: giant KB skipped without processing ==")
d = tempfile.mkdtemp(prefix="kbtestaud8-")
try:
    mk(d, "reference_normal", "---\nname: reference_normal\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nb")
    with open(os.path.join(d, "reference_giant.md"), "w") as f:
        f.seek(51 * 1024 * 1024); f.write("x")
    rc_buf = io.StringIO()
    with contextlib.redirect_stdout(rc_buf):
        rc = kb.cmd_heal(d, A())
    check("heal returns 0 and writes no index on oversized KB", rc == 0 and not os.path.exists(os.path.join(d, "MEMORY.md")))
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== cmd_index over-budget WARNING branch ==")
d = tempfile.mkdtemp(prefix="kbtestaud9-")
try:
    # user_* facts: the User section is the one section no gmode tier groups, so this
    # is what still forces the ladder to run out and warn (feedback/project group at
    # gmode 2, references at gmode 1)
    for i in range(160):
        mk(d, f"user_rule_{i:03d}", f"---\nname: user_rule_{i:03d}\ntype: user\ndescription: rule number {i}\nupdated: 2026-01-01\n---\nb")
    out = run(kb.cmd_index, d, apply=True)
    mem = open(os.path.join(d, "MEMORY.md")).read()
    check("over-budget mirror still written with WARNING", "WARNING:" in out and mem.count("user_rule_") >= 160)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== audit.py flags an over-budget MEMORY.md ==")
d = tempfile.mkdtemp(prefix="kbtestaud10-")
try:
    import audit as _audit
    mk(d, "reference_one", "---\nname: reference_one\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nb")
    run(kb.cmd_migrate, d, apply=True)
    run(kb.cmd_index, d, apply=True)
    ok, probs = _audit.check_dir(d)
    check("in-budget KB passes audit budget check", not any("loader budget" in p for p in probs))
    check("a healthy KB passes the whole gate", ok and not probs)
    mem_p = os.path.join(d, "MEMORY.md")
    open(mem_p, "a").write("\n" * (kb.MEMORY_LINE_BUDGET + 5))
    ok2, probs2 = _audit.check_dir(d)
    check("over-budget MEMORY.md is a gate problem", any("loader budget" in p for p in probs2))
    os.environ["KB_ROOTS"] = d
    try:
        check("KB_ROOTS scopes the gate to the given dirs", _audit.kbs() == [d])
    finally:
        del os.environ["KB_ROOTS"]
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== cmd_query --tag / --type and cmd_stats coverage ==")
d = tempfile.mkdtemp(prefix="kbtestaud11-")
try:
    mk(d, "reference_alpha_thing", "---\nname: reference_alpha_thing\ntype: reference\ndescription: alpha fix\ntags: [networking]\nupdated: 2026-01-01\n---\nalpha body")
    mk(d, "reference_beta_thing", "---\nname: reference_beta_thing\ntype: reference\ndescription: beta fix\ntags: [storage]\nupdated: 2026-01-01\n---\nbeta body")
    mk(d, "feedback_style_rule", "---\nname: feedback_style_rule\ntype: feedback\ndescription: style rule\nupdated: 2026-01-01\n---\nrule")
    out = run(kb.cmd_query, d, terms=[], n=12, tag="networking", type=None)
    check("--tag alone lists everything carrying that tag", "reference_alpha_thing" in out and "reference_beta_thing" not in out)
    out = run(kb.cmd_query, d, terms=[], n=12, tag="no-such-tag", type=None)
    check("unknown tag prints no-files message", "no files tagged" in out)
    out = run(kb.cmd_query, d, terms=["fix"], n=12, tag="storage", type=None)
    check("tag+terms filters to the tagged subset", "reference_beta_thing" in out and "reference_alpha_thing" not in out)
    out = run(kb.cmd_query, d, terms=["rule"], n=12, tag=None, type="feedback")
    check("--type filter includes only that type", "feedback_style_rule" in out and "reference_alpha_thing" not in out)
    out = run(kb.cmd_stats, d)
    check("cmd_stats smoke: files + by type lines", "files" in out.lower() and "type" in out.lower())
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== MEMORY.md line budget: grouped reference fallback ==")
d = tempfile.mkdtemp(prefix="kbtestlines-")
try:
    mk(d, "user_who", "---\nname: user_who\ntype: user\ndescription: who the user is\nupdated: 2026-01-01\n---\nb")
    mk(d, "feedback_rule", "---\nname: feedback_rule\ntype: feedback\ndescription: a standing rule hook\nupdated: 2026-01-01\n---\nb")
    # 160 refs: flat one-per-line render is well under the byte budget but over the
    # line budget, so the LINE budget alone must trigger the grouped fallback
    for i in range(160):
        mk(d, f"reference_bulk_{i:03d}",
           f"---\nname: reference_bulk_{i:03d}\ntype: reference\ndescription: refdesc {i}\nupdated: 2026-01-01\n---\nb")
    _out = run(kb.cmd_index, d, apply=True)
    mem = open(os.path.join(d, "MEMORY.md")).read()
    idx = open(os.path.join(d, "index.md")).read()
    check("ladder stops at the refs-only tier, does not overshoot to grouped-all",
          "grouped-refs" in _out and "grouped-all" not in _out)
    check("mirror within line budget", mem.count("\n") <= kb.MEMORY_LINE_BUDGET)
    check("mirror within byte budget", len(mem.encode()) <= kb.MEMORY_BYTE_BUDGET)
    check("flat render would exceed the line budget (fallback was needed)",
          len(kb.mem_files(d)) + 10 > kb.MEMORY_LINE_BUDGET)
    check("grouped refs: several links per line", any(ln.count(".md)") >= 2 for ln in mem.splitlines()))
    check("grouped line width respected", all(len(ln) <= kb.GROUP_LINE_WIDTH for ln in mem.splitlines() if ln.count(".md)") >= 2))
    check("refs carry no descriptions in grouped mirror", "refdesc" not in mem)
    _user_sec = mem.split("## User")[1].split("##")[0]
    check("user/feedback sections keep one-per-line hooks", "- [" in _user_sec and "who the user is" in mem and "a standing rule hook" in mem)
    check("mirror still lists every concept (index_slugs parses grouped lines)",
          len(kb.index_slugs(d)[0]) == 162)
    check("index.md unaffected: full one-per-line descriptions", "refdesc 5" in idx and idx.count("\n") > mem.count("\n"))
    lint = run(kb.cmd_lint, d)
    check("orphans/ghosts check passes on grouped mirror",
          "orphans(file not indexed)=0" in lint and "ghosts(indexed,no file)=0" in lint)
    check("lint CLEAN with grouped mirror", "CLEAN" in lint)
    # curated titles survive a regenerate cycle through the grouped mirror
    run(kb.cmd_index, d, apply=True)
    mem2 = open(os.path.join(d, "MEMORY.md")).read()
    check("grouped index regeneration is stable", mem2 == mem)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== small KB mirror stays one-per-line with descriptions ==")
d = tempfile.mkdtemp(prefix="kbtestlines2-")
try:
    for i in range(5):
        mk(d, f"reference_small_{i}",
           f"---\nname: reference_small_{i}\ntype: reference\ndescription: small desc {i}\nupdated: 2026-01-01\n---\nb")
    run(kb.cmd_index, d, apply=True)
    mem = open(os.path.join(d, "MEMORY.md")).read()
    check("small mirror keeps one link per line", all(ln.count(".md)") <= 1 for ln in mem.splitlines()))
    check("small mirror keeps descriptions", "small desc 3" in mem)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== MEMORY.md line budget: gmode 2 groups feedback/projects as a last resort ==")
d = tempfile.mkdtemp(prefix="kbtestgmode2-")
try:
    mk(d, "user_who", "---\nname: user_who\ntype: user\ndescription: who the user is\nupdated: 2026-01-01\n---\nb")
    # Enough feedback+project facts that even grouped references cannot save the line
    # budget: grouping the reference section alone leaves these one-per-line.
    for i in range(100):
        mk(d, f"feedback_rule_{i:03d}", f"---\nname: feedback_rule_{i:03d}\ntype: feedback\ndescription: fbdesc {i}\nupdated: 2026-01-01\n---\nb")
    for i in range(40):
        mk(d, f"project_thing_{i:03d}", f"---\nname: project_thing_{i:03d}\ntype: project\ndescription: projdesc {i}\nupdated: 2026-01-01\n---\nb")
    for i in range(30):
        mk(d, f"reference_bulk_{i:03d}", f"---\nname: reference_bulk_{i:03d}\ntype: reference\ndescription: refdesc {i}\nupdated: 2026-01-01\n---\nb")
    out = run(kb.cmd_index, d, apply=True)
    mem = open(os.path.join(d, "MEMORY.md")).read()
    check("gmode 2 keeps the mirror within the line budget", mem.count("\n") <= kb.MEMORY_LINE_BUDGET)
    check("gmode 2 keeps the mirror within the byte budget", len(mem.encode()) <= kb.MEMORY_BYTE_BUDGET)
    check("no over-budget WARNING once fully grouped", "WARNING:" not in out)
    check("index print reports the grouped-all tier", "grouped-all" in out)
    _fb = mem.split("## Feedback")[1].split("##")[0]
    check("feedback grouped: several links per line", any(ln.count(".md)") >= 2 for ln in _fb.splitlines()))
    check("feedback drops descriptions when grouped", "fbdesc" not in mem and "projdesc" not in mem)
    check("grouped line width respected", all(len(ln) <= kb.GROUP_LINE_WIDTH for ln in mem.splitlines() if ln.count(".md)") >= 2))
    check("no fact lost to grouping (all 171 still indexed)", len(kb.index_slugs(d)[0]) == 171)
    check("User section still one-per-line with its hook", "who the user is" in mem)
    idx = open(os.path.join(d, "index.md")).read()
    check("index.md unaffected by the mirror tier", "fbdesc 5" in idx and "projdesc 5" in idx)
    check("lint CLEAN with a fully grouped mirror", "CLEAN" in run(kb.cmd_lint, d))
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== heal (not index) is what clears a harness modified: stamp ==")
d = tempfile.mkdtemp(prefix="kbtestheal9-")
try:
    # Reproduces a real gate failure: a freshly written fact carries the harness
    # `modified:` artifact, and an ingest recipe of index --apply + lint rewrites no
    # frontmatter, so the KB stays non-idempotent while lint still says CLEAN.
    body = ("---\nname: reference_fresh\ntitle: fresh fact\ndescription: d\ntype: reference\n"
            "tags: [networking]\nupdated: 2026-01-01\nmodified: 2026-07-25T13:13:54.770Z\n---\n\nbody\n")
    mk(d, "reference_fresh", body)
    run(kb.cmd_index, d, apply=True)
    check("index --apply alone leaves the harness stamp in place",
          "modified:" in open(os.path.join(d, "reference_fresh.md")).read())
    check("... and lint still reports CLEAN, so it cannot catch this",
          "CLEAN" in run(kb.cmd_lint, d))
    check("... while migrate dry-run sees the drift",
          "would rewrite 1/" in run(kb.cmd_migrate, d, apply=False))
    kb.cmd_heal(d, A(apply=True))
    check("heal strips the harness stamp",
          "modified:" not in open(os.path.join(d, "reference_fresh.md")).read())
    check("KB idempotent after heal", "would rewrite 0/" in run(kb.cmd_migrate, d, apply=False))
    check("body preserved through heal", "body" in open(os.path.join(d, "reference_fresh.md")).read())
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== writers never rewrite what they cannot round-trip ==")
d = tempfile.mkdtemp(prefix="kbtestbytes-")
try:
    # latin-1 bytes in a fact body. read_text decodes with errors="replace", so rewriting
    # would burn U+FFFD over the real bytes with no backup. The harness `modified:` stamp is
    # the reason a writer would want to rewrite this file at all.
    raw = (b"---\nname: reference_latin1_bytes\ntitle: latin1 bytes\ndescription: latin-1 encoded body\n"
           b"type: reference\nupdated: 2026-01-01\n"
           b"modified: 2026-07-25T09:00:00Z\n---\n\nCaf\xe9 na\xefve r\xe9sum\xe9 - latin-1 bytes.\n")
    p = os.path.join(d, "reference_latin1_bytes.md")
    open(p, "wb").write(raw)
    check("decodes_utf8 flags the file", kb.decodes_utf8(p) is False)
    kb.cmd_heal(d, A(apply=True))
    check("heal left the undecodable file byte-identical", open(p, "rb").read() == raw)
    lint = run(kb.cmd_lint, d)
    check("lint names the undecodable file instead of passing silently",
          "UNDECODABLE-utf8(untouched)=1" in lint and "[undecodable-utf8] reference_latin1_bytes" in lint)
    check("undecodable is gated (lint not CLEAN)", "CLEAN" not in lint)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== tags round-trip in flow context ==")
check("comma tag quoted in flow, plain in block",
      kb.render_scalar_flow("backup, restore") == '"backup, restore"'
      and kb.render_scalar("backup, restore") == "backup, restore")
check("bracket tag quoted in flow", kb.render_scalar_flow("a]b") == '"a]b"')
for v in ("backup, restore", "a]b", "a[b", "a{b}c", "plain", "with space", 'q"uote', "back\\slash"):
    rt = kb._parse_tags("[" + kb.render_scalar_flow(v) + "]")
    check(f"tags round-trip {v!r}", rt == [v])
check("two real tags still split", kb._parse_tags("[a, b]") == ["a", "b"])
d = tempfile.mkdtemp(prefix="kbtestflow-")
try:
    mk(d, "reference_x", "---\nname: reference_x\ntitle: x\ndescription: d\ntype: reference\n"
                         "tags:\n  - backup, restore\nupdated: 2026-01-01\n---\n\nbody\n")
    for _ in range(2):
        run(kb.cmd_migrate, d, apply=True)
    t = open(os.path.join(d, "reference_x.md")).read()
    check("one comma-bearing tag stays one tag across two migrates",
          'tags: ["backup, restore"]' in t)
    check("KB idempotent with a quoted flow tag", "would rewrite 0/" in run(kb.cmd_migrate, d, apply=False))
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== lint's nested-dialect signal is the block, not the word ==")
d = tempfile.mkdtemp(prefix="kbtestmeta-")
try:
    mk(d, "reference_alpha", "---\nname: reference_alpha\ntitle: Alpha\n"
        "description: the harness writes new memories in a nested metadata block\n"
        "type: reference\nupdated: 2026-01-01\nmetadata_source: harness\n---\n\nbody\n")
    kb.cmd_heal(d, A(apply=True))
    lint = run(kb.cmd_lint, d)
    check("the word 'metadata' in a value is not nested dialect", "nested=0" in lint)
    check("lint CLEAN (was permanently non-CLEAN, migrate could not fix it)", "CLEAN" in lint)
    mk(d, "reference_beta", "---\nname: reference_beta\nmetadata:\n  type: feedback\n---\n\nbody\n")
    check("a real nested metadata: block is still detected", "nested=1" in run(kb.cmd_lint, d))
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== title / type / duplicate-key / ghost handling ==")
check("explicit title: outranks a legacy human name:",
      kb.derive_title({"name": "Some Old Human Name", "title": "Real Title"}, "reference_x", "") == "Real Title")
check("legacy human name: still used when no title:",
      kb.derive_title({"name": "Some Old Human Name"}, "reference_x", "") == "Some Old Human Name")
check("quoted type: is honoured, not re-derived from the slug",
      kb.infer_type({"type": '"feedback"'}, "reference_x") == "feedback")
check("duplicate top-level key refuses the rewrite (no silent value loss)",
      kb.fm_simple("name: x\ntype: reference\ndescription: first\ndescription: second") is False)
check("non-duplicate frontmatter still rewritable",
      kb.fm_simple("name: x\ntype: reference\ndescription: only") is True)
d = tempfile.mkdtemp(prefix="kbtestghost-")
try:
    mk(d, "reference_widget_thing", "---\nname: reference_widget_thing\ntitle: t\n"
        "description: the rule lives in CLAUDE.md (CLAUDE.md) not here\ntype: reference\n"
        "tags: [networking]\nupdated: 2026-01-01\n---\n\nbody\n")
    kb.cmd_heal(d, A(apply=True))
    got, _ = kb.index_slugs(d)
    check("a parenthesised .md in a description is not harvested as a concept",
          got == {"reference_widget_thing"})
    check("no phantom ghost in lint", "ghosts(indexed,no file)=0" in run(kb.cmd_lint, d))
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== crash-safety: a block sequence on a scalar key never aborts a heal ==")
# build_resolver runs over ALL records before the per-file skip, and clean_desc runs in
# index, so a list-valued name/title/description would AttributeError (.lower()/.strip())
# and take down heal for every file. split_fm keeps these keys scalar; the malformed file
# is left untouched and its healthy siblings still normalise.
for _bad_key in ("name", "title", "description"):
    d = tempfile.mkdtemp(prefix="kbtest11-")
    try:
        _mal = (f"---\nname: reference_malformed\n{_bad_key}:\n  - a\n  - b\n"
                "type: reference\nupdated: 2026-01-01\n---\nmal body")
        mk(d, "reference_malformed", _mal)
        mk(d, "reference_sibling", "---\nname: reference_sibling\nmetadata:\n  type: reference\n  tags:\n    - networking\n  updated: 2026-07-12\n---\nsibling")
        _r = {x["slug"]: x for x in kb.load(d)}["reference_malformed"]
        check(f"split_fm keeps `{_bad_key}` scalar (not a list)", not isinstance(_r["fm"].get(_bad_key), list))
        crashed = False
        _orig = kb.auto_dir; kb.auto_dir = lambda: d
        try:
            kb.cmd_heal(d, A())
        except Exception:
            crashed = True
        finally:
            kb.auto_dir = _orig
        check(f"heal does NOT crash on a `{_bad_key}` block sequence", not crashed)
        check(f"malformed `{_bad_key}` file left byte-for-byte untouched", open(os.path.join(d, "reference_malformed.md")).read() == _mal)
        sib = open(os.path.join(d, "reference_sibling.md")).read()
        check(f"healthy sibling still normalised despite `{_bad_key}` neighbour", "metadata:" not in sib and "tags: [networking]" in sib)
    finally:
        shutil.rmtree(d, ignore_errors=True)

print("\n== heal normalises harness-nested block-seq tags ==")
# The harness auto-writes new memories in a nested `metadata:` dialect where `tags` is a
# YAML block sequence. Old bug: split_fm lost every metadata key AFTER the block sequence
# (updated/originSessionId dropped), and fm_simple rejected the block sequence as
# "multi-line" so migrate SKIPPED the file. Heal therefore could not normalise it ->
# permanent lint issue. Fix: split_fm collects block sequences (keeping in_meta so trailing
# keys survive) and fm_simple accepts them as flattenable.
_nested = ("---\nname: reference_widget_thing\ndescription: widget port stuff\n"
           "metadata:\n  node_type: memory\n  title: Widget Thing\n  type: reference\n"
           "  tags:\n    - networking\n  updated: 2026-07-12\n"
           "  originSessionId: sid-9\n---\nbody [[reference_beta_seed]]")
_fm, _raw, _body = kb.split_fm(_nested)
check("split_fm keeps `updated` after a block sequence", _fm.get("updated") == "2026-07-12")
check("split_fm keeps `originSessionId` after a block sequence", _fm.get("originSessionId") == "sid-9")
check("split_fm collects block-seq items into a list", _fm.get("tags") == ["networking"])
check("fm_simple accepts a block sequence (safely flattenable)", kb.fm_simple(_raw))

d = tempfile.mkdtemp(prefix="kbtest9-")
try:
    mk(d, "reference_widget_thing", _nested)
    mk(d, "reference_beta_seed", "---\nname: reference_beta_seed\ntype: reference\ndescription: d\nupdated: 2026-01-01\n---\nbeta")
    _orig = kb.auto_dir; kb.auto_dir = lambda: d
    try:
        kb.cmd_heal(d, A())
    finally:
        kb.auto_dir = _orig
    txt = open(os.path.join(d, "reference_widget_thing.md")).read()
    check("heal rewrote nested -> flat (no metadata: block)", "metadata:" not in txt)
    check("heal dropped node_type harness artifact", "node_type" not in txt)
    check("heal emitted inline tags list", "tags: [networking]" in txt)
    check("heal kept updated top-level", "\nupdated: 2026-07-12\n" in txt)
    check("heal kept originSessionId top-level", "originSessionId: sid-9" in txt)
    r = {x["slug"]: x for x in kb.load(d)}["reference_widget_thing"]
    check("healed file frontmatter now flat/simple", kb.fm_simple(r["raw"]) and "metadata" not in r["raw"])
    lint = run(kb.cmd_lint, d)
    check("heal left KB lint-CLEAN (no permanent nested/missing-updated)", "CLEAN" in lint)
    out2 = run(kb.cmd_migrate, d, apply=True)
    check("heal idempotent on harness-nested input (0 rewrites, 0 skips)",
          "rewrote 0/2" in out2 and "skipped" not in out2)
finally:
    shutil.rmtree(d, ignore_errors=True)

# Scope guard: only `tags` is accepted as a block sequence. A custom (non-tags) block-seq
# key can't round-trip through the inline `[a, b]` form (it reads back as a string and
# re-quotes each pass), so migrate must REFUSE it and leave the bytes untouched rather than
# churn it. split_fm still collects the items and keeps promoting the keys that follow, so
# lint reads the file accurately.
print("\n== non-tags block sequence is refused, not corrupted ==")
d = tempfile.mkdtemp(prefix="kbtest10-")
try:
    _custom = ("---\nname: reference_alias_thing\ndescription: d\nmetadata:\n  type: reference\n"
               "  aliases:\n    - alpha\n    - alfa\n  updated: 2026-07-12\n---\nbody")
    mk(d, "reference_alias_thing", _custom)
    _fm2, _raw2, _ = kb.split_fm(_custom)
    check("split_fm still promotes `updated` after a NON-tags block sequence", _fm2.get("updated") == "2026-07-12")
    check("split_fm does NOT expose a non-tags key as a list (crash-safety)", not isinstance(_fm2.get("aliases"), list))
    check("fm_simple refuses a NON-tags block sequence", not kb.fm_simple(_raw2))
    out = run(kb.cmd_migrate, d, apply=True)
    check("migrate SKIPS the custom block-seq file", "1 skipped" in out and "rewrote 0/1" in out)
    check("custom block-seq file left byte-for-byte untouched (no corruption)",
          open(os.path.join(d, "reference_alias_thing.md")).read() == _custom)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== mirror ladder: the byte budget still exercises the desc_n tiers ==")
d = tempfile.mkdtemp(prefix="kbtestdesc-")
try:
    # few enough facts that LINES always fit, but long descriptions blow the BYTE budget, so
    # only the desc_n shrink can save it: the one path the 180-ref fixture does not cover
    for i in range(60):
        mk(d, f"user_big_{i:03d}", f"---\nname: user_big_{i:03d}\ntype: user\n"
           f"description: {'x' * 400} {i}\nupdated: 2026-01-01\n---\nb")
    out = run(kb.cmd_index, d, apply=True)
    mem = open(os.path.join(d, "MEMORY.md")).read()
    idx = open(os.path.join(d, "index.md")).read()
    check("byte budget respected via description shrink", len(mem.encode()) <= kb.MEMORY_BYTE_BUDGET)
    check("line budget was never the constraint here", mem.count("\n") <= kb.MEMORY_LINE_BUDGET)
    check("mirror stayed one-per-line (flat tier, not grouped)", "flat" in out and "- [" in mem)
    check("descriptions were truncated in the mirror", "x" * 200 not in mem)
    check("index.md kept the long descriptions", "x" * 200 in idx)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== heal's third pass settles a title curated from the index it just rewrote ==")
d = tempfile.mkdtemp(prefix="kbtestsettle-")
try:
    # no title:, no body heading -> derive_title falls back to _CURATED, which comes from the
    # MEMORY.md that cmd_index rewrites mid-heal. Without the settling migrate the file and
    # the index disagree and the KB is left non-idempotent.
    mk(d, "reference_settle", "---\nname: reference_settle\ndescription: d\n"
        "type: reference\ntags: [networking]\nupdated: 2026-01-01\n---\n\nplain body\n")
    open(os.path.join(d, "MEMORY.md"), "w").write(
        "# x\n\n## Reference\n- [Stale Curated Title](reference_settle.md) - d\n")
    kb.cmd_heal(d, A(apply=True))
    check("KB idempotent immediately after heal (settling pass did its job)",
          "would rewrite 0/" in run(kb.cmd_migrate, d, apply=False))
    t = open(os.path.join(d, "reference_settle.md")).read()
    mem = open(os.path.join(d, "MEMORY.md")).read()
    check("file title and mirror title agree after heal",
          "Stale Curated Title" in t and "Stale Curated Title" in mem)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== lint: body-newer-than-updated counts past revisions, ignores future dates ==")
d = tempfile.mkdtemp(prefix="kbtestdates-")
try:
    mk(d, "reference_stale", "---\nname: reference_stale\ntitle: s\ndescription: d\n"
       "type: reference\nupdated: 2026-01-01\n---\n\n"
       "Body. **Hardened after review (2026-02-15, commit abc):** more detail.\n")
    mk(d, "reference_future", "---\nname: reference_future\ntitle: f\ndescription: d\n"
       "type: reference\nupdated: 2026-01-01\n---\n\n"
       "Body. The cron self-expires and removes itself after 2099-12-31.\n")
    mk(d, "reference_fresh2", "---\nname: reference_fresh2\ntitle: f2\ndescription: d\n"
       "type: reference\nupdated: 2026-03-01\n---\n\n"
       "Body cites an earlier event on 2026-02-01, which is not staleness.\n")
    kb.cmd_heal(d, A(apply=True))          # index them, else lint reports orphans not staleness
    lint = run(kb.cmd_lint, d)
    check("a past body date newer than updated: is counted once",
          "body-newer-than-updated=1" in lint)
    check("a FUTURE deadline in the body is not staleness", "body-newer-than-updated=2" not in lint)
    check("staleness is informational, not gated", "CLEAN" in lint)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n== heal refuses to guess a KB rather than no-op silently ==")
d = tempfile.mkdtemp(prefix="kbtestnodir-")
try:
    missing = os.path.join(d, "does-not-exist", "memory")
    out = run(kb.cmd_heal, missing, apply=True)
    check("heal says it did nothing instead of exiting 0 in silence",
          "no memory dir" in out and "--dir" in out)
    check("heal names the target it could not find", missing in out)
    check("heal created nothing on the way out", os.listdir(d) == [])
finally:
    shutil.rmtree(d, ignore_errors=True)

print(f"\n==== {P} passed, {F} failed"
      + (f", {S} skipped" if S else "") + " ====")
sys.exit(1 if F else 0)
