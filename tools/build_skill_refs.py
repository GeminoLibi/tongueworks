#!/usr/bin/env python3
"""Regenerate skills/tongueworks-engine/ (SKILL.md + ENGINE-PART-*.md + MANIFEST.json) from engine/.
Run after any engine change: python3 tools/build_skill_refs.py

Set TONGUEWORKS_ENGINE_URL and TONGUEWORKS_ENGINE_SHA256 (or the constants below)
after a public release so Option A bootstrap is filled in."""
import hashlib
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENG = os.path.join(ROOT, "engine")
OUT = os.path.join(ROOT, "skills", "tongueworks-engine")
DELIM = "CONLANG_EOF"
PART_LIMIT = 42000
ENGINE_URL = os.environ.get("TONGUEWORKS_ENGINE_URL", "https://github.com/GeminoLibi/tongueworks/releases/download/v1.0.0/tongueworks-engine-v1.0.0.zip")
ENGINE_SHA256 = os.environ.get("TONGUEWORKS_ENGINE_SHA256", "ac3cd0f0637cbe611f44bbda255049a93259e625ab0eefc9ca196e8334b1de23")


def files():
    out = ["conlang.py", "english.py", "tongueworks.py"]
    out += ["data/" + f for f in sorted(os.listdir(os.path.join(ENG, "data"))) if f.endswith(".json")]
    out += ["templates/" + f for f in sorted(os.listdir(os.path.join(ENG, "templates"))) if os.path.isfile(os.path.join(ENG, "templates", f))]
    out += ["templates/web/index.html"]
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        if f.startswith("ENGINE-PART-"):
            os.remove(os.path.join(OUT, f))
    manifest, chunks = {}, []
    for rel in files():
        raw = open(os.path.join(ENG, rel), "rb").read()
        assert DELIM.encode() not in raw
        assert raw.endswith(b"\n"), "%s must end with a newline" % rel
        manifest[rel] = hashlib.sha256(raw).hexdigest()
        text = raw.decode("utf-8")
        lines = text.splitlines(keepends=True)
        buf, first = [], True
        for ln in lines:
            buf.append(ln)
            if sum(len(x) for x in buf) > PART_LIMIT - 2000:
                chunks.append((rel, first, "".join(buf)))
                buf, first = [], False
        if buf or first:
            chunks.append((rel, first, "".join(buf)))
    parts, cur = [], []
    for c in chunks:
        if cur and sum(len(x[2]) for x in cur) + len(c[2]) > PART_LIMIT:
            parts.append(cur)
            cur = []
        cur.append(c)
    if cur:
        parts.append(cur)
    n = len(parts)
    for i, part in enumerate(parts, 1):
        body = ["# Tongueworks engine source - part %d of %d" % (i, n), "",
                "Run each block below with the Shell tool **exactly as written** (copy verbatim, no edits). "
                "Blocks marked `>` append to a file that an earlier block started.", ""]
        for rel, first, text in part:
            body += ["## %s%s" % (rel, "" if first else " (continued)"), "", "~~~~sh",
                     "mkdir -p \"$CONLANG/engine/%s\" && cat %s \"$CONLANG/engine/%s\" <<'%s'" % (
                         os.path.dirname(rel) or ".", ">" if first else ">>", rel, DELIM),
                     text[:-1] if text.endswith("\n") else text, DELIM, "~~~~", ""]
        open(os.path.join(OUT, "ENGINE-PART-%d.md" % i), "w", encoding="utf-8").write("\n".join(body))
    json.dump({"engine_files": manifest}, open(os.path.join(OUT, "MANIFEST.json"), "w"), indent=1)
    sizes = {f: os.path.getsize(os.path.join(OUT, f)) for f in sorted(os.listdir(OUT))}
    skill = SKILL.replace("{{NPARTS}}", str(n)).replace("{{PARTLIST}}", ", ".join("`ENGINE-PART-%d.md`" % i for i in range(1, n + 1)))
    skill = skill.replace("{{MANIFEST}}", json.dumps(manifest, indent=1))
    skill = skill.replace("{{ENGINE_URL}}", ENGINE_URL).replace("{{ENGINE_SHA256}}", ENGINE_SHA256)
    open(os.path.join(OUT, "SKILL.md"), "w", encoding="utf-8").write(skill)
    sizes["SKILL.md"] = os.path.getsize(os.path.join(OUT, "SKILL.md"))
    print(json.dumps(sizes, indent=1))


SKILL = r"""---
name: tongueworks-engine
description: Use when the Tongueworks engine is missing or broken (any Tongueworks skill's --help check fails), or when asked where it lives or how to reinstall or verify it.
---

# Tongueworks engine: location, bootstrap and verification

```
CONLANG=/workspace/conlang          # the only path to change if the engine should live elsewhere
```

Layout: `$CONLANG/engine/{tongueworks.py, conlang.py, english.py, data/*.json, templates/...}`, `$CONLANG/languages/<slug>/`
(one folder per language) and `$CONLANG/packages/` (plug-and-play zips). The engine needs Python 3.8+ and
nothing else: no pip, no network, no AI at runtime. `tongueworks.py` and `conlang.py` are the same CLI.
Never put it in a folder named dist, build, out, target or .cache, because the box may wipe those.

## Check
```
python3 $CONLANG/engine/tongueworks.py --help > /dev/null && echo ENGINE_OK
```

## Bootstrap (when the check fails)

**Option A, preferred:** download the pinned Tongueworks release and verify its sha256 before unzipping.

```
ENGINE_URL="{{ENGINE_URL}}"
ENGINE_SHA256="{{ENGINE_SHA256}}"
export CONLANG
mkdir -p "$CONLANG/engine" /tmp/tw-boot
curl -fsSL "$ENGINE_URL" -o /tmp/tw-boot/engine.zip
echo "$ENGINE_SHA256  /tmp/tw-boot/engine.zip" | sha256sum -c
rm -rf /tmp/tw-boot/unpacked && mkdir /tmp/tw-boot/unpacked
python3 - <<'PY'
import os, zipfile
zipfile.ZipFile("/tmp/tw-boot/engine.zip").extractall("/tmp/tw-boot/unpacked")
root = "/tmp/tw-boot/unpacked"
hits = []
for d, _, files in os.walk(root):
    if "conlang.py" in files:
        hits.append(d)
assert hits, "zip did not contain conlang.py"
src = hits[0]
dst = os.environ["CONLANG"] + "/engine"
os.makedirs(dst, exist_ok=True)
for dirpath, dirnames, filenames in os.walk(src):
    rel = os.path.relpath(dirpath, src)
    target = dst if rel == "." else os.path.join(dst, rel)
    os.makedirs(target, exist_ok=True)
    for f in filenames:
        open(os.path.join(target, f), "wb").write(open(os.path.join(dirpath, f), "rb").read())
print("installed from zip into", dst)
PY
python3 $CONLANG/engine/tongueworks.py --help > /dev/null && echo ENGINE_OK
```
If `ENGINE_URL` is empty, skip Option A and use Option B.

**Option B, offline fallback:** write the files from this skill's reference parts. Read {{PARTLIST}} one at a
time and run every block in each with Shell, verbatim and in order (each part is under 50 KB). Then verify:

```
cd $CONLANG/engine && python3 - <<'PY'
import hashlib, json, sys
want = {{MANIFEST}}
bad = [f for f, h in want.items() if hashlib.sha256(open(f, "rb").read()).hexdigest() != h]
print("ENGINE_VERIFIED" if not bad else "MISMATCH: %s" % bad); sys.exit(1 if bad else 0)
PY
```

If a file mismatches, rewrite just that file from its part and check again. Never "fix" engine code by hand.
A mismatch means a copy error.

The expected hashes (engine v1.0.0, {{NPARTS}} parts) are built into the snippet above. They are regenerated with `tools/build_skill_refs.py`.

## Self-test (30 seconds)
```
E="python3 $CONLANG/engine/tongueworks.py"
$E --root /tmp/tongueworks-selftest recommend --traits warlike --out /tmp/tongueworks-selftest-answers.json
$E --root /tmp/tongueworks-selftest init selftest --from-answers /tmp/tongueworks-selftest-answers.json --force
$E --root /tmp/tongueworks-selftest translate selftest "The blacksmith forged a sword for the chief."
```
The output must show a native line, a romanized line and a gloss with `forge-PST`.

## What the engine is
Tongueworks (`tongueworks.py` / `conlang.py`) is a CLI and a Python API (`Language.load(dir).translate(text)`).
It also runs an HTTP server (`serve`) and a packager (`package`). `english.py` is a deterministic, rule-based
English parser with bundled POS data. The data folder holds trait recommendations, decomposition, slang, core
vocabulary and English data. Run `python3 $CONLANG/engine/tongueworks.py --help` for the full command list.
"""

if __name__ == "__main__":
    main()
