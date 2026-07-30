#!/usr/bin/env python3
"""
kb.py - LLM-wiki / OKF maintenance engine for a Claude Code memory dir.

The memory dir is treated as an Open-Knowledge-Format (OKF v0.1) wiki:
  - one fact per markdown file
  - YAML frontmatter (OKF: `type` required; name/title/description/updated optional)
  - [[slug]] wikilinks form the concept graph
  - MEMORY.md is the index (OKF index.md), log.md is the history

Subcommands:
  lint     report drift/rot (read-only)         -> exit 1 if issues found
  migrate  normalise frontmatter + links        (dry-run unless --apply)
  index    rebuild MEMORY.md from files          (dry-run unless --apply)
  query    rank files by relevance (--tag filters on the files' own tags)
  stats    counts, oldest, health summary
  log      append an event line to log.md
  heal     silent migrate+index of the current project's KB (for the SessionStart hook)

Target dir resolution, in order: `--dir`, then the $KB_DIR environment variable, then
the memory dir of the current project (cwd mapped to a Claude Code project key).
All writes are atomic (temp file + os.replace) so a disk-full/EDQUOT or crash
mid-write can never truncate a memory file.
"""
import argparse, glob, os, re, sys, datetime, tempfile

ENV_DIR_VAR = "KB_DIR"                 # override the auto-resolved memory dir
TYPES = ("user", "feedback", "project", "reference")
FM_ORDER = ("name", "title", "description", "type", "tags", "updated", "originSessionId")
_DROP_KEYS = {"node_type", "metadata", "modified"}   # harness frontmatter artifacts, not content

# ---------------------------------------------------------------- io
def write_atomic(path, text):
    """Write text to path atomically: temp file in the same dir, then os.replace.
    A failed/partial write leaves the original file untouched (never truncated)."""
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".kbtmp-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o7777)   # preserve existing file mode
        except FileNotFoundError:
            os.chmod(tmp, 0o644)                             # new file: standard mode (mkstemp is 0600)
        os.replace(tmp, path)                      # atomic on the same filesystem
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

def read_text(path):
    # tolerate CRLF/CR so the \n-based frontmatter regex always matches; utf-8-sig so a
    # BOM cannot hide the frontmatter block from split_fm's ^--- anchor
    t = open(path, encoding="utf-8-sig", errors="replace").read()
    return t.replace("\r\n", "\n").replace("\r", "\n")

def decodes_utf8(path):
    """True iff the file is valid UTF-8. read_text decodes with errors="replace", which
    turns every undecodable byte into U+FFFD; writing that text back would destroy the
    original bytes with no backup and no way to recover them. So every WRITER guards on
    this and leaves the file byte-untouched instead - the same never-rewrite-what-we-
    cannot-round-trip policy fm_simple applies to lossy YAML. Readers are unaffected:
    U+FFFD in a lint report or a generated MEMORY.md description is cosmetic."""
    try:
        with open(path, "rb") as fh:
            fh.read().decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False
    except OSError:
        return True          # unreadable is a different problem; do not claim mojibake

# ---------------------------------------------------------------- helpers
def mem_files(d):
    # index.md + log.md are OKF reserved files, MEMORY.md is the harness mirror of
    # index.md, _-prefixed files are bundle docs (schema/markers): none are concepts.
    return sorted(f for f in glob.glob(os.path.join(d, "*.md"))
                  if os.path.basename(f) not in ("MEMORY.md", "index.md", "log.md")
                  and not os.path.basename(f).startswith("_")
                  and not os.path.basename(f).startswith(".kbtmp-"))

def sidecar_files(d):
    """`_`-prefixed .md bundle sidecars (e.g. _SCHEMA.md): documentation, excluded from the
    concept index and wikilink graph by convention, but still non-reserved OKF .md files
    that must carry parseable frontmatter with a non-empty top-level type."""
    return sorted(f for f in glob.glob(os.path.join(d, "_*.md"))
                  if not os.path.basename(f).startswith(".kbtmp-"))

def _top_level_type(raw):
    """Top-level `type:` from a raw frontmatter block, WITHOUT split_fm's metadata-flatten
    (a generic OKF/YAML consumer sees only unindented keys). None if absent/nested/empty."""
    if raw is None:
        return None
    for line in raw.splitlines():
        m = re.match(r"^([A-Za-z_][\w]*):\s?(.*)$", line)     # unindented key only
        if m and m.group(1) == "type":
            return m.group(2).strip() or None
    return None

def _normalise_sidecar(path):
    """Flatten a sidecar's frontmatter to top-level canonical (promote a nested `metadata:`
    block, drop the harness `node_type` artifact, guarantee a top-level `type`) while
    preserving the body verbatim. Undoes harness re-nesting so heal keeps `_`-prefixed
    files OKF-conformant. No-op when there is no frontmatter (a plain-prose sidecar is
    allowed) or it is already flat + typed. Returns True if it rewrote the file."""
    if not decodes_utf8(path):
        return False                               # undecodable bytes: never rewrite (would write U+FFFD back)
    text = read_text(path)
    fm, raw, body = split_fm(text)
    if fm is None:
        return False
    if not fm_simple(raw):
        return False                               # lossy YAML (block scalars etc): never rewrite, mirror cmd_migrate
    slug = slug_of(path)
    new = {}
    new["name"] = slug                             # deterministic: name == filename slug
    if isinstance(fm.get("title"), str) and fm["title"]:
        new["title"] = unquote(fm["title"])
    if isinstance(fm.get("description"), str) and fm["description"]:
        new["description"] = unquote(fm["description"])
    new["type"] = fm["type"] if isinstance(fm.get("type"), str) and fm.get("type") else "schema"
    if fm.get("updated"):
        new["updated"] = unquote(fm["updated"])    # decode: render_scalar wants LOGICAL values
    if fm.get("originSessionId"):
        new["originSessionId"] = unquote(fm["originSessionId"])
    for k, v in fm.items():                        # carry forward hand-added keys, drop harness artifacts
        if k not in FM_ORDER and k not in _DROP_KEYS and v:
            new[k] = unquote(v) if isinstance(v, str) else v
    newtext = render_fm(new) + "\n\n" + body.lstrip("\n")
    if newtext != text:
        write_atomic(path, newtext)
        return True
    return False

def kb_title(d):
    """Human name for a KB, used as the index heading and by audit.py's report.
    Inside a Claude Code projects tree: the project key with the leading home-dir
    prefix (`-Users-<user>-` / `-home-<user>-`) stripped. Any other dir: its own
    name, or its parent's when the dir is itself called `memory`."""
    p = os.path.abspath(d).rstrip("/")
    m = re.search(r"/projects/([^/]+)/memory$", p)
    if m:
        return re.sub(r"^-(?:Users|home)-[^-]+-", "", m.group(1)) or m.group(1)
    base = os.path.basename(p)
    if base in ("memory", ""):
        base = os.path.basename(os.path.dirname(p))
    return base or "Memory"

def slug_of(path):
    return os.path.basename(path)[:-3]

def split_fm(text):
    """Return (fm_dict, fm_raw, body). fm_dict flattens a nested `metadata:` block.
    Returns (None, None, text) when there is no real frontmatter (e.g. a body that
    merely starts with a `---` thematic break: the block parses to zero key:value pairs)."""
    m = re.match(r"^---\n(.*?)\n---[ \t]*\n?(.*)$", text, re.S)
    if not m:
        return None, None, text
    raw, body = m.group(1), m.group(2)
    fm, in_meta, last_key = {}, False, None
    for line in raw.splitlines():
        if not line.strip():
            continue                               # blank line inside fm: keep meta/seq state (mirror fm_simple)
        if re.match(r"^metadata:\s*$", line):
            in_meta = True
            last_key = None
            continue
        mseq = re.match(r"^\s+-\s+(.*)$", line)    # YAML block-sequence item ("  - x")
        if mseq and last_key is not None:
            # Only `tags` is collected into a list: fm_simple accepts a block sequence
            # solely for `tags` (a flat list of short scalars that round-trips through the
            # inline form), and a list value on any OTHER key would flow to build_resolver/
            # clean_desc as name/title/description and crash the whole KB heal (.lower()/
            # .strip() on a list). For a non-tags sequence we keep the key's scalar value
            # and just skip the items; crucially we do NOT touch in_meta, so keys AFTER the
            # sequence still promote.
            if last_key == "tags":
                if not isinstance(fm.get("tags"), list):
                    fm["tags"] = []
                fm["tags"].append(mseq.group(1).strip())
            continue
        m2 = re.match(r"^(\s*)([A-Za-z_][\w]*):\s?(.*)$", line)
        if not m2:
            in_meta = False
            last_key = None
            continue
        indent, key, val = m2.group(1), m2.group(2), m2.group(3).strip()
        if indent and not in_meta:
            last_key = None
            continue                               # stray indented line, not a real key
        fm[key] = val                              # nested keys promote to top level
        last_key = key
        if not indent:
            in_meta = False
    if not fm:
        return None, None, text                    # not frontmatter, just a `---` in prose
    return fm, raw, body

def fm_simple(raw):
    """True iff the frontmatter block is fully representable by split_fm AND safely
    re-emittable by render_fm: flat `key: val` lines, at most one nested `metadata:` block,
    and a `tags:` block sequence (`  - x`). Only `tags` is accepted as a block sequence
    because it is a flat list of short scalars whose inline round trip is lossless; an
    arbitrary custom block sequence would render inline (`[a, b]`), read back as a plain
    string, and re-quote on the next pass (non-idempotent), so those stay refused.
    Genuinely lossy YAML (block scalars |/>, wrapped/continued lines, non-`tags` sequences)
    -> False, so migrate leaves the file byte-untouched rather than dropping or corrupting
    the un-parsed content."""
    if raw is None:
        return True
    in_meta, last_key = False, None
    seen = set()                                   # top-level keys, to catch duplicates
    for line in raw.splitlines():
        if not line.strip():
            continue
        if re.match(r"^metadata:\s*$", line):
            in_meta = True
            last_key = None
            continue
        if re.match(r"^\s+-\s+\S", line) and last_key == "tags":
            continue                               # tags block-seq -> flattened to inline list
        m = re.match(r"^(\s*)([A-Za-z_][\w]*):\s?(.*)$", line)
        if not m:
            return False                           # continuation / orphan seq item / junk
        indent, key, val = m.group(1), m.group(2), m.group(3).strip()
        if indent and not in_meta:
            return False                           # indented key outside a metadata block
        if not indent:
            in_meta = False
            # split_fm keeps only the LAST occurrence of a repeated key, so rewriting the
            # file would silently discard the earlier value. Refuse it: leave the bytes
            # alone and let lint's multi-line-fm counter put it in front of a human.
            if key in seen:
                return False
            seen.add(key)
        last_key = key
        if val in ("|", ">", "|-", ">-", "|+", ">+"):
            return False                           # block scalar header
    return True

def mtime_date(path):
    return datetime.date.fromtimestamp(os.path.getmtime(path)).isoformat()

# A value is "quoted" only if it is a SINGLE balanced quoted scalar. A value like
# `'foo' beats 'bar'` merely starts+ends with a quote and must NOT be unquoted
# (doing so would silently drop its apostrophes on every heal).
_DQ = re.compile(r'^"(?:[^"\\]|\\.)*"$', re.S)
_SQ = re.compile(r"^'(?:[^']|'')*'$", re.S)

def is_quoted(v):
    return bool(_DQ.match(v) or _SQ.match(v))

def unquote(v):
    """Strip a surrounding YAML quote pair and unescape, for display/derivation.
    No-op unless v is a single balanced quoted scalar."""
    if not isinstance(v, str):                 # a list-valued key (e.g. tags) has no quotes
        return v
    if _DQ.match(v):
        return v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if _SQ.match(v):
        return v[1:-1].replace("''", "'")
    return v

def first_heading(body):
    # exclude fenced/inline code so a `# comment` inside a code block is not read as a heading
    prose = "".join(seg for is_code, seg in _split_code(body) if not is_code)
    m = re.search(r"^#{1,6}\s+(.+)$", prose, re.M)
    return m.group(1).strip() if m else None

def first_sentence(body):
    txt = re.sub(r"^#.*$", "", body, flags=re.M).strip()
    txt = re.sub(r"\s+", " ", txt)
    return (txt[:110].rstrip() + "...") if len(txt) > 110 else txt

_CURATED = {}   # slug -> title parsed from existing MEMORY.md (preserves hand curation)

def curated_titles(d):
    p = os.path.join(d, "MEMORY.md")
    if not os.path.exists(p):
        return {}
    txt = read_text(p)
    out = {}
    for title, slug in re.findall(r"\[([^\]]+)\]\(([A-Za-z0-9_./-]+?)\.md\)", txt):
        out[os.path.basename(slug)] = title.strip()
    return out

def derive_title(fm, slug, body):
    if fm.get("title"):
        return unquote(fm["title"])                # the concept file is the source of truth
    n = unquote(fm.get("name", ""))
    # a legacy human-readable `name:` is a title only when no real title: exists, otherwise
    # migrate would persist the stale name over the explicit title on every pass
    if n and n != slug and (" " in n or "-" in n) and not n.startswith(("reference_", "feedback_", "project_", "user_")):
        return n                                   # old name was a human title
    if slug in _CURATED:
        return _CURATED[slug]                      # else fall back to the generated MEMORY.md title
    h = first_heading(body)
    if h:
        return h
    return slug.split("_", 1)[-1].replace("_", " ")

def _split_flow(s):
    """Split an inline YAML flow-sequence body on the commas that are NOT inside a quoted
    scalar, so a quoted value containing a comma survives the round trip instead of being
    silently split in two."""
    out, cur, q, esc = [], "", None, False
    for ch in s:
        if esc:
            cur += ch; esc = False
        elif q and ch == "\\":
            cur += ch; esc = True
        elif q:
            cur += ch
            if ch == q:
                q = None
        elif ch in "\"'":
            cur += ch; q = ch
        elif ch == ",":
            out.append(cur); cur = ""
        else:
            cur += ch
    out.append(cur)
    return [x for x in (p.strip() for p in out) if x]

def _parse_tags(v):
    """Logical tag list from a parsed tags value: block-seq list, inline `[a, b]`
    string, or single bare scalar. Empty list for anything else."""
    if isinstance(v, list):
        return [unquote(str(x).strip()) for x in v if str(x).strip()]
    if isinstance(v, str):
        m = re.match(r"^\[(.*)\]$", v.strip())
        if m:
            return [unquote(x) for x in _split_flow(m.group(1))]
        if v.strip():
            return [unquote(v.strip())]
    return []

def infer_type(fm, slug):
    t = fm.get("type")
    if isinstance(t, str):
        t = unquote(t)                             # `type: "feedback"` is a declared type too
    if t in TYPES:
        return t
    pre = slug.split("_", 1)[0]
    return pre if pre in TYPES else "reference"

def load(d):
    """Return list of records with parsed fm/body and derived fields."""
    recs = []
    for p in mem_files(d):
        text = read_text(p)
        fm, raw, body = split_fm(text)
        fm = fm or {}
        recs.append(dict(path=p, slug=slug_of(p), text=text, fm=fm, raw=raw,
                         body=body, has_fm=raw is not None))
    return recs

# ---------------------------------------------------------------- links (code-aware)
# fenced blocks (delimiters anchored to line starts, so unbalanced ``` can't over-span)
# + single-line inline code spans
# tilde fences are CommonMark too: without them, rewrite_links treats a ~~~ block as prose
_CODE = re.compile(r"(?ms)^[ \t]*(```|~~~)[^\n]*\n.*?^[ \t]*\1[^\n]*$|`[^`\n]*`")
_LINK = re.compile(r"\[\[([^\]]*)\]\]")

def _split_code(body):
    """Yield (is_code, segment) so links inside code are never touched."""
    idx = 0
    for m in _CODE.finditer(body):
        if m.start() > idx:
            yield False, body[idx:m.start()]
        yield True, m.group(0)
        idx = m.end()
    if idx < len(body):
        yield False, body[idx:]

def links_in(body):
    """Wikilink texts that live OUTSIDE code spans."""
    out = []
    for is_code, seg in _split_code(body):
        if not is_code:
            out += [m.strip() for m in _LINK.findall(seg)]
    return out

# OKF-style markdown links to local concept files ([text](slug.md) / (/slug.md));
# remote URLs are not concept links and are skipped.
_MDLINK = re.compile(r"\[[^\]]*\]\(([^)\s#?]+\.md)\)")

def mdlinks_in(body):
    """Local .md targets of markdown links OUTSIDE code spans."""
    out = []
    for is_code, seg in _split_code(body):
        if not is_code:
            out += [t for t in _MDLINK.findall(seg) if "://" not in t]
    return out

def rewrite_links(body, transform):
    """Apply transform(link_text, whole_match)->str to every [[..]] outside code."""
    parts = []
    for is_code, seg in _split_code(body):
        if is_code:
            parts.append(seg)
        else:
            parts.append(_LINK.sub(lambda m: transform(m.group(1), m.group(0)), seg))
    return "".join(parts)

# ---------------------------------------------------------------- link resolver
def build_resolver(recs):
    slugs = {r["slug"] for r in recs}
    alias, ambiguous = {}, set()                   # any spelling -> canonical slug
    def add(k, s):
        if k in alias and alias[k] != s:
            ambiguous.add(k)                       # two files claim this spelling
        else:
            alias[k] = s
    for r in recs:
        add(r["slug"].lower(), r["slug"])
        add(r["slug"].replace("_", "-").lower(), r["slug"])
        for key in ("name", "title"):
            v = unquote(r["fm"].get(key, ""))
            if v and isinstance(v, str):        # a malformed list-valued key must not abort the whole run
                add(v.lower(), r["slug"])
                add(v.replace(" ", "_").lower(), r["slug"])
                add(v.replace(" ", "-").lower(), r["slug"])
    for k in ambiguous:                            # drop ambiguous aliases -> resolve() -> dangling
        alias.pop(k, None)                         # (exact slug match in resolve() still wins)
    return slugs, alias

def resolve(link, slugs, alias):
    """Return ('ok', slug) | ('fix', slug) | ('empty', None) | ('dangling', None)."""
    t = link.strip()
    if not t:
        return "empty", None
    if t in slugs:
        return "ok", t
    cand = alias.get(t.lower()) or alias.get(t.replace("-", "_").lower()) \
        or alias.get(t.replace(" ", "_").lower())
    if cand:
        return ("ok", cand) if cand == t else ("fix", cand)
    return "dangling", None

# ---------------------------------------------------------------- MEMORY.md / index.md parse
def index_slugs(d, name="MEMORY.md"):
    p = os.path.join(d, name)
    if not os.path.exists(p):
        return set(), ""
    txt = read_text(p)
    # anchor to a real markdown link, as curated_titles does: a bare "(CLAUDE.md)" inside a
    # rendered description is prose, and harvesting it invents a ghost entry that no heal
    # can ever clear (there is no such fact to index)
    found = set(re.findall(r"\[[^\]]*\]\(([A-Za-z0-9_./-]+?)\.md\)", txt))
    # exclude reserved-file self-links so they never read as concept entries
    return {os.path.basename(x) for x in found} - {"MEMORY", "index", "log"}, txt

# ---------------------------------------------------------------- lint
def cmd_lint(d, args):
    recs = load(d)
    slugs, alias = build_resolver(recs)
    issues = []
    nested = miss_type = miss_updated = miss_desc = no_fm = complex_fm = undecodable = 0
    stale_updated = 0
    for r in recs:
        if not decodes_utf8(r["path"]):
            # migrate now refuses to rewrite these (it would write U+FFFD over the real
            # bytes), so they are stuck until a human re-encodes the file: gate on it
            undecodable += 1; issues.append(("undecodable-utf8", r["slug"], ""))
        if not r["has_fm"]:
            no_fm += 1; issues.append(("no-frontmatter", r["slug"], ""))
            continue
        if not fm_simple(r["raw"]):
            complex_fm += 1                        # multi-line YAML: migrate leaves it untouched
        # the nested-dialect signal is the `metadata:` BLOCK, not the word: a raw substring
        # test also fires on a title/description/custom key that merely says "metadata",
        # which migrate cannot fix, so lint would report non-CLEAN forever
        if any(re.match(r"^metadata:\s*$", l) for l in r["raw"].splitlines()):
            nested += 1
        if unquote(r["fm"].get("type", "")) not in TYPES:   # same unquote as infer_type
            miss_type += 1; issues.append(("bad/missing-type", r["slug"], r["fm"].get("type", "")))
        if "updated" not in r["fm"]:
            miss_updated += 1; issues.append(("missing-updated", r["slug"], ""))
        else:
            # migrate seeds `updated:` but never bumps it, so a fact whose body was extended
            # weeks later keeps its original date and reads as fresher rot than it is.
            # Informational only (not gated): the body date may legitimately be a citation.
            # only dates in the PAST can evidence a past revision; a fact may legitimately
            # cite a future deadline or self-expiry date, which is not staleness
            today = datetime.date.today().isoformat()
            body_dates = [d for d in re.findall(r"\b(20\d\d-[01]\d-[0-3]\d)\b", r["body"])
                          if d <= today]
            if body_dates and max(body_dates) > unquote(r["fm"]["updated"]):
                stale_updated += 1
        if not r["fm"].get("description"):
            miss_desc += 1; issues.append(("no-description", r["slug"], ""))
        if r["fm"].get("name") and r["fm"]["name"] != r["slug"]:
            issues.append(("name!=slug", r["slug"], r["fm"]["name"]))

    empty = dangling = fixable = mdlink_dangling = 0
    inbound = set()                                # slugs with at least one inbound link
    for r in recs:
        for lk in links_in(r["body"]):
            kind, tgt = resolve(lk, slugs, alias)
            if kind == "empty":
                empty += 1; issues.append(("empty-link", r["slug"], ""))
            elif kind == "dangling":
                dangling += 1; issues.append(("dangling-link", r["slug"], f"[[{lk}]]"))
            elif kind == "fix":
                fixable += 1; issues.append(("link-needs-fix", r["slug"], f"[[{lk}]] -> [[{tgt}]]"))
            if tgt and tgt != r["slug"]:
                inbound.add(tgt)
        # OKF-style markdown links (section 5): a link to a top-level concept is an inbound
        # edge; a link to a file that exists anywhere in the bundle (e.g. a references/ subdir
        # citation per section 8) is fine; only a link whose target is neither a concept nor an
        # on-disk file is dangling. Reserved/sidecar targets are never flagged.
        for tgt_path in mdlinks_in(r["body"]):
            tslug = os.path.basename(tgt_path)[:-3]
            if tslug in slugs:
                if tslug != r["slug"]:
                    inbound.add(tslug)
            elif os.path.exists(os.path.join(d, tgt_path.lstrip("/"))):
                pass                               # real file in a subdirectory (OKF citation etc.)
            elif tslug not in ("MEMORY", "index", "log") and not tslug.startswith("_"):
                mdlink_dangling += 1
                issues.append(("dangling-mdlink", r["slug"], f"({tgt_path})"))
    # Graph hygiene: reference pages with no inbound links (informational).
    # Scoped to `reference` - feedback/user/project facts are leaves by design and never
    # accrue inbound wikilinks, so counting them would drown the signal.
    ref_slugs = {r["slug"] for r in recs if infer_type(r["fm"], r["slug"]) == "reference"}
    isolated = sorted(ref_slugs - inbound)

    # OKF reserved files: index.md must exist and declare okf_version IN ITS FRONTMATTER
    # (heal/index fixes); log.md, when present, must use the date-grouped dialect.
    okf_index_bad = legacy_log = 0
    ip = os.path.join(d, "index.md")
    _, iraw, _ = split_fm(read_text(ip)) if os.path.exists(ip) else (None, None, None)
    if iraw is None or "okf_version" not in iraw:
        okf_index_bad = 1
        issues.append(("okf-index", "index.md", "missing or lacks okf_version frontmatter -> kb.py index --apply"))
    elif {s[:-3] if s.endswith(".md") else s for s in index_slugs(d, "index.md")[0]} != {r["slug"] for r in recs}:
        okf_index_bad = 1                          # index.md drifted from the concept set (stale)
        issues.append(("okf-index", "index.md", "stale (concept set changed) -> kb.py index --apply"))
    lp = os.path.join(d, "log.md")
    if os.path.exists(lp) and _has_legacy_lines(read_text(lp)) and not _has_date_groups(read_text(lp)):
        legacy_log = 1
        issues.append(("legacy-log", "log.md", "flat dialect -> normalised by heal or any kb.py log write"))

    # OKF section 9 rule 2 for `_`-prefixed sidecars: heal keeps them out of the concept
    # graph but they are non-reserved .md files that MUST carry a non-empty TOP-LEVEL type
    # (checked raw, since a nested `metadata: type` satisfies split_fm's flatten but not a
    # generic OKF/YAML consumer). A plain-prose sidecar with no frontmatter is allowed.
    sidecar_bad = 0
    for sp in sidecar_files(d):
        _, sraw, _ = split_fm(read_text(sp))
        if sraw is not None and _top_level_type(sraw) is None:
            sidecar_bad += 1
            issues.append(("sidecar-frontmatter", os.path.basename(sp), "needs top-level type -> heal re-flattens"))

    raw_idx, _ = index_slugs(d)
    idx = {s[:-3] if s.endswith(".md") else s for s in raw_idx}
    have = {r["slug"] for r in recs}
    orphans = sorted(have - idx)
    ghosts = sorted(idx - have)

    print(f"KB: {d}")
    print(f"files={len(recs)}  frontmatter-dialect: nested={nested} needs-normalise")
    print(f"missing type={miss_type}  missing updated={miss_updated}  "
          f"missing description={miss_desc}  no-frontmatter={no_fm}"
          + (f"  multi-line-fm(untouched)={complex_fm}" if complex_fm else "")
          + (f"  UNDECODABLE-utf8(untouched)={undecodable}" if undecodable else "")
          + (f"  body-newer-than-updated={stale_updated}" if stale_updated else ""))
    print(f"links: empty={empty}  dangling(manual)={dangling}  auto-fixable={fixable}  dangling-mdlink={mdlink_dangling}")
    print(f"index MEMORY.md: orphans(file not indexed)={len(orphans)}  ghosts(indexed,no file)={len(ghosts)}")
    print(f"okf: index.md-bad={okf_index_bad}  legacy-log={legacy_log}  sidecar-frontmatter={sidecar_bad}")
    if isolated:                                    # informational (graph hygiene), not an issue
        shown = ", ".join(isolated[:12]) + (f" (+{len(isolated)-12} more)" if len(isolated) > 12 else "")
        print(f"graph: isolated(no inbound links)={len(isolated)}  [info]  {shown}")
    if orphans:
        print("  orphans:", ", ".join(orphans))
    if ghosts:
        print("  ghosts:", ", ".join(ghosts))
    print()
    # no-description / missing-updated are LISTED but not gated: OKF keeps both optional,
    # and migrate seeds them, so a survivor means migrate skipped the file - worth a human's
    # eyes, not a hard failure. undecodable-utf8 IS gated (see the counter).
    show = [i for i in issues if i[0] in ("dangling-link", "no-frontmatter", "bad/missing-type",
                                          "empty-link", "dangling-mdlink", "okf-index", "legacy-log",
                                          "sidecar-frontmatter", "undecodable-utf8",
                                          "no-description", "missing-updated")]
    if show:
        print("action items:")
        for kind, slug, extra in show:
            print(f"  [{kind}] {slug} {extra}")
    total = (miss_type + no_fm + empty + dangling + fixable + len(orphans) + len(ghosts)
             + nested + mdlink_dangling + okf_index_bad + legacy_log + sidecar_bad
             + undecodable)
    print(f"\n{'CLEAN' if total == 0 else str(total) + ' issues -> run: kb.py migrate --apply && kb.py index --apply'}")
    return 0 if total == 0 else 1

# ---------------------------------------------------------------- frontmatter render
# tokens YAML would coerce to non-string (bool/null/number) if left unquoted
_YAML_RESERVED = re.compile(
    r"^(?:true|false|yes|no|on|off|null|none|~"
    r"|[-+]?\d+|[-+]?\d*\.\d+(?:[eE][-+]?\d+)?|[-+]?\.inf|\.nan)$", re.I)

def _needs_quote(v):
    if v == "":
        return True
    if v[0] in " \"'`[]{}#&*!|>@%?,:-":
        return True
    if v[-1] in " :":                       # trailing space OR trailing colon (invalid bare YAML)
        return True
    if ": " in v or " #" in v or "\t" in v or "\n" in v:
        return True
    if _YAML_RESERVED.match(v):             # would parse as bool/null/number, not string
        return True
    return False

def _needs_quote_flow(v):
    """Flow context (an inline `[a, b]` sequence) needs quoting for everything block
    context needs PLUS the flow indicators: an unquoted `,` would be re-read as a list
    separator and silently split one value into two, and `[]{}` would produce YAML that
    no longer parses at all."""
    return _needs_quote(v) or any(c in v for c in ",[]{}")

def _quote(v):
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'

def render_scalar(v):
    # v is a LOGICAL (decoded) value. Always encode canonically so that
    # unquote(render_scalar(v)) == v for EVERY v (no verbatim-preserve heuristic,
    # which could drop quote chars that are part of the value's content).
    return _quote(v) if _needs_quote(v) else v

def render_scalar_flow(v):
    # same contract as render_scalar, for values emitted inside an inline [a, b] list:
    # unquote(_split_flow(...)) must round-trip every v, commas included
    return _quote(v) if _needs_quote_flow(v) else v

def _emit(out, k, v):
    if isinstance(v, list):
        out.append(f"{k}: [{', '.join(render_scalar_flow(x) for x in v)}]")
    else:
        out.append(f"{k}: {render_scalar(v)}")

def render_fm(fm):
    out = ["---"]
    for k in FM_ORDER:                       # canonical keys, fixed order
        if fm.get(k):
            _emit(out, k, fm[k])
    for k, v in fm.items():                  # preserve any hand-added custom keys
        if k not in FM_ORDER and v:
            _emit(out, k, v)
    out.append("---")
    return "\n".join(out)

# ---------------------------------------------------------------- migrate
def cmd_migrate(d, args):
    global _CURATED
    _CURATED = curated_titles(d)
    recs = load(d)
    slugs, alias = build_resolver(recs)
    changed = skipped = 0
    for r in recs:
        if not decodes_utf8(r["path"]):
            skipped += 1                            # undecodable bytes -> never rewrite (no loss)
            continue
        if r["has_fm"] and not fm_simple(r["raw"]):
            skipped += 1                            # multi-line/block YAML -> never rewrite (no loss)
            continue
        fm = dict(r["fm"])
        body = r["body"]
        new = {}
        new["name"] = r["slug"]
        new["title"] = derive_title(fm, r["slug"], body)
        new["description"] = unquote(fm.get("description", "")) or first_sentence(body)
        new["type"] = infer_type(fm, r["slug"])
        tags = _parse_tags(fm.get("tags"))          # tags are yours: hand-set values survive
        if tags:
            new["tags"] = tags
        new["updated"] = unquote(fm.get("updated", "")) or mtime_date(r["path"])
        if fm.get("originSessionId"):
            new["originSessionId"] = unquote(fm["originSessionId"])
        for k, v in fm.items():                     # carry forward hand-added custom keys
            if k not in FM_ORDER and k not in _DROP_KEYS and v:
                new[k] = unquote(v) if isinstance(v, str) else v

        def repl(link, whole):
            kind, tgt = resolve(link, slugs, alias)
            if kind == "fix":
                return f"[[{tgt}]]"
            if kind == "empty":
                return ""
            return whole
        new_body = rewrite_links(body, repl).rstrip() + "\n"
        newtext = render_fm(new) + "\n\n" + new_body.lstrip("\n")
        if newtext != r["text"]:
            changed += 1
            if args.apply:
                write_atomic(r["path"], newtext)
            else:
                print(f"  would rewrite {r['slug']}")
    tail = f"  ({skipped} skipped: multi-line frontmatter, left untouched)" if skipped else ""
    print(f"{'rewrote' if args.apply else 'would rewrite'} {changed}/{len(recs)} files{tail}")
    if not args.apply:
        print("dry-run. add --apply to write.")
    return 0

# ---------------------------------------------------------------- index
def clean_desc(s, n=90):
    if not isinstance(s, str):               # a malformed list-valued description must not crash index
        s = ""
    s = re.sub(r"\s+", " ", unquote(s.strip())).strip()
    return (s[:n].rstrip() + "...") if len(s) > n else s

# MEMORY.md is dumped verbatim into the Claude Code session context, which truncates a
# very large file (~24KB observed) AND caps it at ~200 lines; keep the mirror under both
# with margin. index.md is the OKF-canonical index and carries NO such budgets, so it
# always uses the full one-per-line format with full descriptions.
MEMORY_BYTE_BUDGET = 22 * 1024
# The loader truncates around 200 lines; 155 keeps a wide margin and lets the
# higher-fidelity one-per-line tier hold. The grouped tiers are the fallback as the KB grows.
MEMORY_LINE_BUDGET = 155
GROUP_LINE_WIDTH = 190         # grouped link lines wrap under the ~200-char index-entry guidance
INDEX_FULL_DESC = 200          # near-complete descriptions for the OKF-canonical index.md

def cmd_index(d, args):
    global _CURATED
    _CURATED = curated_titles(d)
    recs = load(d)
    def build(desc_n, mirror, gmode=0):
        def entry(r):
            title = derive_title(r["fm"], r["slug"], r["body"])
            return f"- [{title}]({r['slug']}.md) - {clean_desc(r['fm'].get('description') or first_sentence(r['body']), desc_n)}"
        blurb = ("> Index of this memory KB (OKF v0.1 bundle). Auto-generated by `kb.py index` "
                 "(edit facts in the files, not here). One fact per file; `[[slug]]` wikilinks "
                 "form the concept graph; history in `log.md`"
                 + ("; schema in `_SCHEMA.md`" if os.path.exists(os.path.join(d, "_SCHEMA.md")) else "")
                 + (". `MEMORY.md` is a length-capped mirror of this index for the Claude Code "
                    "session loader (harness sidecar, not an OKF bundle file)."
                    if not mirror else
                    ". This is the session-loader mirror of `index.md` (the OKF-canonical, "
                    "full-description index); it is a harness sidecar, not an OKF bundle file."))
        lines = [f"# {kb_title(d)} memory KB", "", blurb, ""]
        def section(title, rows):
            if not rows:
                return
            lines.append(f"## {title}")
            for r in sorted(rows, key=lambda r: r["slug"]):
                lines.append(entry(r))
            lines.append("")
        def grouped_section(title, rows):
            # mirror line-budget fallback: comma-separated title links, several per
            # wrapped line, no descriptions and no blank separator lines. Applied to
            # the reference section at gmode 1, and to feedback/project too at gmode 2.
            if not rows:
                return
            lines.append(f"## {title}")
            cur = ""
            for r in sorted(rows, key=lambda r: r["slug"]):
                lk = f"[{derive_title(r['fm'], r['slug'], r['body'])}]({r['slug']}.md)"
                cand = f"{cur}, {lk}" if cur else lk
                if cur and len(cand) > GROUP_LINE_WIDTH:
                    lines.append(cur)
                    cur = lk
                else:
                    cur = cand
            if cur:
                lines.append(cur)
        ref_section = grouped_section if gmode >= 1 else section
        # gmode 2 is the last-resort tier: feedback/project give up their per-fact
        # description hooks as well, because a mirror over the loader budget is
        # truncated at the tail, which silently drops whole facts - strictly worse
        # than losing hooks. User stays one-per-line: a handful of entries, and the
        # highest-value hooks in the file.
        core_section = grouped_section if gmode >= 2 else section
        byt = {t: [r for r in recs if infer_type(r["fm"], r["slug"]) == t] for t in TYPES}
        section("User", byt["user"])
        core_section("Feedback", byt["feedback"])
        core_section("Projects", byt["project"])
        ref_section("Reference", byt["reference"])
        return "\n".join(lines).rstrip() + "\n"
    # index.md (OKF-canonical): full descriptions, no budget.
    idx_body = build(INDEX_FULL_DESC, mirror=False)
    # MEMORY.md (loader mirror): shrink descriptions stepwise to fit the loader byte AND
    # line budgets; if no one-per-line tier fits, fall back to the grouped format
    # (comma-joined links, no descriptions) for references, then for feedback/projects
    # too, shrinking descriptions again within each tier.
    warn = ""
    for gmode, desc_n in [(g, n) for g in (0, 1, 2) for n in (120, 90, 60, 42, 28, 18)]:
        mem = build(desc_n, mirror=True, gmode=gmode)
        if len(mem.encode("utf-8")) <= MEMORY_BYTE_BUDGET and mem.count("\n") <= MEMORY_LINE_BUDGET:
            break
    else:
        warn = (f"  WARNING: MEMORY.md is {len(mem.encode('utf-8'))}B / {mem.count(chr(10))} lines "
                f"(budget {MEMORY_BYTE_BUDGET}B / {MEMORY_LINE_BUDGET} lines) even fully grouped at "
                f"the shortest descriptions; the session loader may truncate the tail. "
                f"Consider splitting/merging facts.")
    p = os.path.join(d, "MEMORY.md")
    if args.apply:
        write_atomic(p, mem)
        # index.md is the OKF-canonical index; its bundle-root frontmatter is the one place
        # the spec permits an okf_version declaration (section 11, the only index frontmatter
        # allowed). MEMORY.md is the length-capped loader mirror (harness sidecar).
        write_atomic(os.path.join(d, "index.md"), '---\nokf_version: "0.1"\n---\n\n' + idx_body)
        print(f"wrote {p} + index.md ({len(recs)} entries, "
              f"mirror {('flat', 'grouped-refs', 'grouped-all')[gmode]} "
              f"{mem.count(chr(10))} lines){warn}")
    else:
        print(idx_body[:1400] + "\n...\n(dry-run; --apply to write MEMORY.md + index.md)" + warn)
    return 0

# ---------------------------------------------------------------- query
def cmd_query(d, args):
    terms = [t.lower() for t in args.terms]
    recs = load(d)
    if args.type:
        recs = [r for r in recs if infer_type(r["fm"], r["slug"]) == args.type]
    if args.tag:
        want = args.tag.lower()
        recs = [r for r in recs
                if want in [t.lower() for t in _parse_tags(r["fm"].get("tags"))]]
        if not terms:                       # --tag alone: list everything carrying that tag
            for r in sorted(recs, key=lambda r: r["slug"]):
                print(f"   -  {r['slug']}.md  ({r['fm'].get('type','?')})  "
                      f"{derive_title(r['fm'], r['slug'], r['body'])}")
            if not recs:
                print(f"no files tagged {want}")
            return 0
    if not terms:
        print("give search terms or --tag <tag>")
        return 0
    # body matches are word-bounded so a short term does not score on unrelated words
    # (e.g. "red" must not match "reddish"/"shredded"); the curated hay (slug,
    # title, description) keeps flexible substring matching so a prefix still hits the
    # full word and drives recall.
    wc = [re.compile(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])") for t in terms]
    scored = []
    for r in recs:
        hay = (r["slug"] + " " + unquote(str(r["fm"].get("title", ""))) + " "
               + unquote(str(r["fm"].get("description", "")))).lower()
        body = r["body"].lower()
        score = sum(5 * hay.count(t) + len(rx.findall(body)) for t, rx in zip(terms, wc))
        if score:
            scored.append((score, r))
    scored.sort(key=lambda x: -x[0])
    for score, r in scored[:args.n]:
        print(f"{score:4d}  {r['slug']}.md  ({r['fm'].get('type','?')})  "
              f"{derive_title(r['fm'], r['slug'], r['body'])}")
    if not scored:
        print("no matches")
    return 0

# ---------------------------------------------------------------- stats
def cmd_stats(d, args):
    from collections import Counter
    recs = load(d)
    c = Counter(infer_type(r["fm"], r["slug"]) for r in recs)
    dated = sorted((r["fm"].get("updated") or mtime_date(r["path"]), r["slug"]) for r in recs)
    print(f"KB: {d}\nfiles: {len(recs)}")
    print("by type:", dict(c))
    if dated:
        print("oldest:", ", ".join(f"{dt} {s}" for dt, s in dated[:5]))
        print("newest:", ", ".join(f"{dt} {s}" for dt, s in dated[-3:]))
    return 0

# ---------------------------------------------------------------- log (OKF spec section 7)
# log.md is an OKF reserved file: a flat list of date-grouped entries, newest first, with
# ISO 8601 `## YYYY-MM-DD` date headings and prose entries led by a bold event word.
# Appends are SURGICAL (insert one line; never reparse or re-render existing content), so
# hand-written prose, continuation lines, sub-bullets, and annotated headings survive
# byte-for-byte. Only a purely-legacy file (flat `- DATE ...` lines, no headings) is
# converted, once, by _log_normalise.
_LOG_HEADER = ("# KB log\n\nHistory of KB events (ingest / lint / migrate / audit), "
               "date-grouped, newest first (OKF `log.md`).\n")
_LOG_LEGACY = re.compile(r"^-\s+(\d{4}-\d{2}-\d{2})\s+(.*)$")   # flat: `- DATE  rest...`
_LOG_HEADING = re.compile(r"^##\s+\d{4}-\d{2}-\d{2}\b")         # `## DATE` (trailing text ok)

def _log_entry(event, slug, note):
    slug = slug if slug and slug != "*" else "*"
    return f"- **{event.capitalize()}** {slug}" + (f": {note}" if note else "")

def _has_legacy_lines(t):
    return bool(re.search(r"^-\s+\d{4}-\d{2}-\d{2}\s", t, re.M))

def _has_date_groups(t):
    return bool(re.search(r"^##\s+\d{4}-\d{2}-\d{2}", t, re.M))

def _log_insert(text, today, entry):
    """Return `text` with `entry` inserted as the newest line under a `## today` heading,
    creating that day group at the top of the group list if absent. Purely additive: no
    existing line is parsed, moved, or dropped."""
    lines = text.split("\n")
    for i, ln in enumerate(lines):                 # existing today group -> insert right after its heading
        if ln.startswith("## ") and _LOG_HEADING.match(ln) and ln[3:].strip().startswith(today):
            j = i + 1
            if j < len(lines) and not lines[j].strip():
                j += 1                             # keep the blank line after the heading
            lines.insert(j, entry)
            return "\n".join(lines)
    for i, ln in enumerate(lines):                 # no today group -> new group before the first heading
        if _LOG_HEADING.match(ln):
            lines[i:i] = [f"## {today}", "", entry, ""]
            return "\n".join(lines)
    body = text.rstrip("\n") or _LOG_HEADER.rstrip("\n")   # no groups yet -> append after preamble/header
    return body + f"\n\n## {today}\n\n{entry}\n"

def _log_normalise(d):
    """One-shot convert a purely-legacy log.md (flat `- DATE ...` lines, oldest-first, no
    date headings) into the OKF date-grouped form. No-op when the log is absent, already
    grouped, or empty, so heal never churns a conformant/partly-hand-edited log."""
    p = os.path.join(d, "log.md")
    if not os.path.exists(p):
        return
    t = read_text(p)
    if not _has_legacy_lines(t) or _has_date_groups(t):
        return                                     # nothing to convert, or don't touch a grouped file
    # Purity guard: only convert a PURELY legacy file. Any non-legacy line after the
    # first legacy entry (sub-bullet, continuation prose) would be dropped by the
    # rebuild, so leave such a file byte-untouched (the no-loss promise above).
    lines = t.splitlines()
    first_legacy = next(i for i, ln in enumerate(lines) if _LOG_LEGACY.match(ln))
    if any(ln.strip() and not _LOG_LEGACY.match(ln) for ln in lines[first_legacy:]):
        return
    groups, order = {}, []
    for line in t.splitlines():
        m = _LOG_LEGACY.match(line)
        if not m:
            continue                               # pre-entry header/preamble prose -> regenerated
        dt, rest = m.group(1), m.group(2).strip()
        parts = rest.split(None, 2)                # `event  slug  note` (note optional/multi-word)
        event = parts[0] if parts else "update"
        slug = parts[1] if len(parts) > 1 else "*"
        note = parts[2] if len(parts) > 2 else ""
        if dt not in groups:
            groups[dt] = []; order.append(dt)
        groups[dt].append(_log_entry(event, slug, note))
    out = [_LOG_HEADER]
    for dt in sorted(groups, reverse=True):        # date groups newest-first (section 7)
        out.append(f"## {dt}\n")
        out.append("\n".join(reversed(groups[dt])) + "\n")   # legacy chronological -> newest-first
    write_atomic(p, "\n".join(out))

def cmd_log(d, args):
    p = os.path.join(d, "log.md")
    _log_normalise(d)                              # convert a legacy file before appending to it
    text = read_text(p) if os.path.exists(p) else _LOG_HEADER
    today = datetime.date.today().isoformat()
    entry = _log_entry(args.event, args.slug, args.note)
    write_atomic(p, _log_insert(text, today, entry))   # atomic: a crash never truncates the log
    print("logged:", entry)
    return 0

# ---------------------------------------------------------------- heal (hook entry)
def auto_dir():
    """Memory dir for the current project, mirroring the harness's cwd->key mapping
    (every non-alphanumeric character replaced by '-'). None if it can't be determined."""
    cwd = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    cwd = cwd.rstrip("/")
    if not cwd:
        return None
    key = re.sub(r"[^a-zA-Z0-9]", "-", cwd)    # mirror the harness project-key sanitiser exactly
    return os.path.expanduser(f"~/.claude/projects/{key}/memory")

def resolve_dir(explicit):
    """Which KB to operate on: an explicit `--dir` wins, then $KB_DIR, then the memory
    dir of the current project. None when none of the three can be determined."""
    if explicit:
        return os.path.expanduser(explicit)
    env = os.environ.get(ENV_DIR_VAR)
    if env:
        return os.path.expanduser(env)
    return auto_dir()

class _Apply:
    apply = True

def cmd_heal(d, args):
    """Silent-friendly migrate+index of a KB. Targets an explicit `--dir`/$KB_DIR when
    given, else the current project (auto_dir), so a global SessionStart hook
    (`kb.py heal`, no --dir) heals whatever project it fires in. No-op (exit 0) when the
    target has no memory dir."""
    target = d or auto_dir()
    if not target or not os.path.isdir(target):
        # Say so. A SessionStart hook discards stdout, so this costs it nothing, but a
        # human or agent running `kb.py heal` by hand from the WRONG cwd would otherwise
        # get exit 0 and no output from a complete no-op, and believe the KB was
        # normalised. heal never guesses a different KB: healing one project's KB from
        # another project is worse than nothing.
        print(f"heal: no memory dir for this project ({target or 'undetermined'}); "
              f"nothing to do - pass --dir to target a specific KB")
        return 0
    files = mem_files(target)
    n = len(files)
    if n == 0 or n > 5000:              # no KB, or too large to normalise on the session-start path
        return 0
    # Byte cap too: heal regex-processes every body several times; a giant .md would
    # blow the 30s SessionStart hook timeout on EVERY start. getsize = stat, no reads.
    if sum(os.path.getsize(f) for f in files) > 50 * 1024 * 1024:
        return 0
    a = _Apply()
    _log_normalise(target)          # OKF section 7: legacy flat log -> date-grouped
    for sp in sidecar_files(target):   # OKF section 9: undo harness re-nesting of `_` sidecars
        _normalise_sidecar(sp)
    cmd_migrate(target, a)
    cmd_index(target, a)
    cmd_migrate(target, a)          # settle titles after the index regenerated
    return 0

# ---------------------------------------------------------------- cli
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=None,
                    help=f"memory dir to operate on (default: ${ENV_DIR_VAR}, "
                         f"else this project's ~/.claude/projects/<key>/memory)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lint")
    m = sub.add_parser("migrate"); m.add_argument("--apply", action="store_true")
    i = sub.add_parser("index"); i.add_argument("--apply", action="store_true")
    q = sub.add_parser("query")
    q.add_argument("terms", nargs="*"); q.add_argument("-n", type=int, default=12)
    q.add_argument("--tag", default=None); q.add_argument("--type", default=None, choices=TYPES)
    sub.add_parser("stats")
    lg = sub.add_parser("log")
    lg.add_argument("event"); lg.add_argument("slug"); lg.add_argument("note", nargs="?", default="")
    sub.add_parser("heal")
    a = ap.parse_args()
    d = resolve_dir(a.dir)
    # heal has its own friendly no-op for a missing dir (it runs unattended from a hook);
    # every other subcommand should fail loudly rather than report on an empty directory.
    if a.cmd != "heal" and not (d and os.path.isdir(d)):
        print(f"kb.py: no memory dir at {d or '(could not determine one)'}\n"
              f"       pass --dir <memory-dir> or set {ENV_DIR_VAR}=<memory-dir>",
              file=sys.stderr)
        sys.exit(2)
    fn = {"lint": cmd_lint, "migrate": cmd_migrate, "index": cmd_index,
          "query": cmd_query, "stats": cmd_stats, "log": cmd_log, "heal": cmd_heal}[a.cmd]
    sys.exit(fn(d, a))

if __name__ == "__main__":
    main()
