#!/usr/bin/env python3
"""harness-worker: prompt-level harness for Claude Code, Cursor, Kiro (and any AGENTS.md-aware tool).

Runs entirely locally (zero model tokens) and injects only what the model needs:
  session  -> compact project map, once per session (re-emitted after compaction)
  prompt   -> per-prompt: files relevant to the prompt, project delta since the
              last turn, and a clarify-first directive when the prompt is ambiguous
  sync     -> writes the same protocol + map into AGENTS.md for other tools
  install  -> registers the hooks with a tool: claude | cursor | kiro (uninstall removes them)
  map      -> prints the project map (debugging)
  docs     -> finds documentation gaps and fills them: one part per module, large
              modules split further, only stale parts rewritten (--check = report only)
  remember -> stores a project decision; alias -> maps a user term to code names
  memory   -> lists project memory (--prune drops stale entries); forget <id>
  stop     -> after each turn: absorbs the turn's edits, records a handoff for the
              next session, refreshes stale doc parts
  brief    -> what one role (planner, implementer, reviewer, doc-writer, or your own)
              needs to know before it starts; lane -> which files a role may edit
  guard    -> hook on file edits: keeps an agent with a role inside its lane
  substart -> hook on agent start: adds the role's brief to the new agent's context
  stats    -> local usage report; config -> per-project settings (strict, threshold…)
  check    -> verdict for one prompt against the current project (exit 1 = clarify)
  prove    -> runs the right/wrong example prompts in examples/cases.json

Stdlib only. Python 3.9+.
"""
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import time

CLI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "harness")
STATE_DIR = os.path.expanduser(os.environ.get("HARNESS_STATE_DIR", "~/.claude/harness-worker"))
MAX_FILES = 4000          # index cap
MAP_BUDGET = 1800         # chars for the session map (~450 tokens)
PROMPT_BUDGET = 700       # chars for a per-prompt injection (~175 tokens)
TOP_K = 6                 # relevant files per prompt
DOCS_DIR = "docs/harness" # generated documentation parts live here
PART_MAX_FILES = 40       # a module with more files is split by sub-directory
PART_BUDGET = 6000        # chars per part (~1500 tokens) — larger parts are paged
MEM_FILE = ".harness/memory.jsonl"  # project memory, lives in the repo
MEM_MAX = 200             # entries kept; oldest dropped first
MEM_INJECT = 2            # decisions injected per prompt, each clipped to 160 chars
GEN_START, GEN_END = "<!-- harness:gen:start -->", "<!-- harness:gen:end -->"

SKIP_DIRS = {".git", "node_modules", "dist", "build", "target", ".next", ".venv", "venv",
             "__pycache__", ".idea", ".vscode", "vendor", "coverage", ".gradle", "Pods",
             ".turbo", ".cache", "out", ".terraform"}
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".gz", ".jar", ".woff",
              ".woff2", ".ttf", ".otf", ".mp4", ".mov", ".lock", ".min.js", ".map", ".svg", ".bin",
              ".wav", ".mp3", ".m4a", ".ogg", ".aac", ".caf", ".aiff", ".flac", ".webp", ".heic",
              ".bmp", ".tiff", ".psd", ".icns", ".car", ".tar", ".7z", ".dylib", ".so", ".a",
              ".class", ".pyc", ".o", ".wasm", ".sqlite", ".db", ".keystore", ".p12"}
MANIFESTS = {
    "package.json": "node", "pyproject.toml": "python", "requirements.txt": "python",
    "go.mod": "go", "Cargo.toml": "rust", "pom.xml": "java/maven", "build.gradle": "java/gradle",
    "build.gradle.kts": "kotlin/gradle", "Gemfile": "ruby", "composer.json": "php",
    "pubspec.yaml": "dart/flutter", "Package.swift": "swift", "Dockerfile": "docker",
    "docker-compose.yml": "compose", "Makefile": "make", "tsconfig.json": "typescript",
}

# --- ambiguity heuristics (TR + EN; other languages fall back to structural signals) ---
DEICTIC = re.compile(
    r"\b(bunu|şunu|sunu|onu|bunlar[ıi]?|şunlar[ıi]?|buna|şuna|buras[ıi]|şuras[ıi]|öyle|böyle|"
    r"aynısını|ayn[ıi]s[ıi]\w*|ayn[ıi] şey\w*|bu şey|o şey|same thing|it|this|that|these|those|them|there|the same|"
    r"the thing|stuff)\b", re.I)
VAGUE = re.compile(
    r"\b(düzelt\w*|iyileştir\w*|geliştir\w*|güzelleştir\w*|toparla\w*|hallet\w*|optimize\w*|"
    r"daha iyi|bir şeyler|bişey\w*|birşey\w*|yap\w* şunu|bak\w* bi\w*|fix|improve|enhance|"
    r"clean ?up|refactor|optimi[sz]e|make it (better|work|nice)|better|somehow|"
    r"something|etc|vs\.?|falan|filan|gibi bir şey)\b", re.I)
_ACK_WORD = (r"(evet|hay[ıi]r|tamam|ok(ay)?|olur|devam|et|edelim|yes|no|yep|y|n|go|ahead|"
             r"continue|proceed|please|l[uü]tfen|thanks?|te[sş]ekk[uü]rler|sa[gğ] ?ol|aynen|peki|"
             r"s[uü]per|g[uü]zel|great|nice|\d+)")
ACK = re.compile(r"^\s*(%s[\s,.!]*){1,4}$" % _ACK_WORD, re.I)
CRITERION = re.compile(
    r"(\d|\b(should|must|instead of|expect\w*|returns?|so that|olmal[ıi]\w*|d[oö]nmeli\w*|"
    r"yerine|gerekiyor|gerekir|\w+(mal[ıi]|meli)(d[ıi]r)?)\b)", re.I)
ANCHOR = re.compile(
    r"([\w./-]+\.\w{1,6}\b|[\w-]+/[\w./-]+|`[^`]+`|\b[a-z]+[A-Z]\w+|\b\w+_\w+\b|\b\w+\(\)|"
    r"#\d+|https?://\S+|\bline \d+|\bsatır \d+)")
STOP = set("""a an the and or of to in on for with is are be it this that as at by from we you i
bir ve veya ile için bu şu o da de mi mı mu mü ne nasıl gibi daha çok her en ama fakat olan olarak
ben sen biz siz var yok ki ya hem şey yap yapar yapalım olsun lütfen add make use do can should
ekle yaz göster bana bize""".split())
TR_FOLD = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def sh(args, cwd):
    try:
        return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return ""


def list_files(root):
    """Tracked + untracked-not-ignored files via git; os.walk fallback."""
    out = sh(["git", "ls-files", "-co", "--exclude-standard"], root)
    files = [f for f in out.splitlines() if f] if out else []
    if not files:
        for d, dirs, names in os.walk(root):
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            for n in names:
                files.append(os.path.relpath(os.path.join(d, n), root))
                if len(files) >= MAX_FILES:
                    break
            if len(files) >= MAX_FILES:
                break
    keep = []
    for f in files:
        parts = f.split("/")
        if any(p in SKIP_DIRS for p in parts[:-1]):
            continue
        if any(f.endswith(e) for e in BINARY_EXT) or f.startswith((DOCS_DIR + "/", ".harness/")):
            continue
        keep.append(f)
    return sorted(keep)[:MAX_FILES]


def fingerprint(root, files):
    """Cheap change detector: path + mtime + size of every indexed file."""
    h = hashlib.sha1()
    snap = {}
    for f in files:
        try:
            st = os.stat(os.path.join(root, f))
            snap[f] = [int(st.st_mtime), st.st_size]
        except OSError:
            continue
        h.update(("%s:%d:%d\n" % (f, snap[f][0], snap[f][1])).encode())
    return h.hexdigest()[:16], snap


def state_path(root, session):
    key = hashlib.sha1(root.encode()).hexdigest()[:12]
    os.makedirs(STATE_DIR, exist_ok=True)
    sid = re.sub(r"[^\w-]", "", session or "nosession")[:40]
    return os.path.join(STATE_DIR, "%s-%s.json" % (key, sid))


def load(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:
        return {}


def save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def prune_state(days=14):
    try:
        cutoff = time.time() - days * 86400
        for n in os.listdir(STATE_DIR):
            p = os.path.join(STATE_DIR, n)
            if n.endswith(".json") and os.path.getmtime(p) < cutoff:
                os.remove(p)
    except OSError:
        pass


def clip(text, budget):
    return text if len(text) <= budget else text[: budget - 14].rstrip() + "\n…(truncated)"


def layout(files, max_lines=16):
    """Directory summary that spends its lines where the files are: the largest
    directory is expanded one level at a time until the line budget is used."""
    def children(prefix, group):
        out = {}
        for f in group:
            rest = f[len(prefix):]
            key = prefix + rest.split("/")[0] + "/" if "/" in rest else (prefix or "./")
            out.setdefault(key, []).append(f)
        return out

    cur = children("", files)
    done = set()
    while len(cur) < max_lines:
        cands = [k for k in cur if k not in done and k != "./"
                 and len(cur[k]) > max(8, len(files) * 0.15)]
        if not cands:
            break
        k = max(cands, key=lambda x: len(cur[x]))
        done.add(k)
        kids = children(k, cur[k])
        if list(kids) == [k] or len(cur) - 1 + len(kids) > max_lines + 4:
            continue  # only loose files, or expanding would blow the budget
        del cur[k]
        cur.update(kids)
    return [(k, len(v)) for k, v in sorted(cur.items(), key=lambda kv: -len(kv[1]))]


def short(text, n):
    """Single-line clip for values that sit inside one injected line."""
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def build_map(root, files):
    """Compact, bounded description of the whole project."""
    name = os.path.basename(root.rstrip("/"))
    stack = sorted({MANIFESTS[os.path.basename(f)] for f in files
                    if os.path.basename(f) in MANIFESTS and f.count("/") <= 2})
    exts = {}
    for f in files:
        e = os.path.splitext(f)[1] or "(none)"
        exts[e] = exts.get(e, 0) + 1
    top_ext = ", ".join("%s×%d" % kv for kv in sorted(exts.items(), key=lambda kv: -kv[1])[:6])

    dir_lines = ["  %s (%d)" % kv for kv in layout(files)]

    key_files = [f for f in files if f.count("/") <= 1 and (
        os.path.basename(f) in MANIFESTS
        or re.match(r"(?i)(readme|claude|agents|contributing)\b", os.path.basename(f))
        or re.match(r"(?i)(main|index|app|server|cli)\.\w+$", os.path.basename(f)))][:12]

    lines = ["[harness-worker] PROJECT MAP — %s (%d files)" % (name, len(files))]
    if stack:
        lines.append("stack: " + ", ".join(stack))
    if top_ext:
        lines.append("types: " + top_ext)
    scripts = pkg_scripts(root)
    if scripts:
        lines.append("scripts: " + scripts)
    branch = sh(["git", "rev-parse", "--abbrev-ref", "HEAD"], root).strip()
    if branch:
        dirty = len([l for l in sh(["git", "status", "--porcelain"], root).splitlines() if l])
        lines.append("git: %s, %d uncommitted" % (branch, dirty))
    if key_files:
        lines.append("key: " + ", ".join(key_files))
    if dir_lines:
        lines.append("layout:")
        lines += dir_lines
    if not files:
        lines.append("(empty project — nothing indexed yet)")
    return clip("\n".join(lines), MAP_BUDGET)


def pkg_scripts(root):
    try:
        with open(os.path.join(root, "package.json")) as fh:
            s = json.load(fh).get("scripts", {})
        return ", ".join(list(s)[:8])
    except Exception:
        return ""


PROTOCOL = (
    "[harness-worker] PROTOCOL: (1) Reply in the language of the user's latest message. "
    "(2) Treat every request as a change to this whole project: before editing, check the "
    "project map and the 'relevant' files listed per prompt for existing code, conventions and "
    "side effects; reuse instead of duplicating. (3) If a request is ambiguous (unclear target, "
    "scope or success criterion) and the project does not settle it, ask before acting — at most "
    "3 short questions, each with concrete options derived from the project. If the project "
    "does settle it, state the assumption in one line and proceed. (4) Read narrowly: open only "
    "the files you need, prefer search over whole-file reads. (5) `harness` in later notes means "
    "the CLI at `%s`." % CLI
)


def fold(text):
    """Lower-case with Turkish letters folded to ASCII ('Hızlı Aç' -> 'hizli ac')."""
    return " ".join(text.translate(TR_FOLD).lower().split())


def tokens(text):
    words = re.findall(r"[A-Za-zÀ-ÿĞğİıŞş0-9_]{3,}", text)
    out = set()
    for w in words:
        for piece in re.findall(r"[A-Z]?[a-zà-ÿğış0-9]+|[A-Z]+(?![a-z])", w) + [w]:
            p = fold(piece)
            if len(p) >= 3 and p not in STOP:
                out.add(p)
    return out


def relevant(prompt, files, aliases=()):
    """Rank indexed paths by overlap with the prompt. Path-only: no file reads."""
    q = tokens(prompt)
    if not q:
        return []
    direct = []
    fileset = set(files)
    folded = fold(prompt)  # alias keys may be phrases, so match on text, not tokens
    for a in aliases:  # "faturadaki" starts with alias key "fatura" -> search "invoice" too
        if re.search(r"(?<!\w)" + re.escape(a["key"]), folded):
            for tgt in a["targets"]:
                if tgt in fileset:
                    direct.append(tgt)
                else:
                    q = q | tokens(tgt)
    explicit = {m.strip("`") for m in re.findall(r"[\w./-]+\.\w{1,6}\b", prompt)}
    scored = []
    for f in files:
        if f in explicit or os.path.basename(f) in explicit:
            continue  # user already named it; no need to spend tokens repeating it
        head, _, base = f.rpartition("/")
        bt, dt = path_tokens(base), path_tokens(head)
        score = 0
        for t in q:
            if any(same_word(t, x) for x in bt):
                score += 3
            elif any(same_word(t, x) for x in dt):
                score += 1
        if f in direct:
            score += 9
        if score >= 3:
            scored.append((-score, len(f), f))
    return [f for _, _, f in sorted(scored)[:3 if explicit else TOP_K]]


@functools.lru_cache(maxsize=None)
def path_tokens(part):
    return frozenset(tokens(part))


def same_word(a, b):
    """Equal, or one is a prefix of the other ('panelinde' ~ 'panel', 'export' ~
    'exporter'). Short words must match exactly, so 'son' never hits 'json'."""
    return a == b or (len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)))


def ambiguity(prompt, hits):
    """0..N score; >=3 means 'clarify first'. Returns (score, reasons)."""
    text = prompt.strip()
    words = re.findall(r"\w+", text)
    reasons = []
    score = 0
    anchors = ANCHOR.findall(text)
    if len(words) <= 4:
        score += 2
        reasons.append("very short")
    elif len(words) <= 9:
        score += 1
    d = DEICTIC.search(text)
    # In a long sentence 'that/it/there' is usually grammar, not a missing target.
    if d and not anchors and (len(words) <= 8 or len(re.findall(r"\w+", text[:d.start()])) < 2):
        score += 2
        reasons.append("refers to 'this/that' without naming a target")
    if VAGUE.search(text):
        score += 1
        reasons.append("goal verb has no measurable outcome")
    if not anchors and not hits:
        score += 1
        reasons.append("no file, symbol or module identified")
        if VAGUE.search(text) and not CRITERION.search(text):
            score += 1
            reasons.append("nothing ties it to the project or to a done-criterion")
    if anchors:
        score -= 2
    if len(words) >= 40:
        score -= 1
    return score, reasons


# ---------------------------------------------------------------- documentation
SYMBOL = re.compile(
    r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:(?:public|private|protected|internal|static|async|"
    r"abstract|final|open|data|sealed|pub)\s+)*(?:def|class|function|func|fn|interface|type|"
    r"struct|enum|trait|object|module)\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)", re.M)
EXPORTED = re.compile(r"^[ \t]*export\s+(?:const|let|var)\s+([A-Za-z_]\w*)", re.M)
README_RE = re.compile(r"(?i)^readme(\.\w+)?$")


PREAMBLE = re.compile(r"^\s*(import\b|from\b|use\b|package\b|#include|#!|require\b|['\"]use |"
                      r"<script|<\?|extern\b|mod\b|//\s*@|#\s*-\*-|$)")
LINE_C = re.compile(r"^\s*(?://+[/!]?|#+|--)\s?(.*)$")
BLOCKS = (("/*", "*/"), ('"' * 3, '"' * 3), ("'" * 3, "'" * 3))


def lead_comment(text, markdown=False):
    """The comment that opens a file (imports may precede it). A comment further
    down documents one field or function, not the file, so it is ignored."""
    lines = text.splitlines()[:40]
    if markdown:
        return next((l.lstrip("# ").strip()[:140] for l in lines if l.startswith("#")), "")
    out, i = [], 0
    while i < len(lines) and PREAMBLE.match(lines[i]):
        i += 1
    if i >= len(lines):
        return ""
    first = lines[i].strip()
    block = next(((o, c) for o, c in BLOCKS if first.startswith(o)), None)
    if block:
        body = first[len(block[0]):]
        while block[1] not in body and i + 1 < len(lines) and len(out) < 6:
            out.append(body)
            i += 1
            body = lines[i]
        out.append(body.split(block[1])[0])
    else:
        while i < len(lines) and LINE_C.match(lines[i]) and len(out) < 6:
            out.append(LINE_C.match(lines[i]).group(1))
            i += 1
    text = re.sub(r"\s+", " ", " ".join(x.strip().lstrip("*").strip() for x in out)).strip()
    if len(text) < 9 or text.lower().startswith(("copyright", "license", "spdx", "eslint", "@")):
        return ""
    sentence = re.split(r"(?<=[.!?])\s", text)[0]
    return sentence if len(sentence) <= 160 else sentence[:157].rsplit(" ", 1)[0] + "…"


def describe(root, f):
    """(summary, symbols) from the first 64KB of a file. No model involved."""
    try:
        with open(os.path.join(root, f), errors="ignore") as fh:
            text = fh.read(65536)
    except OSError:
        return "", []
    summary = lead_comment(text, f.endswith(".md"))
    seen = []
    for name in SYMBOL.findall(text) + EXPORTED.findall(text):
        if name not in seen and not name.startswith("_"):
            seen.append(name)
    return summary, seen[:10]


def plan_groups(files):
    """Split the repo into documentation groups: whole repo if small, else per
    directory, recursing while a directory holds more than PART_MAX_FILES files."""
    groups = {}

    def split(prefix, group, depth):
        if len(group) <= PART_MAX_FILES or depth > 5:
            groups[prefix or "overview"] = group
            return
        here, sub = [], {}
        for f in group:
            rest = f[len(prefix) + 1:] if prefix else f
            if "/" in rest:
                sub.setdefault(rest.split("/")[0], []).append(f)
            else:
                here.append(f)
        if not sub:  # flat directory: paging handles the size
            groups[prefix or "overview"] = group
            return
        if here:
            groups[prefix or "root"] = here
        for d in sorted(sub):
            split(prefix + "/" + d if prefix else d, sub[d], depth + 1)

    split("", files, 0)
    tiny = [g for g in groups if len(groups[g]) < 3]
    if len(tiny) > 1:  # one-file parts are noise; fold them into a single part
        groups["misc"] = sorted(f for g in tiny for f in groups.pop(g))
    return groups


def group_sig(root, group):
    h = hashlib.sha1()
    for f in group:
        try:
            h.update(("%s:%d\n" % (f, os.path.getsize(os.path.join(root, f)))).encode())
        except OSError:
            pass
    return h.hexdigest()[:16]


def manifest_path(root):
    return os.path.join(root, DOCS_DIR, ".manifest.json")


def doc_gaps(root, files):
    """Cheap (stat-only) gap report used by both the hook and `harness docs`."""
    man = load(manifest_path(root)).get("groups", {})
    groups = plan_groups(files)
    stale = [g for g in groups if man.get(g, {}).get("sig") != group_sig(root, groups[g])]
    return {
        "readme": not any(README_RE.match(f) for f in files if "/" not in f),
        "stale": stale, "groups": groups,
        "orphans": [g for g in man if g not in groups],
        "parts": sum(len(v.get("parts", {})) for v in man.values()),
    }


def render_pages(root, name, group):
    """Render a group into one or more pages, each within PART_BUDGET."""
    pages, cur, cur_files, size = [], [], [], 0
    for f in group:
        summary, symbols = describe(root, f)
        entry = "- `%s`%s" % (f, " — " + summary if summary else "")
        if symbols:
            entry += "\n  - symbols: " + ", ".join("`%s`" % x for x in symbols)
        if cur and (size + len(entry) > PART_BUDGET or len(cur_files) >= PART_MAX_FILES):
            pages.append((cur, cur_files))
            cur, cur_files, size = [], [], 0
        cur.append(entry)
        cur_files.append(f)
        size += len(entry) + 1
    if cur:
        pages.append((cur, cur_files))
    slug = re.sub(r"[^\w.-]+", "-", name).strip("-") or "root"
    out = {}
    for i, (entries, pfiles) in enumerate(pages):
        fname = "%s%s.md" % (slug, "-%d" % (i + 1) if len(pages) > 1 else "")
        title = "%s%s" % (name, " (part %d/%d)" % (i + 1, len(pages)) if len(pages) > 1 else "")
        body = "%s\n# %s\n\n%d files. Generated by harness-worker — edit only below the end marker.\n\n%s\n%s" % (
            GEN_START, title, len(pfiles), "\n".join(entries), GEN_END)
        out[fname] = (body, pfiles)
    return out


def write_part(path, body):
    """Replace the generated block; anything a human or model wrote after it stays."""
    tail = "\n\n## Notes\n\n_Why this module exists, invariants, gotchas. harness-worker never overwrites this section._\n"
    if os.path.exists(path):
        with open(path) as fh:
            cur = fh.read()
        if GEN_END in cur:
            tail = cur.split(GEN_END, 1)[1]
    with open(path, "w") as fh:
        fh.write(body + tail)


def has_notes(path):
    try:
        with open(path) as fh:
            tail = fh.read().split(GEN_END, 1)[-1]
    except OSError:
        return False
    return bool(re.sub(r"## Notes|_Why this module exists.*?_", "", tail, flags=re.S).strip())


def cmd_docs(root, check=False, quiet=False):
    say = (lambda *_: None) if quiet else print
    files = list_files(root)
    gaps = doc_gaps(root, files)
    todo = len(gaps["stale"]) + len(gaps["orphans"]) + (1 if gaps["readme"] else 0)
    if check or not todo:
        say("docs: %d groups, %d up to date, %d missing/stale%s%s" % (
            len(gaps["groups"]), len(gaps["groups"]) - len(gaps["stale"]), len(gaps["stale"]),
            ", README missing" if gaps["readme"] else "",
            (" — " + ", ".join(gaps["stale"][:8])) if gaps["stale"] else ""))
        return 1 if (check and todo) else 0

    ddir = os.path.join(root, DOCS_DIR)
    os.makedirs(ddir, exist_ok=True)
    man = load(manifest_path(root))
    mg = man.setdefault("groups", {})
    for g in gaps["orphans"] + gaps["stale"]:  # drop pages that will not be regenerated
        for old in mg.get(g, {}).get("parts", {}):
            op = os.path.join(ddir, old)
            keep = g in gaps["orphans"] and has_notes(op)
            if g in gaps["orphans"] and os.path.exists(op) and not keep:
                os.remove(op)
            if keep:
                say("kept %s/%s (module is gone but the file has notes)" % (DOCS_DIR, old))
        if g in gaps["orphans"]:
            mg.pop(g, None)
    for g in gaps["stale"]:
        pages = render_pages(root, g, gaps["groups"][g])
        for old in mg.get(g, {}).get("parts", {}):
            if old not in pages and not has_notes(os.path.join(ddir, old)):
                try:
                    os.remove(os.path.join(ddir, old))
                except OSError:
                    pass
        for fname, (body, _) in pages.items():
            write_part(os.path.join(ddir, fname), body)
        mg[g] = {"sig": group_sig(root, gaps["groups"][g]),
                 "parts": {fname: pf for fname, (_, pf) in pages.items()}}
        say("wrote %s (%d files → %d part%s)" % (g, len(gaps["groups"][g]), len(pages),
                                                 "" if len(pages) == 1 else "s"))
    save(manifest_path(root), man)

    rows = ["| Module | Files | Parts |", "|---|---|---|"]
    for g in sorted(mg):
        parts = mg[g]["parts"]
        rows.append("| `%s` | %d | %s |" % (g, sum(len(v) for v in parts.values()),
                                           " ".join("[%s](%s)" % (p[:-3], p) for p in parts)))
    with open(os.path.join(ddir, "INDEX.md"), "w") as fh:
        fh.write("# Documentation index\n\nGenerated by `harness docs`. Read the part for a module "
                 "before opening its files.\n\n```\n%s\n```\n\n%s\n" % (
                     build_map(root, files), "\n".join(rows)))
    if gaps["readme"]:
        with open(os.path.join(root, "README.md"), "w") as fh:
            fh.write("# %s\n\n> Skeleton created by harness-worker because the project had no README. "
                     "Replace this with what the project is for and how to run it.\n\n"
                     "- Module documentation: [%s/INDEX.md](%s/INDEX.md)\n%s" % (
                         os.path.basename(root.rstrip("/")), DOCS_DIR, DOCS_DIR,
                         ("- Scripts: `%s`\n" % pkg_scripts(root)) if pkg_scripts(root) else ""))
        say("wrote README.md (was missing)")
    say("index: %s/INDEX.md" % DOCS_DIR)
    return 0


def docs_line(root, files, autodocs=False):
    """One line for the session map: where the docs are, or what is missing."""
    gaps = doc_gaps(root, files)
    if autodocs and (gaps["stale"] or gaps["readme"]):
        cmd_docs(root, quiet=True)
        gaps = doc_gaps(root, list_files(root))
    bits = []
    if gaps["parts"]:
        bits.append("%s/INDEX.md (%d parts) — read a module's part before opening its files; "
                    "add what you learn under its Notes" % (DOCS_DIR, gaps["parts"]))
    if gaps["stale"]:
        bits.append("%d module(s) undocumented or stale (%s) — run `%s docs` to fill" % (
            len(gaps["stale"]), ", ".join(gaps["stale"][:5]), CLI))
    if gaps["readme"]:
        bits.append("no README")
    return "docs: " + "; ".join(bits) if bits else ""


def doc_parts_for(root, hits):
    """Doc parts covering the given files (per-prompt hint, a few tokens)."""
    if not hits:
        return []
    out = []
    for g in load(manifest_path(root)).get("groups", {}).values():
        for part, pfiles in g.get("parts", {}).items():
            if part not in out and any(h in pfiles for h in hits):
                out.append(part)
    return out[:3]


# ----------------------------------------------------------------------- memory
def load_memory(root):
    out = []
    try:
        with open(os.path.join(root, MEM_FILE)) as fh:
            for line in fh:
                try:
                    e = json.loads(line)
                    if e.get("type") in ("alias", "decision"):
                        out.append(e)
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def save_memory(root, mem):
    mem = sorted(mem, key=lambda e: e.get("ts", 0))[-MEM_MAX:]
    path = os.path.join(root, MEM_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as fh:
        for e in mem:
            fh.write(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(path + ".tmp", path)


def split_memory(mem, files):
    """(live, stale). Stale = points only at code that no longer exists. Stale
    entries are never injected; they are deleted only by `memory --prune`, so a
    branch switch cannot silently destroy memory."""
    fileset = set(files)
    lows = [f.lower() for f in files]
    live, stale = [], []
    for e in mem:
        if e["type"] == "alias":
            ok = any(t in fileset or any(tok in l for tok in tokens(t) for l in lows)
                     for t in e.get("targets", []))
        else:
            ok = not e.get("files") or any(f in fileset for f in e["files"])
        (live if ok else stale).append(e)
    return live, stale


def recall(prompt, hits, decisions):
    """Decisions whose terms overlap the prompt (prefix match absorbs suffixes:
    'performansı' ~ 'performans'). Short prompts need 1 shared term, others 2."""
    q = tokens(prompt)
    need = 1 if len(q) <= 4 else 2
    scored = []
    for d in decisions:
        n = sum(1 for dt in d.get("terms", []) if len(dt) >= 4 and any(
            len(t) >= 4 and (t.startswith(dt) or dt.startswith(t)) for t in q))
        n += sum(1 for f in d.get("files", []) if f in hits)
        if n >= need:
            scored.append((-n, -d.get("ts", 0), d))
    return [d for _, _, d in sorted(scored, key=lambda x: x[:2])[:MEM_INJECT]]


def mem_id(text):
    return hashlib.sha1(text.encode()).hexdigest()[:6]


def cmd_remember(root, text, terms=None):
    text = " ".join(text.split())
    if not text:
        print("usage: harness remember \"<decision>\" [--for term1,term2]", file=sys.stderr)
        return 2
    files = list_files(root)
    fileset = set(files)
    named = [m for m in re.findall(r"[\w./-]+\.\w{1,6}\b", text) if m in fileset]
    entry = {"id": mem_id(text.lower()), "type": "decision", "text": text, "files": named,
             "terms": sorted(tokens(text + " " + " ".join(terms or []))), "ts": int(time.time())}
    mem = [e for e in load_memory(root) if e.get("id") != entry["id"]]
    save_memory(root, mem + [entry])
    print("remembered [%s] %s" % (entry["id"], text))
    return 0


def cmd_alias(root, key, targets):
    key = fold(key)
    if len(key) < 3 or not targets:
        print("usage: harness alias <term (3+ chars)> <code-name-or-path>...", file=sys.stderr)
        return 2
    mem = load_memory(root)
    old = next((e for e in mem if e["type"] == "alias" and e["key"] == key), None)
    merged = sorted(set((old or {}).get("targets", [])) | set(targets))
    entry = {"id": mem_id("alias:" + key), "type": "alias", "key": key, "targets": merged,
             "ts": int(time.time())}
    save_memory(root, [e for e in mem if e is not old] + [entry])
    live, _ = split_memory([entry], list_files(root))
    print("alias [%s] %s → %s%s" % (entry["id"], key, ", ".join(merged),
                                    "" if live else "  (warning: matches no file in this project)"))
    return 0


def cmd_memory(root, prune=False):
    mem = load_memory(root)
    live, stale = split_memory(mem, list_files(root))
    if prune:
        if stale:
            save_memory(root, live)
        print("pruned %d stale, %d kept" % (len(stale), len(live)))
        return 0
    for e in mem:
        mark = "stale " if e in stale else ""
        if e["type"] == "alias":
            print("[%s] %salias    %s → %s" % (e["id"], mark, e["key"], ", ".join(e["targets"])))
        else:
            print("[%s] %sdecision %s" % (e["id"], mark, e["text"]))
    print("%d entries, %d stale%s — %s" % (len(mem), len(stale),
                                          " (run `harness memory --prune`)" if stale else "", MEM_FILE))
    return 0


def cmd_forget(root, ident):
    mem = load_memory(root)
    keep = [e for e in mem if e.get("id") != ident]
    if len(keep) == len(mem):
        print("no entry with id %s" % ident, file=sys.stderr)
        return 1
    save_memory(root, keep)
    print("forgot %s" % ident)
    return 0


def analyze(prompt, files, mem=(), threshold=3):
    """Single source of truth for the per-prompt verdict."""
    if not prompt.strip() or prompt.lstrip().startswith(("/", "!", "#")) or ACK.match(prompt):
        return {"verdict": "skip", "hits": [], "reasons": [], "score": 0, "recall": [],
                "ungrounded": False}
    live, _ = split_memory(list(mem), files) if mem else ([], [])
    hits = relevant(prompt, files, [e for e in live if e["type"] == "alias"])
    score, reasons = ambiguity(prompt, hits)
    recalled = recall(prompt, hits, [e for e in live if e["type"] == "decision"])
    verdict = "clarify" if score >= threshold else "pass"
    if verdict == "clarify" and recalled:
        verdict = "recall"  # a recorded decision may already answer the question
    return {"verdict": verdict, "hits": hits, "reasons": reasons, "score": score,
            "recall": recalled, "ungrounded": not hits and not ANCHOR.search(prompt)}


def injection(a, doc_parts=(), impact=""):
    parts = []
    if a["hits"]:
        parts.append("relevant (by path): " + ", ".join(a["hits"]))
    if doc_parts:
        parts.append("docs: " + ", ".join("%s/%s" % (DOCS_DIR, d) for d in doc_parts))
    if impact:
        parts.append(impact)
    if a["recall"]:
        parts.append("decisions on record: " + " | ".join(short(d["text"], 160) for d in a["recall"]))
    if a["verdict"] == "recall":
        parts.append("This request alone is ambiguous (%s). If a decision above settles it, say "
                     "which one you applied and proceed; otherwise ask the user in their language."
                     % "; ".join(a["reasons"][:2]))
    if a["verdict"] == "clarify":
        parts.append(
            "CLARIFY FIRST (%s): do not edit yet. Check the conversation so far and the files "
            "above; if they do not settle the target, scope and done-criterion, ask the user in their language (AskUserQuestion "
            "if available, max 3 questions with project-derived options). When they answer, record the lasting "
            "decision only (not this turn's instructions): `harness remember \"<decision>\"`." % "; ".join(a["reasons"]))
    elif a.get("ungrounded"):
        parts.append(
            "No file path matches this request's wording. After you locate the code, run "
            "`harness alias <user's term> <file path>` (one per term, before you answer) so the "
            "next request finds it without a search.")
    return parts


def est_tokens(text):
    return (len(text) + 3) // 4


# ------------------------------------------------------------------- config
DEFAULTS = {"strict": False, "threshold": 3, "autodocs": False, "impact": True, "handoff": True}


def config(root):
    """Per-project settings from .harness/config.json; env vars win."""
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in load(os.path.join(root, ".harness", "config.json")).items()
                if k in DEFAULTS})
    for key, env in (("strict", "HARNESS_STRICT"), ("autodocs", "HARNESS_AUTODOCS")):
        if os.environ.get(env):
            cfg[key] = os.environ[env] != "0"
    return cfg


def cmd_config(root, args):
    path = os.path.join(root, ".harness", "config.json")
    if len(args) == 2 and args[0] in DEFAULTS:
        key, raw = args
        value = int(raw) if isinstance(DEFAULTS[key], int) and not isinstance(DEFAULTS[key], bool) \
            else raw.lower() in ("1", "true", "on", "yes", "evet", "aç", "ac")
        cur = load(path)
        cur[key] = value
        os.makedirs(os.path.dirname(path), exist_ok=True)
        save(path, cur)
    elif args:
        print("usage: harness config [%s <value>]" % "|".join(DEFAULTS), file=sys.stderr)
        return 2
    for k, v in sorted(config(root).items()):
        print("%-9s %s" % (k, str(v).lower() if isinstance(v, bool) else v))
    return 0


# -------------------------------------------------------------------- roles
# A role is a lane (which files it may edit) plus a brief recipe (what it needs to know).
# `paths: []` = read-only. Agents without a known role (the main agent included) are not limited.
BUILTIN_ROLES = {
    "planner": {"paths": [], "brief": "planner"},
    "implementer": {"paths": ["**"], "brief": "implementer"},
    "reviewer": {"paths": [], "brief": "reviewer"},
    "doc-writer": {"paths": ["docs/**", "**/*.md"], "brief": "doc-writer"},
}
BRIEF_BUDGET = 1600       # chars for one role brief (~400 tokens)
AGENT_TOOLS = ("Agent", "Task")


def custom_roles(root):
    raw = load(os.path.join(root, ".harness", "config.json")).get("roles")
    return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def roles(root):
    out = {k: dict(v) for k, v in BUILTIN_ROLES.items()}
    for name, r in custom_roles(root).items():
        base = out.get(name, {"paths": [], "brief": "implementer"})
        paths = r.get("paths", base["paths"])
        brief = r.get("brief", base["brief"])
        out[name] = {"paths": [str(x) for x in paths] if isinstance(paths, list) else base["paths"],
                     "brief": brief if brief in BUILTIN_ROLES else "implementer"}
    return out


def role_of(agent):
    """`harness-worker:reviewer` (plugin agent) and `harness-reviewer` (Kiro) -> `reviewer`."""
    name = (agent or "").split(":")[-1].strip().lower()
    return name[len("harness-"):] if name.startswith("harness-") else name


@functools.lru_cache(maxsize=256)
def glob_re(pat):
    pat = pat.strip().lstrip("./")
    if pat.endswith("/"):
        pat += "**"
    out, i = [], 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    # a plain directory name owns everything under it
    tail = "" if any(c in pat for c in "*?") else "(?:/.*)?"
    return re.compile("^" + "".join(out) + tail + "$")


def in_lane(paths, rel):
    return any(glob_re(p).match(rel) for p in paths)


def lane_text(paths):
    return ", ".join(paths) if paths else "read-only (no edits)"


def changed_files(root, files):
    """Files with uncommitted changes; without git, what the last turns touched."""
    out = []
    for line in sh(["git", "status", "--porcelain"], root).splitlines():
        f = line[3:].split(" -> ")[-1].strip().strip('"')
        if f and not f.endswith("/") and f in files:
            out.append(f)
    if not out:
        out = [f for f in load(root_key(root) + "-handoff.json").get("touched", []) if f in files]
    return out


def build_brief(root, role, task):
    """What one role needs before it starts, computed locally: the subagent starts
    with no context, so this replaces its first round of exploration."""
    r = roles(root)[role]
    files = list_files(root)
    cfg = config(root)
    mem = load_memory(root)
    live, _ = split_memory(mem, files) if mem else ([], [])
    hits = relevant(task, files, [e for e in live if e["type"] == "alias"]) if task.strip() else []
    decisions = [e for e in live if e["type"] == "decision"]
    lines = ["[harness brief] role: %s — may edit: %s" % (
        role, "any project file" if r["paths"] == ["**"] else lane_text(r["paths"]))]
    kind = r["brief"]
    if kind == "planner":
        lines.append(clip(build_map(root, files), 800))
    if kind == "reviewer":
        changed = changed_files(root, files)
        hits = (changed + [h for h in hits if h not in changed])[:8]
        lines.append("changed (uncommitted): " + (", ".join(changed[:8]) + (
            " +%d" % (len(changed) - 8) if len(changed) > 8 else "") if changed else "nothing yet"))
        if cfg["impact"]:
            for f in [c for c in changed if c.endswith(CODE_EXT) and not is_test(c)][:4]:
                il = impact_line(root, files, [f])
                if il:
                    lines.append(il.replace("impact: ", "check: ", 1))
        lines.append("read each change with `git diff -- <file>`; report findings, do not fix them")
    elif kind == "doc-writer":
        gaps = doc_gaps(root, files)
        if gaps["stale"]:
            lines.append("undocumented or stale modules: " + ", ".join(gaps["stale"][:8]))
        if gaps["readme"]:
            lines.append("no README at the project root")
        if gaps["parts"]:
            lines.append("generated parts: %s/INDEX.md (%d) — `harness docs` rewrites the generated "
                         "block; write your own text under each part's Notes" % (DOCS_DIR, gaps["parts"]))
        elif not gaps["stale"]:
            lines.append("no generated docs yet — `harness docs` creates them in parts")
    if hits and kind != "reviewer":
        lines.append("relevant (by path): " + ", ".join(hits))
    parts = doc_parts_for(root, hits)
    if parts:
        lines.append("docs: " + ", ".join("%s/%s" % (DOCS_DIR, d) for d in parts))
    if kind == "implementer" and cfg["impact"]:
        il = impact_line(root, files, hits)
        if il:
            lines.append(il)
    rec = recall(task, hits, decisions)
    if rec:
        lines.append("decisions on record: " + " | ".join(short(d["text"], 160) for d in rec))
    if kind == "implementer" and r["paths"] != ["**"]:
        lines.append("a needed change outside your lane is not yours: report it back instead of editing")
    return clip("\n".join(lines), BRIEF_BUDGET)


def cmd_brief(root, role, task):
    role = role_of(role)
    if role not in roles(root):
        print("usage: harness brief <%s> \"<task>\"" % "|".join(sorted(roles(root))), file=sys.stderr)
        return 2
    print(build_brief(root, role, task))
    return 0


def cmd_lane(root, args):
    """`lane` lists roles; `lane <role> <glob>...` sets what a role may edit;
    `lane <role> --none` makes it read-only; `lane <role> --clear` drops the override."""
    path = os.path.join(root, ".harness", "config.json")
    flags = [a for a in args if a.startswith("--")]
    args = [a for a in args if not a.startswith("--")]
    if args:
        role, globs = role_of(args[0]), args[1:]
        if not re.match(r"^[a-z0-9][a-z0-9_-]*$", role) or not (globs or flags):
            print("usage: harness lane [<role> <glob>... | <role> --none | <role> --clear]", file=sys.stderr)
            return 2
        cur = load(path)
        cr = cur.get("roles") if isinstance(cur.get("roles"), dict) else {}
        if "--clear" in flags:
            cr.pop(role, None)
        else:
            entry = cr.get(role) if isinstance(cr.get(role), dict) else {}
            entry["paths"] = [] if "--none" in flags else globs
            cr[role] = entry
        cur["roles"] = cr
        if not cr:
            cur.pop("roles")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        save(path, cur)
    elif flags:
        print("usage: harness lane [<role> <glob>... | <role> --none | <role> --clear]", file=sys.stderr)
        return 2
    all_roles, custom = roles(root), custom_roles(root)
    files = list_files(root)
    owned = {}
    for name in sorted(all_roles):
        paths = all_roles[name]["paths"]
        n = sum(1 for f in files if in_lane(paths, f))
        print("%-12s %-28s %d file(s)%s" % (name, lane_text(paths), n, "" if name in custom else "  (built-in)"))
        if name in custom and paths:
            owned[name] = {f for f in files if in_lane(paths, f)}
    names = sorted(owned)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            both = sorted(owned[a] & owned[b])
            if both:
                print("overlap     %s / %s: %d file(s), e.g. %s — two agents can edit the same file"
                      % (a, b, len(both), ", ".join(both[:3])))
    return 0


def briefs_path(root):
    return root_key(root) + "-briefs.json"


def cmd_guard(ev):
    """PreToolUse. On file edits: an agent with a known role may only edit inside its
    lane. On an agent launch: note the task, so `substart` can brief the new agent."""
    if os.environ.get("HARNESS_OFF"):
        return 0
    root = ev.get("cwd") or os.getcwd()
    ti = ev.get("tool_input") or {}
    if ev.get("tool_name") in AGENT_TOOLS:
        role = role_of(ti.get("subagent_type") or "")
        if role in roles(root) and ti.get("prompt"):
            pending = load(briefs_path(root))
            key = "%s|%s" % (ev.get("session_id") or "", role)
            pending[key] = (pending.get(key, []) + [short(ti["prompt"], 600)])[-8:]
            save(briefs_path(root), pending)
        return 0
    role = role_of(ev.get("agent_type") or ev.get("agent_name") or "")
    if not role:
        return 0
    known = roles(root)
    target = ti.get("file_path") or ti.get("notebook_path") or ti.get("path") or ""
    if role not in known or not target:
        return 0
    rel = os.path.relpath(os.path.join(root, target), root).replace(os.sep, "/")
    if rel.startswith("../") or in_lane(known[role]["paths"], rel):
        return 0  # outside the project is the tool's own permission system's business
    reason = ("harness lane: role '%s' may not edit %s (its lane: %s). Do not work around this; "
              "report the needed change to the agent that started you."
              % (role, rel, lane_text(known[role]["paths"])))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                             "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}, ensure_ascii=False))
    return 0


def cmd_substart(ev):
    """SubagentStart: put the role's brief into the new agent's context, so it needs
    neither a shell permission nor a first round of exploration."""
    role = role_of(ev.get("agent_type") or "")
    root = ev.get("cwd") or os.getcwd()
    if os.environ.get("HARNESS_OFF") or role not in roles(root):
        return 0
    pending = load(briefs_path(root))
    key = "%s|%s" % (ev.get("session_id") or "", role)
    queue = pending.get(key, [])
    task = queue.pop(0) if queue else ""
    if key in pending:
        if queue:
            pending[key] = queue
        else:
            del pending[key]
        save(briefs_path(root), pending)
    emit("SubagentStart", build_brief(root, role, task))
    return 0


# ------------------------------------------------------------------- impact
CODE_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py", ".svelte", ".vue", ".go", ".rs",
            ".kt", ".swift", ".java", ".rb", ".php", ".cs", ".dart")
IMPORT_Q = re.compile(r"(?:\bimport\b|\bfrom\b|\brequire\b|\binclude\b|\buse\b)[^\n'\"]{0,200}['\"]"
                      r"([^'\"\n]{1,200})['\"]")
IMPORT_D = re.compile(r"^\s*(?:from|import|use)\s+([.\w:]+)", re.M)
TEST_RE = re.compile(r"(^|[./_-])(tests?|specs?|e2e|__tests__)([./_-]|$)")


def strip_code_ext(name):
    changed = True
    while changed:
        changed = False
        for ext in CODE_EXT:
            if name.endswith(ext) and len(name) > len(ext):
                name, changed = name[: -len(ext)], True
    return name


def stem(path):
    """Name other files import this one by: 'src/state/exporter.ts' -> 'exporter',
    'src/platform/index.ts' -> 'platform'."""
    parts = path.split("/")
    base = strip_code_ext(parts[-1])
    if base in ("index", "mod", "__init__") and len(parts) > 1:
        return parts[-2]
    return base


def is_test(path):
    return bool(TEST_RE.search(path.lower()))


def test_target(path):
    """'exporter.test.ts' / 'test_exporter.py' / 'ExporterTests.swift' -> 'exporter'."""
    base = strip_code_ext(os.path.basename(path))
    base = re.sub(r"(?i)([._-]?(test|spec)s?)$", "", base)
    return re.sub(r"(?i)^(test|spec)[._-]", "", base).lower()


def import_tails(text):
    tails = set()
    for spec in IMPORT_Q.findall(text):
        comp = [c for c in spec.split("/") if c and c not in (".", "..")]
        if comp:
            name = strip_code_ext(comp[-1])
            tails.add(comp[-2] if name == "index" and len(comp) > 1 else name)
    for spec in IMPORT_D.findall(text):
        comp = [c for c in re.split(r"[.:]+", spec) if c]
        if comp:
            tails.add(comp[-1])
    return sorted(tails)


def deps_path(root):
    os.makedirs(STATE_DIR, exist_ok=True)
    return os.path.join(STATE_DIR, hashlib.sha1(root.encode()).hexdigest()[:12] + "-deps.json")


def build_deps(root, files):
    """{file: names it imports}. Cached per file by size+mtime, so a prompt only
    pays for files that changed. Reads the first 16KB (imports sit at the top)."""
    cache = load(deps_path(root))
    out, dirty = {}, False
    for f in files:
        if not f.endswith(CODE_EXT):
            continue
        try:
            st = os.stat(os.path.join(root, f))
        except OSError:
            continue
        key = "%d:%d" % (st.st_size, int(st.st_mtime))
        hit = cache.get(f)
        if hit and hit[0] == key:
            out[f] = hit
            continue
        try:
            with open(os.path.join(root, f), errors="ignore") as fh:
                out[f] = [key, import_tails(fh.read(16384))]
        except OSError:
            continue
        dirty = True
    if dirty or len(out) != len(cache):
        save(deps_path(root), out)
    return {f: v[1] for f, v in out.items()}


def impact_line(root, files, hits):
    """Tests and dependents of the files a request points at — what else moves
    when they change. Name-based, so two files with the same name are conflated."""
    targets = [h for h in hits if h.endswith(CODE_EXT) and not is_test(h)][:2]
    if not targets:
        return ""
    deps = build_deps(root, files)
    bits, shown = [], set(hits)
    for h in targets:
        name = stem(h)
        tests = [f for f in files if is_test(f) and test_target(f) == name.lower() and f not in shown]
        users = [f for f, tails in deps.items() if name in tails and f != h and not is_test(f)
                 and f not in shown]
        part = []
        if tests:
            part.append("tests " + ", ".join(tests[:2]))
        if users:
            part.append("used by " + ", ".join(users[:4]) + (" +%d" % (len(users) - 4) if len(users) > 4 else ""))
        if part:
            bits.append("%s → %s" % (os.path.basename(h), "; ".join(part)))
            shown.update(tests[:2] + users[:4])
    return "impact: " + " | ".join(bits) if bits else ""


# -------------------------------------------------------------- strict mode
REASON_TR = {
    "very short": "çok kısa",
    "refers to 'this/that' without naming a target": "'bunu/şunu' diyor ama hedef belirtilmemiş",
    "goal verb has no measurable outcome": "ölçülebilir bir sonuç tarif edilmemiş",
    "no file, symbol or module identified": "dosya, sembol ya da modül belirtilmemiş",
    "nothing ties it to the project or to a done-criterion": "projeye ya da bir bitiş ölçütüne bağlanmıyor",
}
TR_CHARS = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
TR_WORDS = re.compile(r"\b(bunu|sunu|ekle|duzelt|icin|bir|yap|olsun|nasil|degil|ile|gibi|daha|"
                      r"hata|yok|lutfen|nedir|neden)\b")


def is_turkish(text):
    return bool(TR_CHARS.search(text) or TR_WORDS.search(fold(text)))


def block_message(prompt, a, files):
    """Shown to the user instead of sending the prompt: costs no model tokens."""
    mods = ", ".join(k for k, _ in layout(files, 6) if k != "./")
    if is_turkish(prompt):
        return ("harness: istek gönderilmedi, çünkü belirsiz (%s).\n"
                "Şunları ekleyip yeniden gönderin: neyin değişeceği (dosya, modül ya da özellik) ve "
                "beklenen sonuç.\nProjedeki bölümler: %s\n"
                "Olduğu gibi göndermek için isteğin sonuna !! ekleyin."
                % ("; ".join(REASON_TR.get(r, r) for r in a["reasons"]), mods))
    return ("harness: the request was not sent because it is ambiguous (%s).\n"
            "Add what should change (file, module or feature) and the expected result, then resend.\n"
            "Project areas: %s\nTo send it as is, end the request with !!"
            % ("; ".join(a["reasons"]), mods))


# -------------------------------------------------------------------- stats
def root_key(root):
    os.makedirs(STATE_DIR, exist_ok=True)
    return os.path.join(STATE_DIR, hashlib.sha1(root.encode()).hexdigest()[:12])


def log_event(root, verdict, tok, a, prompt):
    """Local-only usage log. Stores the verdict and cost; for requests the harness
    could not ground it also keeps up to 8 words, to suggest aliases later."""
    rec = {"ts": int(time.time()), "v": verdict, "tok": tok}
    if a.get("ungrounded") or verdict in ("clarify", "blocked"):
        rec["terms"] = sorted(tokens(prompt))[:8]
    path = root_key(root) + "-log.jsonl"
    try:
        if os.path.exists(path) and os.path.getsize(path) > 400000:
            with open(path) as fh:
                keep = fh.readlines()
            with open(path, "w") as fh:
                fh.writelines(keep[len(keep) // 2:])
        with open(path, "a") as fh:
            fh.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def cmd_stats(root):
    recs = []
    try:
        with open(root_key(root) + "-log.jsonl") as fh:
            for line in fh:
                try:
                    recs.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    if not recs:
        print("no prompts recorded for this project yet")
        return 0
    n = len(recs)
    by = {}
    for r in recs:
        by[r["v"]] = by.get(r["v"], 0) + 1
    tok = sum(r.get("tok", 0) for r in recs)
    print("%d prompts evaluated since %s" % (n, time.strftime("%Y-%m-%d", time.localtime(recs[0]["ts"]))))
    for v in ("pass", "clarify", "recall", "blocked"):
        if by.get(v):
            print("  %-8s %4d  (%d%%)" % (v, by[v], round(100 * by[v] / n)))
    print("injected: ~%d tokens total, ~%d per prompt" % (tok, tok // n))
    if by.get("blocked"):
        print("blocked prompts never reached the model: %d round-trips saved" % by["blocked"])
    aliases = [e["key"] for e in load_memory(root) if e["type"] == "alias"]
    counts = {}
    for r in recs:
        for t in r.get("terms", []):
            if len(t) >= 4 and not any(t.startswith(k.split()[0]) for k in aliases):
                counts[t] = counts.get(t, 0) + 1
    top = [(t, c) for t, c in sorted(counts.items(), key=lambda kv: -kv[1]) if c >= 2][:8]
    if top:
        print("words that keep missing the code (alias candidates): "
              + ", ".join("%s×%d" % tc for tc in top))
    return 0


# ------------------------------------------------------------------ handoff
def handoff_line(root):
    """One line about the previous session in this project, for a fresh session."""
    d = load(root_key(root) + "-handoff.json")
    age = time.time() - d.get("ts", 0)
    if not d or age > 7 * 86400:
        return ""
    touched = [f for f in d.get("touched", []) if os.path.exists(os.path.join(root, f))]
    if not touched and not d.get("last"):
        return ""
    when = "%dh ago" % (age // 3600) if age < 86400 else "%dd ago" % (age // 86400)
    if age < 3600:
        when = "%dm ago" % max(1, age // 60)
    bits = []
    if touched:
        bits.append("changed " + ", ".join(touched[-6:]) + (" +%d" % (len(touched) - 6) if len(touched) > 6 else ""))
    if d.get("last"):
        bits.append("last request: \"%s\"" % d["last"])
    return "previous session (%s): %s" % (when, "; ".join(bits))


def diff_snap(old, snap):
    added = [f for f in snap if f not in old]
    gone = [f for f in old if f not in snap]
    changed = [f for f in snap if f in old and old[f] != snap[f]]
    return added, changed, gone


def merge_touched(touched, new):
    out = [f for f in touched if f not in new] + list(new)
    return out[-40:]


# -------------------------------------------------------------------- hooks
def read_event():
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


HOST = "claude"           # which tool is calling the hook: claude | cursor | kiro
KIRO_OUT = 2900           # Kiro moves hook output above 3000 chars into a file


def host_event(ev):
    """Map another tool's hook event onto the fields the hooks read (cwd, session_id, prompt)."""
    if HOST == "cursor":
        roots = ev.get("workspace_roots") or []
        ev.setdefault("cwd", (roots[0] if roots else "") or os.environ.get("CURSOR_PROJECT_DIR") or os.getcwd())
        ev.setdefault("session_id", ev.get("conversation_id"))
    elif HOST == "kiro":
        if not ev.get("prompt"):
            ev["prompt"] = os.environ.get("USER_PROMPT", "")
    return ev


def emit(event, text):
    if not text:
        return
    if HOST == "kiro":      # stdout of a successful hook is added to the agent context
        print(text)
    elif HOST == "cursor":  # only sessionStart can add context; beforeSubmitPrompt can only block
        if event == "SessionStart":
            print(json.dumps({"additional_context": text}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))


def emit_block(msg):
    """Stop the prompt before it reaches the model. Returns the process exit code."""
    if HOST == "kiro":      # non-zero exit blocks the prompt, stderr carries the reason
        print(msg, file=sys.stderr)
        return 2
    if HOST == "cursor":
        print(json.dumps({"continue": False, "user_message": msg}, ensure_ascii=False))
    else:
        print(json.dumps({"decision": "block", "reason": msg}, ensure_ascii=False))
    return 0


def cmd_session(ev):
    root = ev.get("cwd") or os.getcwd()
    cfg = config(root)
    files = list_files(root)
    fp, snap = fingerprint(root, files)
    sp = state_path(root, ev.get("session_id"))
    old = load(sp)  # non-empty on resume and after compaction
    save(sp, {"fp": fp, "snap": snap, "turn": old.get("turn", 0),
              "touched": old.get("touched", []), "last": old.get("last", "")})
    prune_state()
    if cfg["impact"]:
        build_deps(root, files)  # warm the import index so prompts stay fast
    extra = []
    dl = docs_line(root, files, cfg["autodocs"])
    if dl:
        extra.append(dl)
    if cfg["handoff"] and not old and ev.get("source", "startup") in ("startup", "clear"):
        ho = handoff_line(root)
        if ho:
            extra.append(ho)
    pmap = build_map(root, files)
    if HOST == "kiro":  # keep the whole message under Kiro's inline limit; the map gives way
        pmap = clip(pmap, max(400, KIRO_OUT - len(PROTOCOL) - sum(len(x) + 1 for x in extra) - 2))
    emit("SessionStart", "\n".join([PROTOCOL, "", pmap] + extra))


def cmd_prompt(ev):
    prompt = ev.get("prompt") or ""
    if os.environ.get("HARNESS_OFF") or not prompt.strip():
        return
    if prompt.lstrip().startswith(("/", "!", "#")) or ACK.match(prompt):
        return  # commands and confirmations cost nothing
    root = ev.get("cwd") or os.getcwd()
    cfg = config(root)
    sp = state_path(root, ev.get("session_id"))
    st = load(sp)
    files = list_files(root)
    fp, snap = fingerprint(root, files)
    parts = []
    touched = st.get("touched", [])

    if not st:  # hook installed mid-session: SessionStart never ran
        parts.append(PROTOCOL + "\n\n" + build_map(root, files))
    elif st.get("fp") != fp:
        added, changed, gone = diff_snap(st.get("snap", {}), snap)
        touched = merge_touched(touched, added + changed)
        bits = []
        for label, group in (("new", added), ("changed", changed), ("removed", gone)):
            if group:
                more = " +%d" % (len(group) - 5) if len(group) > 5 else ""
                bits.append("%s: %s%s" % (label, ", ".join(group[:5]), more))
        if bits:
            parts.append("project delta since last turn — " + "; ".join(bits))

    forced = prompt.rstrip().endswith("!!")
    a = analyze(prompt, files, load_memory(root), cfg["threshold"])
    if a["verdict"] == "clarify" and forced:
        a["verdict"] = "pass"  # the user insisted; do not second-guess
    if a["verdict"] == "clarify" and cfg["strict"]:
        log_event(root, "blocked", 0, a, prompt)
        return emit_block(block_message(prompt, a, files))
    parts += injection(a, doc_parts_for(root, a["hits"]),
                       impact_line(root, files, a["hits"]) if cfg["impact"] else "")

    save(sp, {"fp": fp, "snap": snap, "turn": st.get("turn", 0) + 1, "touched": touched,
              "last": short(prompt, 120)})
    text = "\n".join(parts)
    if text and not text.startswith("[harness-worker]"):
        text = "[harness-worker] " + text
    budget = PROMPT_BUDGET + (len(PROTOCOL) + MAP_BUDGET if not st else 0)
    text = clip(text, budget)
    tok = 0 if HOST == "cursor" else est_tokens(text) if st else est_tokens("\n".join(parts[1:]))
    log_event(root, a["verdict"], tok, a, prompt)
    emit("UserPromptSubmit", text)


def cmd_stop(ev):
    """After each turn: absorb the turn's own edits (so they are not reported back
    as a 'project delta'), record the handoff, and refresh stale doc parts."""
    root = ev.get("cwd") or os.getcwd()
    sp = state_path(root, ev.get("session_id"))
    st = load(sp)
    if not st or os.environ.get("HARNESS_OFF"):
        return
    files = list_files(root)
    fp, snap = fingerprint(root, files)
    touched = st.get("touched", [])
    if st.get("fp") != fp:
        added, changed, _ = diff_snap(st.get("snap", {}), snap)
        touched = merge_touched(touched, added + changed)
    st.update({"fp": fp, "snap": snap, "touched": touched})
    save(sp, st)
    if touched or st.get("last"):
        save(root_key(root) + "-handoff.json",
             {"ts": int(time.time()), "touched": touched, "last": st.get("last", "")})
    if os.path.exists(manifest_path(root)) and doc_gaps(root, files)["stale"]:
        cmd_docs(root, quiet=True)  # only for projects that already opted into generated docs


HOSTS = ("claude", "cursor", "kiro")
HOOK_CMDS = (("session", 10), ("prompt", 10), ("stop", 15))
SCRIPT = os.path.abspath(__file__)
AGENTS_DIR = os.path.join(os.path.dirname(os.path.dirname(SCRIPT)), "agents")
GUARD_MATCHER = "Edit|Write|NotebookEdit|Agent|Task"
ROLE_HOOKS = (("PreToolUse", "guard", GUARD_MATCHER), ("SubagentStart", "substart", None))


def role_agents():
    """The shipped role definitions: {role: (description, tools, prompt)}."""
    out = {}
    try:
        names = sorted(n for n in os.listdir(AGENTS_DIR) if n.endswith(".md"))
    except OSError:
        return out
    for n in names:
        with open(os.path.join(AGENTS_DIR, n)) as fh:
            m = re.match(r"---\n(.*?)\n---\n(.*)", fh.read(), re.S)
        if m:
            meta = dict(l.split(":", 1) for l in m.group(1).splitlines() if ":" in l)
            out[n[:-3]] = (meta.get("description", "").strip(), meta.get("tools", ""), m.group(2).strip())
    return out


def kiro_agents(base, remove):
    """Kiro has no plugin agents: write each role as .kiro/agents/harness-<role>.json."""
    d = os.path.join(base, ".kiro", "agents")
    for role, (desc, tools, prompt) in role_agents().items():
        path = os.path.join(d, "harness-%s.json" % role)
        if remove:
            if os.path.exists(path):
                os.remove(path)
            continue
        write_json_file(path, {
            "name": "harness-" + role, "description": desc,
            "prompt": prompt.replace("`harness ", "`%s " % CLI),
            "tools": ["read", "shell"] + (["write"] if "Edit" in tools else [])})


def hook_command(sub, host):
    return 'python3 "%s" %s%s' % (SCRIPT, sub, "" if host == "claude" else " --host " + host)


def read_json_file(path):
    """Existing config as a dict; {} when absent. Raises on a file we cannot safely rewrite."""
    if not os.path.exists(path):
        return {}
    with open(path) as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("%s is not a JSON object" % path)
    return data


def write_json_file(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def cmd_install(host, base, remove=False):
    """Register the three hooks with a tool, in `base` (a project, or the home directory).
    Only entries pointing at this script are replaced or removed; everything else is kept."""
    if host not in HOSTS:
        print("usage: harness install|uninstall <%s> [dir] [--global]" % "|".join(HOSTS), file=sys.stderr)
        return 2
    mine = lambda h: SCRIPT in str(h.get("command", ""))
    if host == "kiro":
        path = os.path.join(base, ".kiro", "hooks", "harness-worker.json")
        if remove:
            if os.path.exists(path):
                os.remove(path)
        else:
            names = {"session": "SessionStart", "prompt": "UserPromptSubmit", "stop": "Stop"}
            write_json_file(path, {"version": "v1", "hooks": [
                {"name": "harness-worker-" + sub, "trigger": names[sub], "timeout": t,
                 "action": {"type": "command", "command": hook_command(sub, host)}}
                for sub, t in HOOK_CMDS]})
        kiro_agents(base, remove)
    else:
        if host == "cursor":
            path = os.path.join(base, ".cursor", "hooks.json")
            names = {"session": "sessionStart", "prompt": "beforeSubmitPrompt", "stop": "stop"}
        else:
            path = os.path.join(base, ".claude", "settings.json")
            names = {"session": "SessionStart", "prompt": "UserPromptSubmit", "stop": "Stop"}
        try:
            data = read_json_file(path)
        except ValueError as e:
            print("harness: %s — fix or remove it first, nothing was changed" % e, file=sys.stderr)
            return 1
        if remove and not data:
            print("nothing to remove in " + path)
            return 0
        if host == "cursor" and "version" not in data:
            data = dict({"version": 1}, **data)
        hooks = data.setdefault("hooks", {})
        for sub, t in HOOK_CMDS:
            cur = hooks.get(names[sub]) or []
            if host == "cursor":
                cur = [h for h in cur if not mine(h)]
                if not remove:
                    cur.append({"command": hook_command(sub, host), "timeout": t})
            else:
                cur = [g for g in cur if not any(mine(h) for h in g.get("hooks", []))]
                if not remove:
                    cur.append({"hooks": [{"type": "command", "command": hook_command(sub, host), "timeout": t}]})
            if cur:
                hooks[names[sub]] = cur
            else:
                hooks.pop(names[sub], None)
        if host == "claude":  # roles: edit guard + brief (the role agents come with the plugin)
            for event, sub, matcher in ROLE_HOOKS:
                cur = [g for g in hooks.get(event) or [] if not any(mine(h) for h in g.get("hooks", []))]
                if not remove:
                    group = {"hooks": [{"type": "command", "command": hook_command(sub, host), "timeout": 5}]}
                    cur.append(dict({"matcher": matcher}, **group) if matcher else group)
                if cur:
                    hooks[event] = cur
                else:
                    hooks.pop(event, None)
        write_json_file(path, data)
    print("%s %s" % ("removed harness-worker hooks from" if remove else "installed harness-worker hooks in", path))
    return 0


def cmd_sync(root):
    """Write protocol + map into AGENTS.md so non-Claude tools get the same harness."""
    files = list_files(root)
    block = "<!-- harness-worker:start -->\n%s\n\n```\n%s\n```\n<!-- harness-worker:end -->" % (
        PROTOCOL.replace("[harness-worker] ", ""), build_map(root, files))
    path = os.path.join(root, "AGENTS.md")
    cur = ""
    if os.path.exists(path):
        with open(path) as fh:
            cur = fh.read()
    pat = re.compile(r"<!-- harness-worker:start -->.*?<!-- harness-worker:end -->", re.S)
    new = pat.sub(lambda _: block, cur) if pat.search(cur) else (cur.rstrip() + "\n\n" + block).lstrip()
    with open(path, "w") as fh:
        fh.write(new + "\n")
    print("updated " + path)


def cmd_check(prompt, root):
    files = list_files(root)
    cfg = config(root)
    a = analyze(prompt, files, load_memory(root), cfg["threshold"])
    impact = impact_line(root, files, a["hits"]) if cfg["impact"] else ""
    text = "\n".join(injection(a, doc_parts_for(root, a["hits"]), impact))
    label = {"clarify": "CLARIFY — harness araya girer / interrupts",
             "recall": "RECALL — kayıtlı karar eklenir, soru koşullu / recorded decision injected",
             "pass": "PASS — doğrudan çalışır / proceeds",
             "skip": "SKIP — komut ya da onay / command or ack"}[a["verdict"]]
    print("verdict : " + label)
    if a["reasons"]:
        print("reasons : " + "; ".join(a["reasons"]))
    if a["hits"]:
        print("relevant: " + ", ".join(a["hits"]))
    if impact:
        print(impact.replace("impact: ", "impact  : ", 1))
    for d in a["recall"]:
        print("memory  : [%s] %s" % (d["id"], d["text"]))
    if a["verdict"] == "clarify" and cfg["strict"]:
        print("strict  : this prompt would be blocked before reaching the model")
    print("cost    : ~%d tokens injected" % est_tokens(text))
    return 0 if a["verdict"] != "clarify" else 1


def cmd_prove(cases_path):
    """Run right/wrong example prompts against the fixture project and report."""
    with open(cases_path) as fh:
        spec = json.load(fh)
    root = os.path.join(os.path.dirname(os.path.abspath(cases_path)), spec["project"])
    files = list_files(root)
    map_text = PROTOCOL + "\n\n" + build_map(root, files)
    print("fixture: %s (%d files) — session map ~%d tokens, sent once\n"
          % (spec["project"], len(files), est_tokens(map_text)))
    failed = 0
    total_tokens = 0
    now = int(time.time())
    memory = [dict(e, id=mem_id(json.dumps(e, sort_keys=True)), ts=now,
                   terms=sorted(tokens(e.get("text", ""))) if e["type"] == "decision" else [])
              for e in spec.get("memory", [])]
    for c in spec["cases"]:
        a = analyze(c["prompt"], files, memory if c.get("with_memory") else ())
        cost = est_tokens("\n".join(injection(a)))
        total_tokens += cost
        ok = a["verdict"] == c["expect"] and all(f in a["hits"] for f in c.get("expect_files", [])) \
            and not any(f in a["hits"] for f in c.get("reject_files", []))
        failed += 0 if ok else 1
        print("%s [%s] %s" % ("✓" if ok else "✗", c["kind"], c["prompt"]))
        print("    harness: %-7s expected: %-7s ~%d tok%s" % (
            a["verdict"], c["expect"], cost,
            ("  → " + ", ".join(a["hits"][:3])) if a["hits"] else ""))
        if a["reasons"] and a["verdict"] == "clarify":
            print("    why    : " + "; ".join(a["reasons"]))
        for d in a["recall"]:
            print("    memory : " + d["text"])
        print("    note   : " + c["note"])
    n = len(spec["cases"])
    print("\n%d/%d cases behave as expected — avg ~%d tokens per prompt" % (
        n - failed, n, total_tokens // max(n, 1)))
    return 1 if failed else 0


def main():
    global HOST
    if "--host" in sys.argv:
        i = sys.argv.index("--host")
        HOST = sys.argv[i + 1] if i + 1 < len(sys.argv) and sys.argv[i + 1] in HOSTS else "claude"
        del sys.argv[i:i + 2]
    cmd = sys.argv[1] if len(sys.argv) > 1 else "map"
    try:
        if cmd == "session":
            cmd_session(host_event(read_event()))
        elif cmd == "prompt":
            return cmd_prompt(host_event(read_event())) or 0
        elif cmd == "stop":
            cmd_stop(host_event(read_event()))
        elif cmd == "guard":
            return cmd_guard(host_event(read_event()))
        elif cmd == "substart":
            return cmd_substart(host_event(read_event()))
        elif cmd == "brief":
            return cmd_brief(os.getcwd(), sys.argv[2] if len(sys.argv) > 2 else "", " ".join(sys.argv[3:]))
        elif cmd == "lane":
            return cmd_lane(os.getcwd(), sys.argv[2:])
        elif cmd in ("install", "uninstall"):
            args = [a for a in sys.argv[2:] if not a.startswith("--")]
            base = os.path.expanduser("~") if "--global" in sys.argv else os.path.abspath(
                args[1] if len(args) > 1 else os.getcwd())
            return cmd_install(args[0] if args else "", base, remove=cmd == "uninstall")
        elif cmd == "stats":
            return cmd_stats(os.getcwd())
        elif cmd == "config":
            return cmd_config(os.getcwd(), sys.argv[2:])
        elif cmd == "sync":
            cmd_sync(os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else os.getcwd()))
        elif cmd == "docs":
            args = [a for a in sys.argv[2:] if not a.startswith("--")]
            return cmd_docs(os.path.abspath(args[0] if args else os.getcwd()), check="--check" in sys.argv)
        elif cmd == "remember":
            args, terms = sys.argv[2:], None
            if "--for" in args:
                i = args.index("--for")
                terms = args[i + 1].split(",") if i + 1 < len(args) else None
                args = args[:i] + args[i + 2:]
            return cmd_remember(os.getcwd(), " ".join(args), terms)
        elif cmd == "alias":
            return cmd_alias(os.getcwd(), sys.argv[2] if len(sys.argv) > 2 else "", sys.argv[3:])
        elif cmd == "memory":
            return cmd_memory(os.getcwd(), prune="--prune" in sys.argv)
        elif cmd == "forget":
            return cmd_forget(os.getcwd(), sys.argv[2] if len(sys.argv) > 2 else "")
        elif cmd == "check":
            return cmd_check(" ".join(sys.argv[2:]), os.getcwd())
        elif cmd == "prove":
            default = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples", "cases.json")
            return cmd_prove(sys.argv[2] if len(sys.argv) > 2 else default)
        elif cmd == "map":
            root = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else os.getcwd())
            print(build_map(root, list_files(root)))
        else:
            print("usage: harness <command>\n"
                  "  check <prompt> | prove [cases.json] | map [dir] | stats | config [key value]\n"
                  "  docs [dir] [--check] | sync [dir]\n"
                  "  install|uninstall <claude|cursor|kiro> [dir] [--global]\n"
                  "  brief <role> \"<task>\" | lane [<role> <glob>... | <role> --none | <role> --clear]\n"
                  "  remember \"<decision>\" [--for a,b] | alias <term> <name>... | memory [--prune] | forget <id>\n"
                  "  session | prompt | stop | guard | substart [--host claude|cursor|kiro]   (hook entry points, event on stdin)",
                  file=sys.stderr)
            return 2
    except Exception as e:  # a harness must never block the user's prompt
        print("harness-worker: %s" % e, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
