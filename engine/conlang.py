#!/usr/bin/env python3
"""Tongueworks - deterministic constructed-language engine (Python 3 stdlib only).

The product name is Tongueworks. This module and CLI entry point remain `conlang`
(`python3 conlang.py` or `python3 tongueworks.py` — same engine).

Runs with NO AI at runtime: English is parsed by english.py (rules + bundled data); unknown words
are coined deterministically from the language's phonology, decomposition table and English
morphology, saved immediately (status=provisional) and queued for review. An AI (or a human) grows
the language through the review/evolution commands below - never by hand-editing JSON.

    python3 tongueworks.py --help
    python3 conlang.py --help
    from conlang import Language; Language.load("languages/orcish").translate("Hello friend")
"""
import argparse
import base64
import contextlib
import copy
import datetime
import hashlib
import hmac
import io
import json
import os
import random
import re
import shutil
import sys
import threading
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from english import English, PRONOUNS  # noqa: E402

ENGINE_VERSION = "1.0.0"
PRODUCT_NAME = "Tongueworks"
DATA = os.path.join(HERE, "data")
DEFAULT_LANG_ROOT = os.environ.get("CONLANG_HOME") or (
    os.path.join(HERE, "languages") if os.path.isdir(os.path.join(HERE, "languages")) else
    os.path.join(os.path.dirname(HERE), "languages"))

# ============================================================================ utilities

def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def stable_rng(*parts):
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    return random.Random(int.from_bytes(h[:8], "big"))


def norm_gloss(g):
    return re.sub(r"\s+", " ", str(g).strip().lower())


def entry_id(gloss, pos):
    return "w_" + hashlib.sha1(("%s|%s" % (norm_gloss(gloss), pos)).encode("utf-8")).hexdigest()[:10]


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "lang"


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return copy.deepcopy(default)


def atomic_write(path, text):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, ".%s.%d.%d.tmp" % (os.path.basename(path), os.getpid(), threading.get_ident()))
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def atomic_write_json(path, obj):
    atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=False) + "\n")


def weighted_choice(rng, weights):
    items = sorted((k, v) for k, v in weights.items() if v > 0)
    total = sum(v for _, v in items)
    r = rng.random() * total
    for k, v in items:
        r -= v
        if r < 0:
            return k
    return items[-1][0]


def deep_merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict) and not k.endswith("_map"):
            deep_merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


def set_dotted(d, key, value):
    parts = key.split(".")
    for p in parts[:-1]:
        d = d.setdefault(p, {})
    d[parts[-1]] = value


def get_dotted(d, key, default=None):
    for p in key.split("."):
        if not isinstance(d, dict) or p not in d:
            return default
        d = d[p]
    return d


class FileLock:
    """Cross-platform lock file (O_CREAT|O_EXCL) with stale-lock recovery."""

    def __init__(self, path, timeout=30.0, stale=30.0):
        self.path, self.timeout, self.stale, self.fd = path, timeout, stale, None

    def __enter__(self):
        deadline = time.time() + self.timeout
        delay = 0.002
        while True:
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self.fd, ("%d %f" % (os.getpid(), time.time())).encode())
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > self.stale:
                        os.remove(self.path)
                        continue
                except OSError:
                    pass
                if time.time() > deadline:
                    raise TimeoutError("could not lock %s" % self.path)
                time.sleep(delay)
                delay = min(delay * 1.5, 0.05)

    def __exit__(self, *a):
        try:
            os.close(self.fd)
        finally:
            try:
                os.remove(self.path)
            except OSError:
                pass


def data_file(name):
    return load_json(os.path.join(DATA, name), {})


# ============================================================================ phonology

IPA_DEFAULT = {"sh": "ʃ", "zh": "ʒ", "th": "θ", "dh": "ð", "kh": "x", "gh": "ɣ", "ng": "ŋ", "ch": "tʃ", "j": "dʒ",
               "y": "j", "rr": "r", "r": "ɾ", "ts": "ts", "'": "ʔ", "x": "x", "q": "q", "aa": "aː", "ee": "eː",
               "ii": "iː", "oo": "oː", "uu": "uː", "ae": "æ", "oe": "ø", "ai": "ai̯", "au": "au̯", "g": "ɡ"}
RUNES = "ᚠᚢᚦᚨᚱᚲᚷᚹᚺᚾᛁᛃᛇᛈᛉᛊᛏᛒᛖᛗᛚᛜᛞᛟᚪᚫᚣᛡᛠᚳᛣᛤᛥᛦᚬᚭᚮᚯᚰᚴᚵᚶᚸᚻᚼᚽᚿᛀᛂᛄᛅᛆᛋᛌᛍᛎᛐᛑᛓᛔᛕᛘᛙᛛᛝ"
VOWEL_CHARS = set("aeiouáéíóú")


class Phonology:
    def __init__(self, ph):
        self.ph = ph
        self.cons = {k: v for k, v in ph["consonants"].items() if v > 0}
        self.vows = {k: v for k, v in ph["vowels"].items() if v > 0}
        self.phonemes = sorted(set(self.cons) | set(self.vows), key=lambda x: (-len(x), x))
        self.onset_c = {c: w for c, w in self.cons.items() if c not in ph.get("onset_exclude", [])}
        self.coda_c = {c: w for c, w in self.cons.items() if c not in ph.get("coda_exclude", [])}
        self.onset_cl = self._clusters(ph.get("onset_clusters", []))
        self.coda_cl = self._clusters(ph.get("coda_clusters", []))
        self.templates = {t: w for t, w in ph["templates"].items() if w > 0}
        self.bans = [re.compile(b) for b in ph.get("bans", [])]
        self.allow_hiatus = bool(ph.get("allow_hiatus", False))
        self.no_gem = bool(ph.get("no_geminates", True))
        self.v_initial_ok = any(t.startswith("V") for t in self.templates)
        self.open_ok = any(t.endswith("V") for t in self.templates)
        self.ev = ph.get("epenthetic_vowel") or max(sorted(self.vows), key=lambda v: self.vows[v])
        self.ec = ph.get("epenthetic_consonant") or max(sorted(self.onset_c), key=lambda c: self.onset_c[c])
        self.ipa_map = dict(IPA_DEFAULT, **ph.get("ipa_map", {}))
        sc = ph.get("script_map") or {}
        self.script_map = sc
        self.script_inv = {v: k for k, v in sc.items()}

    def _clusters(self, lst):
        out = []
        for x in lst:
            t = self.tokenize(x)
            if t and len(t) == 2 and all(p in self.cons for p in t):
                out.append(tuple(t))
        return out

    def is_v(self, p):
        return p in self.vows

    def tokenize(self, form):
        out, i = [], 0
        form = form.lower()
        while i < len(form):
            for p in self.phonemes:
                if form.startswith(p, i):
                    out.append(p)
                    i += len(p)
                    break
            else:
                return None
        return out

    # --- validity
    def valid_onset(self, run, initial=False):
        if not run:
            return self.v_initial_ok
        if len(run) == 1:
            return run[0] in self.onset_c
        return len(run) == 2 and tuple(run) in self.onset_cl

    def valid_coda(self, run):
        if not run:
            return self.open_ok
        if len(run) == 1:
            return run[0] in self.coda_c
        return len(run) == 2 and tuple(run) in self.coda_cl

    def errors(self, form, phons=None):
        ph = phons if phons is not None else self.tokenize(form)
        if ph is None:
            return ["contains sounds outside the inventory"]
        if "".join(ph) != form.lower() or self.tokenize("".join(ph)) != ph:
            return ["ambiguous spelling (re-tokenizes differently)"]
        errs = []
        for b in self.bans:
            if b.search(form):
                errs.append("banned pattern /%s/" % b.pattern)
        if self.no_gem and any(ph[k] == ph[k + 1] for k in range(len(ph) - 1)):
            errs.append("geminate (doubled sound)")
        runs, cur, curv = [], [], None
        for p in ph:
            v = self.is_v(p)
            if curv is None or v == curv:
                cur.append(p)
            else:
                runs.append((curv, cur))
                cur = [p]
            curv = v
        if cur:
            runs.append((curv, cur))
        if not any(v for v, _ in runs):
            return errs + ["no vowel"]
        for k, (v, r) in enumerate(runs):
            if v:
                if len(r) > 1 and not self.allow_hiatus:
                    errs.append("vowel hiatus")
                continue
            if k == 0:
                if not self.valid_onset(r, True):
                    errs.append("bad onset '%s'" % "".join(r))
            elif k == len(runs) - 1:
                if not self.valid_coda(r):
                    errs.append("bad coda '%s'" % "".join(r))
            else:
                if not any(self.valid_coda(r[:s]) and self.valid_onset(r[s:]) for s in range(len(r) + 1)):
                    errs.append("bad cluster '%s'" % "".join(r))
        if runs[0][0] and not self.v_initial_ok:
            errs.append("vowel-initial word not allowed")
        if runs[-1][0] and not self.open_ok:
            errs.append("vowel-final word not allowed")
        return errs

    def ok(self, phons):
        return not self.errors("".join(phons), phons)

    # --- generation
    def _parse_tmpl(self, t):
        m = re.fullmatch(r"(C*)(V+)(C*)", t)
        return len(m.group(1)), len(m.group(2)), len(m.group(3))

    def gen_syllable(self, rng, tmpl, prev_v):
        o, v, c = self._parse_tmpl(tmpl)
        if o == 0 and prev_v is not None and (prev_v or True) and not self.allow_hiatus and prev_v:
            return None
        syl = []
        if o == 1:
            syl.append(weighted_choice(rng, self.onset_c))
        elif o == 2:
            if not self.onset_cl:
                return None
            syl += list(self.onset_cl[rng.randrange(len(self.onset_cl))])
        for _ in range(v):
            syl.append(weighted_choice(rng, self.vows))
        if c == 1:
            syl.append(weighted_choice(rng, self.coda_c))
        elif c == 2:
            if not self.coda_cl:
                return None
            syl += list(self.coda_cl[rng.randrange(len(self.coda_cl))])
        return syl

    def gen_root(self, rng, nsyl):
        for _ in range(40):
            out, prev_v = [], None
            good = True
            for _s in range(nsyl):
                for _t in range(10):
                    syl = self.gen_syllable(rng, weighted_choice(rng, self.templates), prev_v)
                    if syl:
                        break
                else:
                    good = False
                    break
                out += syl
                prev_v = self.is_v(out[-1])
            if good and self.ok(out):
                return out
        return None

    def gen_affix(self, rng, shapes):
        shape = weighted_choice(rng, shapes)
        out = []
        for ch in shape:
            out.append(weighted_choice(rng, self.vows) if ch == "V" else weighted_choice(rng, self.coda_c if out else self.onset_c))
        if self.no_gem and any(out[k] == out[k + 1] for k in range(len(out) - 1)):
            return None
        return out

    # --- joining with repair
    def join(self, a, b):
        if not a:
            return list(b)
        if not b:
            return list(a)
        cands = [a + b, a + [self.ev] + b]
        if self.is_v(a[-1]) and self.is_v(b[0]):
            cands = [a + b, a + [self.ec] + b, a[:-1] + b, a + b[1:], a + [self.ec] + b]
        else:
            cands += [a + [self.ec] + b, a + [self.ev, self.ec] + b, a[:-1] + b, a + b[1:]]
        for c in cands:
            if self.ok(c):
                return c
        return a + [self.ev] + b

    def repair(self, ph):
        """Make an arbitrary phoneme string valid by epenthesis (used for names/abbreviations)."""
        ph = [p for k, p in enumerate(ph) if not (k and self.no_gem and p == ph[k - 1])]
        for _ in range(30):
            if not ph:
                return [self.ev]
            if not any(self.is_v(p) for p in ph):
                ph = ph[:1] + [self.ev] + ph[1:]
            if self.ok(ph):
                return ph
            # find the first problem and insert
            fixed = False
            for k in range(len(ph) - 1):
                a, b = ph[k], ph[k + 1]
                if self.is_v(a) and self.is_v(b) and not self.allow_hiatus:
                    ph = ph[:k + 1] + [self.ec] + ph[k + 1:]
                    fixed = True
                    break
            if not fixed:
                runs, k = [], 0
                while k < len(ph):
                    if not self.is_v(ph[k]):
                        j = k
                        while j < len(ph) and not self.is_v(ph[j]):
                            j += 1
                        runs.append((k, j))
                        k = j
                    else:
                        k += 1
                for (s, e) in runs:
                    r = ph[s:e]
                    initial, final = s == 0, e == len(ph)
                    good = (self.valid_onset(r) if initial else self.valid_coda(r) if final else
                            any(self.valid_coda(r[:x]) and self.valid_onset(r[x:]) for x in range(len(r) + 1)))
                    if not good:
                        if final and len(r) == 1:
                            ph = ph + [self.ev]
                        else:
                            ph = ph[:s + 1] + [self.ev] + ph[s + 1:]
                        fixed = True
                        break
            if not fixed:
                if not self.v_initial_ok and self.is_v(ph[0]):
                    ph = [self.ec] + ph
                elif not self.open_ok and self.is_v(ph[-1]):
                    ph = ph + [weighted_choice(random.Random(0), self.coda_c)]
                else:
                    break
        return ph

    # --- analysis
    def syllabify(self, ph):
        nuclei = [k for k, p in enumerate(ph) if self.is_v(p)]
        if not nuclei:
            return [ph]
        sylls, start = [], 0
        for n_i, nk in enumerate(nuclei):
            if n_i == len(nuclei) - 1:
                sylls.append(ph[start:])
                break
            nxt = nuclei[n_i + 1]
            run = ph[nk + 1:nxt]
            split = len(run)
            for s in range(len(run) + 1):  # maximise onset
                if self.valid_coda(run[:s]) and (self.valid_onset(run[s:]) or not run[s:]):
                    split = s
                    break
            cut = nk + 1 + split
            sylls.append(ph[start:cut])
            start = cut
        return sylls

    def ipa(self, form):
        ph = self.tokenize(form)
        if not ph:
            return form
        sy = self.syllabify(ph)
        st = self.ph.get("stress", "penultimate")
        si = 0 if st == "initial" or len(sy) == 1 else (len(sy) - 1 if st == "final" else len(sy) - 2)
        out = []
        for k, s in enumerate(sy):
            t = "".join(self.ipa_map.get(p, p) for p in s)
            out.append(("ˈ" if k == si and len(sy) > 1 else "") + t)
        return ".".join(out)

    def script(self, form):
        if not self.script_map:
            return form
        ph = self.tokenize(form)
        if not ph:
            return form
        return "".join(self.script_map.get(p, p) for p in ph)

    def unscript(self, text):
        if not self.script_inv:
            return text
        return "".join(self.script_inv.get(ch, ch) for ch in text)


# ============================================================================ spec / recommendations

PRECISION_TIERS = ("low", "medium", "high")
DERIVATIONS = ["AGENT", "ABSTR", "PRIV", "PROP", "NMLZ", "VBLZ", "ADJZ", "PLACE", "INSTR", "COLL", "DIM", "AUG",
               "ADV", "COMP", "SUPL", "PASS", "INF", "ANTI", "POT"]
PREFIX_LABELS = {"ANTI"}


def recommend(culture="", traits=None):
    """Turn a culture description (keyword match) or explicit trait list into a draft answers dict."""
    T = data_file("traits.json")
    text = (culture or "").lower()
    if traits:
        chosen = [t for t in traits if t in T["traits"]]
    else:
        scores = []
        for name, tr in T["traits"].items():
            hits = sum(1 for kw in tr["keywords"] if re.search(r"\b%s\b" % re.escape(kw), text))
            if hits:
                scores.append((-hits, name))
        chosen = [n for _, n in sorted(scores)[:3]]
    base = copy.deepcopy(T["base"])
    ph = {k: base[k] for k in ("consonants", "vowels", "templates", "coda_exclude", "onset_exclude", "onset_clusters",
                               "coda_clusters", "bans", "allow_hiatus", "no_geminates", "stress", "script",
                               "root_syllables", "affix_shapes")}
    precision, sets, rationale, conflicts = 0, {}, [], []
    for name in chosen:
        tr = T["traits"][name]
        precision += tr.get("precision", 0)
        for field in ("consonants", "vowels", "templates", "root_syllables"):
            for k, dv in tr.get(field, {}).items():
                ph[field][k] = ph[field].get(k, 0) + dv
        for side, m in tr.get("affix_shapes", {}).items():
            for k, dv in m.items():
                ph["affix_shapes"].setdefault(side, {})
                ph["affix_shapes"][side][k] = ph["affix_shapes"][side].get(k, 0) + dv
        for field in ("onset_clusters", "coda_clusters"):
            for c in tr.get(field, []):
                if c not in ph[field]:
                    ph[field].append(c)
        for k, v in tr.get("set", {}).items():
            if k in sets and sets[k][1] != v:
                conflicts.append("%s: %s wants %r, %s wants %r (using %s)" % (k, sets[k][0], sets[k][1], name, v, name))
            sets[k] = (name, v)
        rationale += ["[%s] %s" % (name, r) for r in tr.get("rationale", [])]
    for field in ("consonants", "vowels", "templates", "root_syllables"):
        ph[field] = {k: v for k, v in ph[field].items() if v > 0}
    for side in ph["affix_shapes"]:
        ph["affix_shapes"][side] = {k: v for k, v in ph["affix_shapes"][side].items() if v > 0} or {"VC": 1}
    if any(t.startswith("CC") for t in ph["templates"]) and not ph["onset_clusters"]:
        ph["templates"] = {k: v for k, v in ph["templates"].items() if not k.startswith("CC")}
    if any(t.endswith("CC") for t in ph["templates"]) and not ph["coda_clusters"]:
        ph["templates"] = {k: v for k, v in ph["templates"].items() if not k.endswith("CC")}
    tier = "low" if precision <= -1 else ("high" if precision >= 2 else "medium")
    pt = T["precision_tiers"][tier]
    morph = {"typology": "agglutinative", "alignment": "nominative-accusative", "precision": tier,
             "cases": list(pt["cases"]), "numbers": list(pt["numbers"]),
             "plural_after_numerals": pt["plural_after_numerals"], "tenses": list(pt["tenses"]),
             "aspects": list(pt["aspects"]), "moods": ["IMP"], "evidentials": list(pt["evidentials"]),
             "agreement": pt["agreement"], "negation": "particle", "articles": "none", "copula": "verb",
             "gender_pronouns": pt["gender_pronouns"], "derivation": list(DERIVATIONS), "number_base": 10,
             "compound_head": "final", "compound_clip": False, "max_compound_syllables": 4, "affixes": {}}
    syn = {"word_order": "SOV", "time_first": True, "question": "particle_final", "wh_front": False}
    reg = {"levels": ["casual", "formal", "slang"], "formal": {"pronoun": True, "verb_affix": True},
           "abbreviation": "initials"}
    answers = {"culture": culture, "traits": chosen, "phonology": ph, "morphology": morph, "syntax": syn,
               "register": reg}
    for k, (_, v) in sets.items():
        if k == "morphology.cases_add":
            for c in v:
                if c not in morph["cases"]:
                    morph["cases"].append(c)
        elif k == "morphology.evidential_override":
            morph["evidentials"] = list(v)
        elif k == "morphology.tenses_override":
            morph["tenses"] = list(v)
        else:
            set_dotted(answers, k, v)
    fill_syntax_defaults(answers["syntax"])
    if morph["alignment"] == "ergative-absolutive":
        morph["cases"] = ["ABS", "ERG"] + [c for c in morph["cases"] if c not in ("NOM", "ACC", "ABS", "ERG")]
    rationale.append("[precision] Summed precision %+d -> %s: %s." % (precision, tier, pt["summary"]))
    if not chosen:
        rationale.append("No culture keywords matched; using neutral defaults. Name traits explicitly with --traits.")
    return {"traits": chosen, "precision": precision, "tier": tier, "answers": answers, "rationale": rationale,
            "conflicts": conflicts}


def fill_syntax_defaults(syn):
    wo = syn.get("word_order", "SOV").upper()
    syn["word_order"] = wo
    verb_final = wo.endswith("V")
    syn.setdefault("adposition", "postposition" if verb_final else "preposition")
    syn.setdefault("genitive", "before" if verb_final or wo == "SVO" else "after")
    syn.setdefault("adjective", "before" if verb_final else "after")
    syn.setdefault("numeral", "before")
    syn.setdefault("determiner", "before")
    syn.setdefault("modal_position", "after_verb" if verb_final else "before_verb")
    syn.setdefault("negation_position", "before_verb")
    syn.setdefault("question", "particle_final")
    syn.setdefault("wh_front", False)
    syn.setdefault("time_first", True)
    return syn


def affix_labels(spec):
    m = spec["morphology"]
    labels = []
    zero = set(m.get("zero", []))
    for c in m["cases"]:
        if c not in zero:
            labels.append(c)
    for n in m["numbers"]:
        if n not in zero:
            labels.append(n)
    if m.get("typology") == "fusional":
        for c in m["cases"]:
            if c not in zero:
                for n in m["numbers"]:
                    if n not in zero:
                        labels.append("%s.%s" % (c, n))
    labels += [t for t in m["tenses"] if t not in zero]
    labels += [a for a in m["aspects"] if a not in zero]
    labels += [x for x in m["moods"] if x not in zero]
    labels += [e for e in m["evidentials"] if e not in zero]
    if m.get("agreement") == "person":
        labels += [p for p in ("1SG", "2SG", "3SG", "1PL", "2PL", "3PL") if p not in zero]
    if m.get("negation") == "prefix":
        labels.append("NEG")
    if m.get("articles") == "definite_suffix":
        labels += ["DEF", "INDF"]
    labels += [d for d in m.get("derivation", []) if d not in labels]
    if spec.get("register", {}).get("formal", {}).get("verb_affix"):
        labels.append("HON")
    return labels


def build_spec(answers, slug=None):
    rec = recommend(answers.get("culture", ""), answers.get("traits"))
    spec = rec["answers"]
    spec["recommendation_rationale"] = rec["rationale"]
    ans = copy.deepcopy(answers)
    deep_merge(spec, ans)
    spec["name"] = answers.get("name") or (slug or "Conlang").title()
    spec["slug"] = slug or answers.get("slug") or slugify(spec["name"])
    fill_syntax_defaults(spec["syntax"])
    m = spec["morphology"]
    if m.get("alignment") == "ergative-absolutive":
        m["cases"] = ["ABS", "ERG"] + [c for c in m["cases"] if c not in ("NOM", "ACC", "ABS", "ERG")]
    zero = ["SG"]
    zero.append("ABS" if "ABS" in m["cases"] else "NOM")
    zero.append("PRS" if "PRS" in m["tenses"] else ("NPST" if "NPST" in m["tenses"] else m["tenses"][-1]))
    zero.append("3SG")
    m["zero"] = sorted(set(m.get("zero", []) + zero))
    ph = spec["phonology"]
    phon = Phonology(ph)
    # script map
    if ph.get("script") == "runic" and not ph.get("script_map"):
        inv = sorted(set(phon.cons) | set(phon.vows))
        ph["script_map"] = {p: RUNES[k % len(RUNES)] for k, p in enumerate(inv)}
        ph["script_separator"] = " "
    # affixes
    given = m.get("affixes", {}) or {}
    affixes, used = {}, set()
    for label in affix_labels(spec):
        if label in given and given[label] is not None:
            g = given[label]
            form = g["form"] if isinstance(g, dict) else g
            side = g.get("side") if isinstance(g, dict) else None
            affixes[label] = {"form": form, "side": side or ("prefix" if label in PREFIX_LABELS or label == "NEG" else "suffix")}
            used.add(form)
            continue
        side = "prefix" if (label in PREFIX_LABELS or label == "NEG") else "suffix"
        shapes = ph["affix_shapes"].get(side) or {"VC": 1}
        if m.get("typology") == "isolating" and label in m["cases"] + m["tenses"] + m["aspects"]:
            shapes = {"CV": 2, "CVC": 1}
        for attempt in range(400):
            rng = stable_rng(spec["slug"], "affix", label, attempt)
            f = phon.gen_affix(rng, shapes)
            if f and "".join(f) not in used:
                affixes[label] = {"form": "".join(f), "side": side}
                used.add("".join(f))
                break
    m["affixes"] = affixes
    spec["version"] = answers.get("version", "1.0.0")
    spec["engine_version"] = ENGINE_VERSION
    spec["created_at"] = spec.get("created_at") or now_iso()
    spec.setdefault("notes", {})
    return spec


# ============================================================================ grammatical vocabulary

GRAMMATICAL = {
    "CONJ": ["and", "or", "but", "so", "because", "if", "when", "while", "then", "until", "although", "that",
             "before", "after", "since", "unless"],
    "Q": ["who", "what", "where", "when", "why", "how", "which", "whose"],
    "MOD": ["can", "may", "must", "should"],
    "PART": ["Q", "not"],
}
PREP_CASES = {"of": ["GEN"], "to": ["ALL", "LOC"], "toward": ["ALL", "LOC"], "towards": ["ALL", "LOC"],
              "into": ["ALL", "LOC"], "onto": ["ALL", "LOC"], "for": ["BEN", "DAT"], "at": ["LOC"], "in": ["LOC"],
              "on": ["LOC"], "inside": ["LOC"], "from": ["ABL"], "out": ["ABL"], "off": ["ABL"],
              "with": ["INS", "COM"], "by": ["INS"]}
PERSON_PREPS_TO = ["DAT", "ALL"]
ENGLISH_PREP_FOR_CASE = {"GEN": "of", "DAT": "to", "LOC": "at", "INS": "with", "ABL": "from", "ALL": "to",
                         "COM": "with", "BEN": "for", "ACC": "", "NOM": "", "ERG": "", "ABS": ""}
NUM_NAMES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
             "twelve", "thirteen", "fourteen", "fifteen", "sixteen"]
NAME_MAP = [("tch", ["ch", "tsh", "t"]), ("sch", ["sh", "s"]), ("sh", ["sh", "s", "ch"]), ("ch", ["ch", "kh", "k", "sh"]),
            ("th", ["th", "t", "d"]), ("ph", ["f", "p"]), ("gh", ["gh", "g"]), ("kh", ["kh", "k"]), ("ck", ["k"]),
            ("ng", ["ng", "n"]), ("qu", ["kw", "k"]), ("zh", ["zh", "z", "j"]), ("oo", ["uu", "u"]),
            ("ee", ["ii", "i"]), ("ou", ["au", "u"]), ("ai", ["ai", "e", "a"]), ("a", ["a", "e", "o"]),
            ("e", ["e", "i", "a"]), ("i", ["i", "e"]), ("o", ["o", "u", "a"]), ("u", ["u", "o"]),
            ("y", ["y", "i", "e"]), ("b", ["b", "p", "m"]), ("c", ["k", "s"]), ("d", ["d", "t"]),
            ("f", ["f", "v", "p", "b"]), ("g", ["g", "k", "gh"]), ("h", ["h", "kh", "gh", ""]),
            ("j", ["j", "zh", "y", "ch", "z", "g"]), ("k", ["k", "g", "q", "kh"]), ("l", ["l", "r", "n"]),
            ("m", ["m", "n", "b"]), ("n", ["n", "m"]), ("p", ["p", "b", "f"]), ("q", ["q", "k"]),
            ("r", ["r", "rr", "l"]), ("s", ["s", "z", "sh", "ts"]), ("t", ["t", "d", "ts"]),
            ("v", ["v", "f", "b", "w"]), ("w", ["w", "v", "u", ""]), ("x", ["ks", "k", "kh", "s"]),
            ("z", ["z", "s", "ts"]), ("'", ["'", ""])]


class NeedsWrite(Exception):
    """Raised during a read-only translation pass when a new word must be coined."""


def gloss_label(g):
    if g == "i":
        return "I"
    g = re.sub(r"\s*\((.*?)\)", lambda m: "." + m.group(1).upper().replace(" ", "."), g)
    return g.replace(" ", ".")


# ============================================================================ the Language

class Translation(dict):
    """dict with attribute access: .native .romanized .ipa .gloss .new_words"""
    __getattr__ = dict.get


class Language:
    """One language folder: spec.json, lexicon.json, decomp.json, english_extra.json, review_queue.json, CHANGELOG.md"""

    def __init__(self, path):
        self.dir = os.path.abspath(path)
        self.spec_path = os.path.join(self.dir, "spec.json")
        self.lex_path = os.path.join(self.dir, "lexicon.json")
        self.lock_path = os.path.join(self.dir, ".lexicon.lock")
        self._tlock = threading.RLock()
        self._txn_depth = 0
        self._lex_sig = None
        self._spec_sig = None
        self._load_all()

    @classmethod
    def load(cls, path):
        if not os.path.exists(os.path.join(path, "spec.json")) and os.path.exists(os.path.join(DEFAULT_LANG_ROOT, path, "spec.json")):
            path = os.path.join(DEFAULT_LANG_ROOT, path)
        if not os.path.exists(os.path.join(path, "spec.json")):
            raise FileNotFoundError("no spec.json in %s" % path)
        return cls(path)

    # ------------------------------------------------------------------ loading
    def _sig(self, p):
        try:
            st = os.stat(p)
            return (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            return None

    def _load_all(self):
        self.spec = load_json(self.spec_path)
        self._spec_sig = self._sig(self.spec_path)
        self.slug = self.spec["slug"]
        self.ph = Phonology(self.spec["phonology"])
        self.m = self.spec["morphology"]
        self.syn = self.spec["syntax"]
        self.reg = self.spec.get("register", {})
        self.affixes = self.m.get("affixes", {})
        self.zero = set(self.m.get("zero", []))
        self.decomp = dict(data_file("decomp.json"))
        self.decomp.update(load_json(os.path.join(self.dir, "decomp.json"), {}))
        self.decomp.pop("_about", None)
        self.slang_table = dict(data_file("slang.json"))
        self.slang_table.pop("_about", None)
        self.english_extra = load_json(os.path.join(self.dir, "english_extra.json"), {})
        self.en = English(self.english_extra)
        self._load_lexicon()

    def _load_lexicon(self):
        self.lex = load_json(self.lex_path, None) or {"format": "conlang-lexicon/1", "slug": self.spec["slug"],
                                                      "revision": 0, "entries": {}, "idioms": {}, "slang": {}}
        self.lex.setdefault("idioms", {})
        self.lex.setdefault("slang", {})
        self._lex_sig = self._sig(self.lex_path)
        self._index()

    def _index(self):
        self.by_key, self.by_gloss, self.by_form = {}, {}, {}
        for eid, e in self.lex["entries"].items():
            self._index_entry(e)

    def _index_entry(self, e):
        self.by_key[(e["gloss"], e["pos"])] = e["id"]
        self.by_gloss.setdefault(e["gloss"], [])
        if e["id"] not in self.by_gloss[e["gloss"]]:
            self.by_gloss[e["gloss"]].append(e["id"])
        for f in [e["form"]] + e.get("aliases", []):
            lst = self.by_form.setdefault(f, [])
            if e["id"] not in lst:
                lst.append(e["id"])

    def refresh(self):
        """Reload from disk if another process/thread changed the files."""
        if self._sig(self.spec_path) != self._spec_sig:
            self._load_all()
        elif self._sig(self.lex_path) != self._lex_sig:
            self._load_lexicon()

    @contextlib.contextmanager
    def transaction(self, log=None):
        """Exclusive write section: thread lock + lock file, fresh reload, atomic save."""
        with self._tlock:
            if self._txn_depth:
                self._txn_depth += 1
                try:
                    yield
                finally:
                    self._txn_depth -= 1
                return
            with FileLock(self.lock_path):
                self._txn_depth = 1
                try:
                    if self._sig(self.spec_path) != self._spec_sig:
                        self._load_all()
                    else:
                        self._load_lexicon()
                    self._dirty = False
                    self._log = []
                    yield
                    if self._dirty:
                        self._save()
                    for line in self._log:
                        self._changelog(line)
                finally:
                    self._txn_depth = 0

    def _save(self):
        self.lex["revision"] = int(self.lex.get("revision", 0)) + 1
        self.lex["updated_at"] = now_iso()
        self.lex["spec_version"] = self.spec.get("version")
        atomic_write_json(self.lex_path, self.lex)
        self._lex_sig = self._sig(self.lex_path)
        atomic_write_json(os.path.join(self.dir, "review_queue.json"), {"language": self.slug,
                                                                         "revision": self.lex["revision"],
                                                                         "items": self.queue()})

    def _save_spec(self):
        atomic_write_json(self.spec_path, self.spec)
        self._spec_sig = self._sig(self.spec_path)

    def _changelog(self, line):
        p = os.path.join(self.dir, "CHANGELOG.md")
        new = not os.path.exists(p)
        with open(p, "a", encoding="utf-8") as f:
            if new:
                f.write("# %s changelog\n\n" % self.spec.get("name", self.slug))
            f.write("- %s v%s - %s\n" % (now_iso(), self.spec.get("version"), line))

    def log(self, line):
        if self._txn_depth:
            self._log.append(line)
        else:
            self._changelog(line)

    # ------------------------------------------------------------------ lookup
    def find(self, gloss, pos=None):
        gloss = norm_gloss(gloss)
        if pos:
            eid = self.by_key.get((gloss, pos))
            return self.lex["entries"].get(eid) if eid else None
        ids = self.by_gloss.get(gloss, [])
        return self.lex["entries"][ids[0]] if ids else None

    def get(self, ref, pos=None):
        if ref in self.lex["entries"]:
            return self.lex["entries"][ref]
        return self.find(ref, pos)

    def entries_by_form(self, form):
        return [self.lex["entries"][i] for i in self.by_form.get(form.lower(), [])]

    # ------------------------------------------------------------------ coining
    def _nsyl(self, gloss, pos, attempt):
        if pos in ("PRON", "DET", "CONJ", "PART", "ADP", "Q", "MOD"):
            return 1 if attempt < 150 else 2
        w = dict(self.spec["phonology"].get("root_syllables", {"1": 1, "2": 1}))
        if attempt > 200:
            w = {"2": 1, "3": 1}
        return int(weighted_choice(stable_rng(self.slug, "nsyl", gloss, pos, attempt), w))

    def _taken(self, form):
        return form in self.by_form or any(a["form"] == form for a in self.affixes.values())

    def _root_form(self, gloss, pos, salt=""):
        for attempt in range(600):
            rng = stable_rng(self.slug, "root", gloss, pos, salt, attempt)
            ph = self.ph.gen_root(rng, self._nsyl(gloss, pos, attempt))
            if ph and not self._taken("".join(ph)):
                return "".join(ph)
        raise RuntimeError("could not coin a root for %r - phonology too small?" % gloss)

    def _affix(self, label):
        a = self.affixes.get(label)
        return a if a and a.get("form") else None

    def _apply(self, ph, label):
        a = self._affix(label)
        if not a:
            return ph
        af = self.ph.tokenize(a["form"]) or []
        return self.ph.join(af, ph) if a["side"] == "prefix" else self.ph.join(ph, af)

    def _plan(self, gloss, pos, depth):
        """Decide how to build a new word: decomposition table, cross-POS derivation, English morphology,
        English compound split, multiword gloss. Returns None for a fresh root."""
        if depth > 3:
            return None
        d = self.decomp.get(gloss)
        if d and (not d.get("pos") or d["pos"] == pos):
            if d.get("only_if") == "precision_high" and self.m.get("precision") != "high":
                d = None
        else:
            d = None
        if d:
            return self._plan_from_parts(d["parts"], "decomposition table", d.get("note"))
        # cross-POS derivation from an existing entry with the same gloss
        content = ("N", "V", "ADJ", "ADV")
        if pos in content:
            for other in content:
                if other == pos:
                    continue
                e = self.find(gloss, other)
                if e:
                    lab = {"N": "NMLZ", "V": "VBLZ", "ADJ": "ADJZ", "ADV": "ADV"}[pos]
                    if self._affix(lab):
                        return {"parts": [(gloss, other)], "suffixes": [lab], "prefixes": [],
                                "how": "%s from existing %s" % (lab, other)}
        if " " in gloss:
            words = [w for w in gloss.split() if w not in ("of", "the", "a", "an", "out", "my", "to")]
            if len(words) > 1:
                return {"parts": [(w, self._en_pos(w)) for w in words], "suffixes": [], "prefixes": [],
                        "how": "compound of gloss words"}
        w = gloss
        if not re.fullmatch(r"[a-z]+(-[a-z]+)?", w):
            return None
        if "-" in w:
            a, b = w.split("-", 1)
            return {"parts": [(a, self._en_pos(a)), (b, self._en_pos(b))], "suffixes": [], "prefixes": [],
                    "how": "hyphenated compound"}
        en = self.en
        if w not in en.no_analysis:
            rules = [("er", "V", "AGENT"), ("or", "V", "AGENT"), ("ist", "N", "AGENT"), ("ness", "ADJ", "ABSTR"),
                     ("less", "N", "PRIV"), ("ful", "N", "PROP"), ("ship", "N", "ABSTR"), ("hood", "N", "ABSTR"),
                     ("dom", "ADJ", "ABSTR"), ("ment", "V", "NMLZ"), ("tion", "V", "NMLZ"), ("able", "V", "POT"),
                     ("ling", "N", "DIM")]
            for suf, need, lab in rules:
                if w.endswith(suf) and len(w) - len(suf) >= 3:
                    st = w[:-len(suf)]
                    cands = [st, st + "e", st[:-1] if len(st) > 2 and st[-1] == st[-2] else None,
                             st[:-1] + "y" if st.endswith("i") else None, st + "te" if suf == "tion" else None]
                    for c in cands:
                        if c and en.has(c, need) and self._affix(lab):
                            return {"parts": [(c, need)], "suffixes": [lab], "prefixes": [],
                                    "how": "English -%s -> %s" % (suf, lab)}
            if pos == "ADV" and w.endswith("ly"):
                for c in (w[:-2], w[:-3] + "y", w[:-2] + "e"):
                    if en.has(c, "ADJ"):
                        return {"parts": [(c, "ADJ")], "suffixes": ["ADV"], "prefixes": [], "how": "English -ly"}
            if w.startswith("un") and en.has(w[2:]) and not en.has(w) and self._affix("ANTI"):
                return {"parts": [(w[2:], en.primary_pos(w[2:]))], "suffixes": [], "prefixes": ["ANTI"],
                        "how": "English un- -> ANTI"}
        if not en.has(w):
            for k in range(3, len(w) - 2):
                a, b = w[:k], w[k:]
                pa, pb = en.primary_pos(a), en.primary_pos(b)
                if pa in ("N", "V", "ADJ") and pb in ("N", "V", "ADJ"):
                    return {"parts": [(a, pa), (b, pb)], "suffixes": [], "prefixes": [],
                            "how": "English compound %s+%s" % (a, b)}
        return None

    def _plan_from_parts(self, parts, how, note=None):
        lex_parts, pre, suf = [], [], []
        for k, p in enumerate(parts):
            if p.startswith("+"):
                lab = p[1:]
                if not self._affix(lab):
                    continue
                (pre if (k == 0 or self.affixes[lab]["side"] == "prefix") else suf).append(lab)
            else:
                g, _, ps = p.partition(":")
                lex_parts.append((norm_gloss(g), ps or self._en_pos(g)))
        if not lex_parts:
            return None
        return {"parts": lex_parts, "suffixes": suf, "prefixes": pre, "how": how, "note": note}

    def _en_pos(self, w):
        p = self.en.primary_pos(w)
        if w in PRONOUNS:
            return "PRON"
        if w in GRAMMATICAL["Q"]:
            return "Q"
        if w in ("not", "no") and p is None:
            return "PART"
        return p if p in ("N", "V", "ADJ", "ADV", "INTJ", "NUM") else "N"

    def _build(self, part_entries, plan, variant=0):
        phs = [self.ph.tokenize(e["form"]) for e in part_entries]
        if self.m.get("compound_head", "final") == "initial" and len(phs) > 1:
            phs = list(reversed(phs))
            head_i = 0
        else:
            head_i = len(phs) - 1
        total = sum(len(self.ph.syllabify(p)) for p in phs)
        clip = self.m.get("compound_clip") and total > int(self.m.get("max_compound_syllables", 4)) and len(phs) > 1
        if variant == 2:
            clip = not clip
        if clip:
            phs = [p if k == head_i else self.ph.syllabify(p)[0] for k, p in enumerate(phs)]
        out = []
        for k, p in enumerate(phs):
            if k and variant == 1:
                out = self.ph.join(out + [self.ph.ev], p) if not self.ph.is_v(out[-1]) else self.ph.join(out + [self.ph.ec], p)
            else:
                out = self.ph.join(out, p)
        for lab in plan["suffixes"]:
            out = self._apply(out, lab)
        for lab in reversed(plan["prefixes"]):
            out = self._apply(out, lab)
        return "".join(out)

    def ensure(self, gloss, pos, ctx=None, fresh=False, depth=0, register=None):
        """Return the entry for (gloss,pos), coining (and saving) it if missing."""
        gloss = norm_gloss(gloss)
        e = self.find(gloss, pos)
        if e and not fresh:
            return e
        if ctx is not None and ctx.get("readonly"):
            raise NeedsWrite(gloss)
        ctx = ctx if ctx is not None else {"new": [], "status": "provisional", "created_by": "cli"}
        with self.transaction():
            e = self.find(gloss, pos)
            if e and not fresh:
                return e
            plan = None if fresh else self._plan(gloss, pos, depth)
            form, ety = None, None
            if plan:
                parts = [self.ensure(g, p, ctx, depth=depth + 1) for g, p in plan["parts"]]
                for variant in (0, 1, 2):
                    f = self._build(parts, plan, variant)
                    if not self._taken(f) and self.ph.ok(self.ph.tokenize(f) or ["?"]):
                        form = f
                        break
                if form:
                    ety = {"type": "derived" if len(parts) == 1 else "compound", "parts": [p["id"] for p in parts],
                           "part_glosses": [p["gloss"] for p in parts], "prefixes": plan["prefixes"],
                           "suffixes": plan["suffixes"], "how": plan["how"]}
                    if plan.get("note"):
                        ety["note"] = plan["note"]
            if form is None:
                form = self._root_form(gloss, pos, salt="fresh" if fresh else "")
                ety = {"type": "root", "how": "fresh root" if not plan else "fresh root (compound collided)"}
            return self._add_entry(gloss, pos, form, ety, ctx, register=register)

    def _add_entry(self, gloss, pos, form, ety, ctx, register=None, sense=None):
        eid = entry_id(gloss, pos)
        old = self.lex["entries"].get(eid)
        e = {"id": eid, "gloss": gloss, "pos": pos, "form": form, "ipa": self.ph.ipa(form),
             "etymology": ety, "register": register or ctx.get("register") or "neutral",
             "status": ctx.get("status", "provisional"), "created_at": now_iso(),
             "created_by": ctx.get("created_by", "runtime"), "source": ctx.get("source"),
             "speaker": ctx.get("speaker"), "aliases": [], "rev": 0, "spec_version": self.spec.get("version")}
        if sense:
            e["sense"] = sense
        if old:  # fresh re-coin of existing gloss: keep the old form as alias
            e["aliases"] = sorted(set(old.get("aliases", []) + [old["form"]]) - {form})
            e["rev"] = old.get("rev", 0) + 1
            e["history"] = old.get("history", []) + [{"at": now_iso(), "from": old["form"], "to": form, "reason": "re-rooted"}]
        self.lex["entries"][eid] = e
        self._index_entry(e)
        self._dirty = True
        ctx.setdefault("new", []).append(e)
        return e

    # ------------------------------------------------------------------ grammatical words
    def pron_gloss(self, lemma, register):
        if lemma == "you" and register == "formal" and self.reg.get("formal", {}).get("pronoun"):
            return "you (formal)"
        if lemma in ("he", "she", "it") and not self.m.get("gender_pronouns", True):
            return "he/she/it"
        return lemma

    def number_entries(self, n, ctx):
        base = int(self.m.get("number_base", 10))
        def digit(d):
            return self.ensure(NUM_NAMES[d] if d < len(NUM_NAMES) else str(d), "NUM", ctx)
        def power(k):
            if base == 10 and k in (1, 2, 3):
                return self.ensure({1: "ten", 2: "hundred", 3: "thousand"}[k], "NUM", ctx)
            if k == 1:
                return self.ensure(NUM_NAMES[base] if base < len(NUM_NAMES) else "base", "NUM", ctx)
            return self.ensure("%d^%d" % (base, k), "NUM", ctx)
        if n == 0:
            return [digit(0)]
        digits, x = [], int(n)
        while x:
            digits.append(x % base)
            x //= base
        parts = []
        for k in range(len(digits) - 1, -1, -1):
            d = digits[k]
            if not d:
                continue
            if k == 0:
                parts.append(digit(d))
            else:
                if d > 1:
                    parts.append(digit(d))
                parts.append(power(k))
        return parts

    def transliterate(self, name):
        s, out, i = name.lower(), [], 0
        while i < len(s):
            for key, opts in NAME_MAP:
                if s.startswith(key, i):
                    for o in opts:
                        if o == "":
                            break
                        t = self.ph.tokenize(o)
                        if t and (len(t) == 1 or o in ("ks", "kw", "tsh")):
                            out += t
                            break
                    i += len(key)
                    break
            else:
                i += 1
        ph = self.ph.repair(out)
        f = "".join(ph)
        return f[:1].upper() + f[1:]

    # ------------------------------------------------------------------ slang & idioms
    def slang_def(self, abbr):
        d = self.lex.get("slang", {}).get(abbr) or self.slang_table.get(abbr)
        if not d:
            return None
        parts = d["parts"]
        for t in self.spec.get("traits", []):
            if t in d.get("overrides", {}):
                parts = d["overrides"][t]
                break
        return {"expansion": d.get("expansion", abbr), "parts": parts}

    def abbreviate(self, part_entries, allow=None):
        rule = self.reg.get("abbreviation", "initials")
        phs = [self.ph.tokenize(e["form"]) for e in part_entries]
        if rule == "none" or not phs:
            return None
        if rule == "initials":
            raw = [p[0] for p in phs]
        elif rule == "first_syllables":
            raw = []
            for p in phs:
                raw = self.ph.join(raw, self.ph.syllabify(p)[0])
        else:  # clip
            first = self.ph.syllabify(phs[0])[0]
            raw = first + [p[0] for p in phs[1:]]
        ph = self.ph.repair(list(raw))
        f = "".join(ph)
        if f == allow:
            return f
        k = 0
        while self._taken(f) and k < 6:
            src = phs[-1]
            extra = src[min(k + 1, len(src) - 1)]
            ph = self.ph.repair(ph + [extra])
            f = "".join(ph)
            k += 1
        if self._taken(f):
            return None
        return f

    def ensure_slang(self, abbr, ctx):
        abbr = abbr.lower()
        e = self.find(abbr, "INTJ")
        if e and e.get("register") == "slang":
            return e, self.get(e["etymology"].get("full")) if e["etymology"].get("full") else None
        d = self.slang_def(abbr)
        if not d:
            return None, None
        if ctx.get("readonly"):
            raise NeedsWrite(abbr)
        with self.transaction():
            parts = [self.ensure(p, self._en_pos(p), ctx) for p in d["parts"]]
            full = self.find(d["expansion"], "INTJ")
            if not full:
                plan = {"parts": [], "suffixes": [], "prefixes": [], "how": "slang concept"}
                form = self._build(parts, plan) if len(parts) > 1 else parts[0]["form"]
                if self._taken(form) and len(parts) > 1:
                    form = self._build(parts, plan, 1)
                if self._taken(form):
                    form = self._root_form(d["expansion"], "INTJ")
                full = self._add_entry(d["expansion"], "INTJ", form,
                                       {"type": "compound", "parts": [p["id"] for p in parts],
                                        "part_glosses": [p["gloss"] for p in parts], "how": "slang concept (full form)"},
                                       ctx, register="casual")
            short = self.abbreviate(parts, allow=full["form"]) if len(parts) > 1 or self.reg.get("abbreviation") == "clip" else None
            if not short:
                short = full["form"]
            if short:
                e = self._add_entry(abbr, "INTJ", short, {"type": "abbrev", "full": full["id"],
                                                          "rule": self.reg.get("abbreviation"),
                                                          "how": "%s of '%s'" % (self.reg.get("abbreviation"), full["gloss"])},
                                    ctx, register="slang")
            else:
                e = full
            return e, full

    def phrases(self):
        ph = {}
        for key, idm in self.lex.get("idioms", {}).items():
            ph[tuple(key.split())] = ("PHRASE", "idiom:" + key)
        for abbr in set(self.slang_table) | set(self.lex.get("slang", {})):
            ph[(abbr,)] = ("SLANG", abbr)
            d = self.slang_def(abbr)
            if d and " " in d["expansion"]:
                key = tuple(t["low"] for t in self.en.tokenize(d["expansion"]))
                ph.setdefault(key, ("SLANG", abbr + "#full"))
        return ph

    # ------------------------------------------------------------------ translation
    def translate(self, text, register="casual", speaker_id=None, debug=False):
        """English -> language. Deterministic, no AI. Coins + saves unknown words (status=provisional)."""
        text = (text or "").strip()
        if register not in ("casual", "formal", "slang"):
            register = "casual"
        self.refresh()
        try:
            return self._translate(text, register, speaker_id, debug, {"readonly": True, "new": []})
        except NeedsWrite:
            ctx = {"new": [], "status": "provisional", "created_by": "runtime", "source": text[:500],
                   "speaker": speaker_id}
            with self.transaction():
                return self._translate(text, register, speaker_id, debug, ctx)

    def _translate(self, text, register, speaker, debug, ctx):
        sents = self.en.parse(text, self.phrases())
        out_words, notes, parses = [], [], []
        for s in sents:
            words = self._realize_sentence(s, register, ctx)
            out_words.append(words)
            if debug:
                parses.append(s)
        native, rom, ipa, gloss, inter = [], [], [], [], []
        for words in out_words:
            sw = [w for w in words if w.get("form")]
            if not sw:
                continue
            punct = words[-1].get("punct", "") if words and "punct" in words[-1] else ""
            forms = [w["form"] for w in sw]
            romf = list(forms)
            romf[0] = romf[0][:1].upper() + romf[0][1:]
            sep = self.spec["phonology"].get("script_separator", " ")
            native.append(sep.join(self.ph.script(f.lower()) for f, w in zip(forms, sw)) + punct)
            rom.append(" ".join(romf) + punct)
            ipa.append(" ".join(self.ph.ipa(f.lower()) for f, w in zip(forms, sw)))
            gloss.append(" ".join(w["gloss"] for w in sw))
            inter.append([{"native": w["form"], "gloss": w["gloss"], "english": w.get("en", "")} for w in sw])
        new = [{"id": e["id"], "gloss": e["gloss"], "pos": e["pos"], "form": e["form"],
                "how": (e["etymology"] or {}).get("how"), "parts": (e["etymology"] or {}).get("part_glosses")}
               for e in ctx.get("new", [])]
        r = Translation(language=self.slug, version=self.spec.get("version"), revision=self.lex.get("revision"),
                        input=text, register=register, native=" ".join(native), romanized=" ".join(rom),
                        ipa=" ".join("/%s/" % x for x in ipa), gloss=" // ".join(gloss), interlinear=inter,
                        new_words=new, speaker_id=speaker)
        if debug:
            r["parse"] = parses
        return r

    def _w(self, entry, en="", pre=(), suf=(), label=None):
        ph = self.ph.tokenize(entry["form"]) if isinstance(entry, dict) else self.ph.tokenize(entry)
        lab = label or gloss_label(entry["gloss"])
        labels_pre, labels_suf = [], []
        for l in suf:
            if l in self.zero or not self._affix(l):
                continue
            ph = self._apply(ph, l)
            labels_suf.append(l)
        for l in reversed(list(pre)):
            if not self._affix(l):
                continue
            ph = self._apply(ph, l)
            labels_pre.insert(0, l)
        return {"form": "".join(ph), "gloss": "-".join(labels_pre + [lab] + labels_suf), "en": en}

    def _particle(self, gloss, pos, ctx, en=""):
        return self._w(self.ensure(gloss, pos, ctx), en or gloss)

    def _case_affix(self, case, plural_label):
        """Return suffix label list for case+number honoring typology."""
        labs = []
        if self.m.get("typology") == "fusional" and plural_label and case and case not in self.zero:
            fl = "%s.%s" % (case, plural_label)
            if self._affix(fl):
                return [fl]
        if plural_label:
            labs.append(plural_label)
        if case and self.m.get("typology") != "isolating":
            labs.append(case)
        return labs

    def resolve_case(self, prep, np):
        cases = self.m["cases"]
        person = np.get("hpos") in ("PRON", "PROPN") or (np.get("head") in self.en.person_nouns)
        order = list(PREP_CASES.get(prep, []))
        if prep == "with":
            order = ["COM", "INS"] if person else ["INS", "COM"]
        if prep in ("to", "toward", "towards") and person:
            order = PERSON_PREPS_TO
        for c in order:
            if c in cases:
                return c, None
        return None, prep

    def _np(self, np, case, ctx, register, en_hint=""):
        """Realize a noun phrase -> list of words."""
        if np is None:
            return []
        if np.get("hpos") == "COORD":
            out = []
            for k, sub in enumerate(np["coord"]):
                if k:
                    out.append(self._particle(np.get("coord_conj", "and"), "CONJ", ctx))
                out += self._np(sub, case, ctx, register)
            if np.get("of"):
                out = self._attach_gen(out, np["of"], ctx, register)
            return out
        h, hp = np["head"], np.get("hpos")
        en = np.get("text") or h
        plural_label = None
        nums = self.m["numbers"]
        if np.get("plural") and hp in ("N", "ADJ", "QUANT", "PROPN"):
            if np.get("num") == 2 and "DU" in nums:
                plural_label = "DU"
            elif "both" in np.get("quant", []) and "DU" in nums:
                plural_label = "DU"
            elif "PL" in nums and (np.get("num") in (None, 1) or self.m.get("plural_after_numerals")):
                plural_label = "PL"
        isolating_case = self.m.get("typology") == "isolating" and case and case not in self.zero
        suf = []
        if hp == "PRON":
            e = self.ensure(self.pron_gloss(h, register), "PRON", ctx)
            head = self._w(e, en, suf=self._case_affix(case, None))
        elif hp == "PROPN":
            form = self.transliterate(h)
            head = {"form": form, "gloss": h, "en": h, "name": True}
            if case and case not in self.zero and not isolating_case:
                ph = self.ph.tokenize(form.lower())
                if ph:
                    for l in self._case_affix(case, None):
                        ph = self._apply(ph, l)
                    head = {"form": form[:1] + "".join(ph)[1:], "gloss": h + "".join("-" + l for l in self._case_affix(case, None) if self._affix(l)), "en": h, "name": True}
        elif hp == "NUM":
            parts = self.number_entries(int(float(h)), ctx)
            ph = []
            for p in parts:
                ph = self.ph.join(ph, self.ph.tokenize(p["form"]))
            for l in self._case_affix(case, None):
                if l not in self.zero:
                    ph = self._apply(ph, l)
            head = {"form": "".join(ph), "gloss": h + "".join("-" + l for l in self._case_affix(case, None) if self._affix(l) and l not in self.zero), "en": h}
        elif hp == "WH":
            e = self.ensure(h, "Q", ctx)
            head = self._w(e, h, suf=self._case_affix(case, None))
        else:
            pos = "ADJ" if hp == "ADJ" else ("DET" if hp == "QUANT" else "N")
            g = h
            if np.get("mods") and hp == "N":
                g = " ".join(np["mods"] + [h])
            e = self.ensure(g, pos, ctx)
            labs = []
            if np.get("det") in ("DEF", "INDF") and self.m.get("articles") == "definite_suffix":
                labs.append(np["det"])
            labs += self._case_affix(case, plural_label)
            head = self._w(e, h, suf=labs)
        words = [head]
        # modifiers
        mods_before, mods_after = [], []
        adj_after = self.syn.get("adjective") == "after"
        for a in np.get("adjs", []):
            if a["pos"] == "ADV":
                w = self._w(self.ensure(a["lemma"], "ADV", ctx), a["lemma"])
            else:
                deg = [a["degree"]] if a.get("degree") else []
                w = self._w(self.ensure(a["lemma"], "ADJ", ctx), a["lemma"], suf=deg)
            (mods_after if adj_after else mods_before).append(w)
        if np.get("num") is not None and hp != "NUM":
            parts = self.number_entries(int(np["num"]), ctx)
            ph = []
            for p in parts:
                ph = self.ph.join(ph, self.ph.tokenize(p["form"]))
            w = {"form": "".join(ph), "gloss": str(np["num"]), "en": str(np["num"])}
            (mods_before if self.syn.get("numeral", "before") == "before" else mods_after).insert(0, w)
        for q in np.get("quant", []):
            w = self._w(self.ensure(q, "DET", ctx), q)
            (mods_before if self.syn.get("determiner", "before") == "before" else mods_after).insert(0, w)
        if np.get("det") in ("this", "that"):
            w = self._w(self.ensure(np["det"], "DET", ctx), np["det"])
            (mods_before if self.syn.get("determiner", "before") == "before" else mods_after).insert(0, w)
        elif np.get("det") in ("DEF", "INDF") and self.m.get("articles") == "particles":
            w = self._w(self.ensure("the" if np["det"] == "DEF" else "a", "DET", ctx), "the")
            mods_before.insert(0, w)
        words = mods_before + words + mods_after
        if isolating_case:
            cw = {"form": self.affixes[case]["form"], "gloss": case, "en": ""} if self._affix(case) else None
            if cw:
                words = words + [cw] if self.syn.get("adposition") == "postposition" else [cw] + words
        if np.get("poss"):
            words = self._attach_gen(words, np["poss"], ctx, register)
        if np.get("of"):
            words = self._attach_gen(words, np["of"], ctx, register)
        return words

    def _attach_gen(self, words, owner, ctx, register):
        if "GEN" in self.m["cases"]:
            gw = self._np(owner, "GEN", ctx, register)
        else:
            gw = self._np(owner, None, ctx, register)
            adp = self._particle("of", "ADP", ctx)
            gw = gw + [adp] if self.syn.get("adposition") == "postposition" else [adp] + gw
        return gw + words if self.syn.get("genitive", "before") == "before" else words + gw

    def _pp(self, prep, np, ctx, register):
        case, adp = self.resolve_case(prep, np)
        if np.get("hpos") == "WH":
            return [self._w(self.ensure(np["head"], "Q", ctx), np["head"])]
        words = self._np(np, case, ctx, register)
        if adp:
            aw = self._particle(adp, "ADP", ctx)
            words = words + [aw] if self.syn.get("adposition") == "postposition" else [aw] + words
        return words

    def _agr(self, subj):
        if subj is None:
            return None
        if subj.get("hpos") == "PRON":
            return {"I": "1SG", "we": "1PL", "you": "2SG", "you (plural)": "2PL", "they": "3PL"}.get(subj["head"], "3SG")
        if subj.get("hpos") == "COORD" or subj.get("plural"):
            return "3PL"
        return "3SG"

    def _verb(self, lemma, cl, ctx, register, subj, is_copula=False):
        e = self.ensure(lemma, "V", ctx)
        suf, pre = [], []
        if cl.get("voice") == "PASS":
            suf.append("PASS")
        if cl.get("aspect") in self.m["aspects"]:
            suf.append(cl["aspect"])
        if cl.get("mood") == "IMP" and "IMP" in self.m["moods"]:
            suf.append("IMP")
        else:
            t = cl.get("tense", "PRS")
            tenses = self.m["tenses"]
            if t not in tenses:
                t = "NPST" if "NPST" in tenses and t in ("PRS", "FUT") else ("PRS" if "PRS" in tenses else tenses[-1])
            suf.append(t)
            if self.m.get("agreement") == "person":
                a = self._agr(subj)
                if a:
                    suf.append(a)
            if self.m["evidentials"] and not cl.get("question"):
                suf.append(cl.get("evid") or "DIR")
        if register == "formal" and self.reg.get("formal", {}).get("verb_affix"):
            suf.append("HON")
        neg_prefix = cl.get("neg") and self.m.get("negation") == "prefix"
        if neg_prefix:
            pre.append("NEG")
        return self._w(e, lemma, pre=pre, suf=suf)

    def _realize_sentence(self, s, register, ctx):
        words = []
        for it in s["interjections"]:
            words += self._interjection(it, register, ctx)
        for np in s.get("vocatives", []):
            words += self._np(np, None, ctx, register)
        for ci, cl in enumerate(s["clauses"]):
            if ci and cl.get("conj"):
                words.append(self._particle(cl["conj"], "CONJ", ctx))
            words += self._clause(cl, s, register, ctx)
        words.append({"punct": s["punct"] if s["punct"] in "!?" else "."})
        return words

    def _interjection(self, it, register, ctx):
        lemma = it["lemma"]
        if it["pos"] == "SLANG":
            full_typed = lemma.endswith("#full")
            abbr = lemma.replace("#full", "")
            short, full = self.ensure_slang(abbr, ctx)
            if short is None:
                return [self._w(self.ensure(abbr, "INTJ", ctx), abbr)]
            use_full = (register == "formal" or full_typed) and register != "slang"
            e = full if (use_full and full) else short
            return [self._w(e, it["text"])]
        if it["pos"] == "PHRASE" and lemma.startswith("idiom:"):
            idm = self.lex["idioms"].get(lemma[6:])
            if idm:
                return [{"form": self.get(i)["form"], "gloss": gloss_label(self.get(i)["gloss"]), "en": it["text"]}
                        for i in idm["entries"]]
        return [self._w(self.ensure(lemma, "INTJ", ctx), it["text"])]

    def _clause(self, cl, s, register, ctx):
        for it in cl.get("intj", []):
            pass
        pre_words = []
        for it in cl.get("intj", []):
            pre_words += self._interjection(it, register, ctx)
        if cl.get("fragment"):
            out = list(pre_words)
            for np in cl["objects"]:
                out += self._np(np, None, ctx, register)
            for prep, np in cl["obliques"]:
                out += self._pp(prep, np, ctx, register)
            for a in cl["advs"]:
                out.append(self._w(self.ensure(a["lemma"], "ADJ" if a.get("from_adj") else "ADV", ctx), a.get("word", a["lemma"]),
                                   suf=["ADV"] if a.get("from_adj") else []))
            if cl.get("question") and self.syn.get("question", "").startswith("particle"):
                q = self._particle("Q", "PART", ctx, "?")
                out = [q] + out if self.syn["question"] == "particle_initial" else out + [q]
            return out
        ergative = self.m.get("alignment") == "ergative-absolutive"
        transitive = bool(cl["objects"]) or cl.get("wh_role") == "object"
        subj_case = ("ERG" if transitive else "ABS") if ergative else "NOM"
        obj_case = "ABS" if ergative else "ACC"
        S, O, IO, OBL, T, V, ADVW = [], [], [], [], [], [], []
        subj = cl.get("subject")
        if subj is not None and not (register == "slang" and subj.get("hpos") == "PRON"):
            S = self._np(subj, subj_case, ctx, register)
        for o in cl["objects"]:
            O += self._np(o, obj_case, ctx, register)
        if cl.get("iobj"):
            c = "DAT" if "DAT" in self.m["cases"] else None
            IO = self._np(cl["iobj"], c, ctx, register)
            if c is None:
                IO = self._pp("to", cl["iobj"], ctx, register)
        time_first = self.syn.get("time_first", True)
        for prep, np in cl["obliques"]:
            w = self._pp(prep, np, ctx, register)
            is_time = np.get("head") in self.en.time_nouns
            (T if (is_time and time_first) else OBL).extend(w)
        for a in cl["advs"]:
            if a.get("evid") and self.m["evidentials"]:
                continue
            pos = "ADJ" if a.get("from_adj") else "ADV"
            w = self._w(self.ensure(a["lemma"], pos, ctx), a.get("word", a["lemma"]), suf=["ADV"] if a.get("from_adj") else [])
            (T if (a.get("time") and time_first) else ADVW).append(w)
        # wh word
        WHW = []
        if cl.get("wh"):
            role = cl.get("wh_role")
            case = subj_case if role == "subject" else (obj_case if role == "object" else None)
            WHW = [self._w(self.ensure(cl["wh"], "Q", ctx), cl["wh"], suf=self._case_affix(case, None) if case else [])]
            if not self.syn.get("wh_front"):
                if role == "subject":
                    S, WHW = WHW + S, []
                elif role in ("object", "complement"):
                    O, WHW = O + WHW, []
                else:
                    OBL, WHW = WHW + OBL, []
        # verb block
        neg_particle = cl.get("neg") and self.m.get("negation") != "prefix"
        NEGW = [self._particle("not", "PART", ctx, "not")] if neg_particle else []
        if cl.get("copula") or (cl.get("verb") == "be" and not cl.get("inf")):
            comp = cl.get("complement")
            if comp is not None:
                O += self._np(comp, None, ctx, register)
            cop = self.m.get("copula", "verb")
            need_verb = cop == "verb" or (cop == "zero_present" and (cl.get("tense") != "PRS" or cl.get("mood") == "IMP"))
            if need_verb or (cl.get("neg") and self.m.get("negation") == "prefix"):
                V = [self._verb("be", cl, ctx, register, subj, True)]
        elif cl.get("verb"):
            V = [self._verb(cl["verb"], cl, ctx, register, subj)]
        if cl.get("inf"):
            O.append(self._w(self.ensure(cl["inf"], "V", ctx), cl["inf"], suf=["INF"]))
        if cl.get("modal"):
            mw = self._particle(cl["modal"], "MOD", ctx)
            V = V + [mw] if self.syn.get("modal_position") == "after_verb" else [mw] + V
        if NEGW:
            V = NEGW + V if self.syn.get("negation_position", "before_verb") == "before_verb" else V + NEGW
        V = ADVW + V
        wo = self.syn.get("word_order", "SOV")
        seq = []
        verb_final = wo.endswith("V")
        for x in wo:
            if x == "S":
                seq += S
            elif x == "O":
                seq += (OBL if verb_final else []) + IO + O
            elif x == "V":
                seq += V
        if not verb_final:
            seq += OBL
        if self.syn.get("question") == "inversion" and cl.get("question") == "yn" and V:
            seq = V + [w for w in seq if w not in V]
        seq = T + seq
        seq = WHW + seq
        if cl.get("question") and self.syn.get("question", "").startswith("particle"):
            q = self._particle("Q", "PART", ctx, "?")
            seq = [q] + seq if self.syn["question"] == "particle_initial" else seq + [q]
        return pre_words + seq

    # ------------------------------------------------------------------ reverse (native -> English)
    def _strip(self, ph, depth=0):
        """Find (stem_entry, prefixes, suffixes) analyses for a phoneme list."""
        f = "".join(ph)
        res = []
        for e in self.entries_by_form(f):
            res.append((e, [], []))
        if res or depth > 4 or len(ph) < 2:
            return res
        for lab, a in sorted(self.affixes.items(), key=lambda kv: -len(kv[1]["form"])):
            af = self.ph.tokenize(a["form"]) or []
            if not af:
                continue
            variants = [af, [self.ph.ev] + af, [self.ph.ec] + af] if a["side"] == "suffix" else [af, af + [self.ph.ev], af + [self.ph.ec]]
            for v in variants:
                n = len(v)
                if a["side"] == "suffix" and len(ph) > n and ph[-n:] == v:
                    for rest in (ph[:-n], ph[:-n] + [af[0]] if self.ph.is_v(af[0]) else None):
                        if rest:
                            for (e, p, s) in self._strip(rest, depth + 1):
                                res.append((e, p, s + [lab]))
                elif a["side"] == "prefix" and len(ph) > n and ph[:n] == v:
                    for (e, p, s) in self._strip(ph[n:], depth + 1):
                        res.append((e, [lab] + p, s))
            if res:
                break
        return res

    def reverse(self, text):
        """Native text (romanized or script) -> gloss + rough English. Old forms (aliases) still parse."""
        self.refresh()
        text = self.ph.unscript(text)
        out = []
        for raw in re.findall(r"[^\s.,!?;:]+|[.!?]", text):
            if raw in ".!?":
                out.append({"native": raw, "gloss": raw, "english": raw})
                continue
            w = raw.lower()
            ph = self.ph.tokenize(w)
            an = self._strip(ph) if ph else []
            if not an:
                out.append({"native": raw, "gloss": "?", "english": raw if raw[:1].isupper() else "?", "unknown": True})
                continue
            an.sort(key=lambda x: (len(x[1]) + len(x[2]), x[0].get("status") == "provisional"))
            e, p, s = an[0]
            via_alias = e["form"] != "".join(self.ph.tokenize(w) or []) and not p and not s
            g = "-".join(p + [gloss_label(e["gloss"])] + s)
            item = {"native": raw, "gloss": g, "english": e["gloss"], "pos": e["pos"], "labels": p + s, "id": e["id"]}
            if e["etymology"] and e["etymology"].get("type") == "abbrev":
                full = self.get(e["etymology"].get("full"))
                item["english"] = "%s (%s)" % (e["gloss"], full["gloss"] if full else "")
            stem_hits = [a for a in e.get("aliases", []) if w.startswith(a[:max(2, len(a) - 1)]) or w.endswith(a)]
            if stem_hits and not w.startswith(e["form"][:max(2, len(e["form"]) - 1)]):
                item["note"] = "old form %s (now %s)" % (stem_hits[0], e["form"])
            out.append(item)
        rough = self._rough_english(out)
        return {"language": self.slug, "input": text, "words": out, "gloss": " ".join(w["gloss"] for w in out),
                "rough_english": rough}

    def _rough_english(self, words):
        """Very rough English from glossed words: roles from case labels, adpositions re-attached."""
        post = self.syn.get("adposition", "postposition") == "postposition"
        gen_before = self.syn.get("genitive", "before") == "before"
        adj_after = self.syn.get("adjective") == "after"
        tw = {"PST": "(past)", "FUT": "(will)", "PROG": "(-ing)", "PERF": "(have)", "IMP": "(!)", "PASS": "(passive)",
              "REP": "(reportedly)", "INF": "(to)"}
        nominal = ("N", "PRON", "NUM", "Q", "DET")
        items, pending_prep, pending_gen = [], None, None
        subj, verb, obj, obl, pre, tail = [], [], [], [], [], []
        for w in words:
            pos, labs, eng = w.get("pos"), w.get("labels", []), w["english"]
            if w["gloss"] in ".!?":
                if w["gloss"] == "?":
                    tail.append("?")
                continue
            if w.get("unknown") and not eng[:1].isupper():
                continue
            if w.get("unknown"):
                pos = "N"
            if "PL" in labs or "DU" in labs:
                eng = eng + ("s" if not eng.endswith("s") else "es")
            if pos == "ADP":
                if post and items:
                    items[-1]["text"] = eng + " " + items[-1]["text"]
                    items[-1]["role"] = "obl"
                else:
                    pending_prep = eng
                continue
            if pos == "ADJ" and not any(l in labs for l in ("ACC", "NOM", "ERG", "ABS", "LOC", "GEN", "DAT")):
                if adj_after and items and items[-1]["pos"] == "N":
                    items[-1]["text"] = eng + " " + items[-1]["text"]
                    items[-1]["pred"] = eng
                else:
                    items.append({"text": eng, "role": "adj", "pos": "ADJ"})
                continue
            if pos == "PART" and eng == "not":
                verb.append("not")
                continue
            if pos == "PART" and eng == "q":
                tail.append("?")
                continue
            if pos == "V":
                verb.append(" ".join([eng] + [tw[l] for l in labs if l in tw]))
                continue
            if pos == "INTJ":
                pre.append(eng)
                continue
            if pos == "CONJ":
                items.append({"text": eng, "role": "conj", "pos": "CONJ"})
                continue
            case = next((l for l in labs if l in ENGLISH_PREP_FOR_CASE), None)
            text = eng
            if "GEN" in labs:
                if pos == "PRON":
                    eng = {"I": "my", "i": "my", "we": "our", "you": "your", "they": "their", "he": "his", "she": "her",
                           "it": "its", "he/she/it": "his/her/its"}.get(eng, eng + "'s")
                else:
                    eng += "'s"
                if gen_before:
                    pending_gen = (pending_gen + " " if pending_gen else "") + eng
                elif items:
                    items[-1]["text"] = eng + " " + items[-1]["text"]
                continue
            if pending_gen:
                text, pending_gen = pending_gen + " " + text, None
            role = "subj" if case in ("NOM", "ERG") else "obj" if case in ("ACC", "ABS") else ("obl" if case else "bare")
            if case and role == "obl":
                text = ENGLISH_PREP_FOR_CASE[case] + " " + text
            if pending_prep:
                text, role, pending_prep = pending_prep + " " + text, "obl", None
            items.append({"text": text, "role": role, "pos": pos if pos in nominal else "N"})
        nom_zero = "NOM" in self.zero or "ABS" in self.zero
        for k, it in enumerate(items):
            r = it["role"]
            if r == "bare":
                r = "subj" if (nom_zero and not subj) else "obj"
            if r == "conj":
                (obj if obj else subj).append(it["text"])
            elif r == "adj":
                obj.append(it["text"])
            else:
                {"subj": subj, "obj": obj, "obl": obl}[r].append(it["text"])
        if not verb and subj and obj:
            verb = ["(is)"]
        elif not verb and len(subj) == 1 and not obj and items and items[-1].get("pred"):
            subj = [subj[0].replace(items[-1]["pred"] + " ", "", 1)]
            verb, obj = ["(is)"], [items[-1]["pred"]]
        return (" ".join(x for x in pre + subj + verb + obj + obl if x) + ("?" if tail else "")).strip()

    # ------------------------------------------------------------------ review / evolution (the AI's tools)
    def queue(self):
        items = []
        for e in self.lex["entries"].values():
            if e.get("status") == "provisional":
                items.append({"id": e["id"], "gloss": e["gloss"], "pos": e["pos"], "form": e["form"],
                              "how": (e.get("etymology") or {}).get("how"),
                              "parts": (e.get("etymology") or {}).get("part_glosses"),
                              "source": e.get("source"), "speaker": e.get("speaker"), "created_at": e.get("created_at")})
        items.sort(key=lambda x: (x["created_at"] or "", x["gloss"]))
        return items

    def _resolve(self, ref, pos=None):
        e = self.get(ref, pos)
        if not e:
            raise KeyError("no entry %r%s" % (ref, " (%s)" % pos if pos else ""))
        return e

    def approve(self, refs, pos=None, all_=False, note=None):
        done = []
        with self.transaction():
            targets = [e for e in self.lex["entries"].values() if e.get("status") == "provisional"] if all_ else \
                [self._resolve(r, pos) for r in refs]
            for e in targets:
                if e.get("status") == "provisional":
                    e["status"] = "approved"
                    e["rev"] = e.get("rev", 0) + 1
                    e["updated_at"] = now_iso()
                    if note:
                        e["review_note"] = note
                    done.append(e["gloss"])
                    self._dirty = True
            if done:
                self.log("approved %d: %s" % (len(done), ", ".join(done[:30]) + (" ..." if len(done) > 30 else "")))
        return done

    def revise(self, ref, pos=None, parts=None, form=None, reroll=False, reason="", keep_alias=True, sense=None, register=None):
        """Re-derive a word. The old form is kept as an alias so earlier chat logs still parse."""
        with self.transaction():
            e = self._resolve(ref, pos)
            old = e["form"]
            ctx = {"new": [], "status": "approved", "created_by": "ai-review"}
            ety = dict(e.get("etymology") or {})
            if parts:
                plan = self._plan_from_parts(parts, "revised: " + (reason or "new etymology"))
                if not plan:
                    raise ValueError("no usable parts")
                pe = [self.ensure(g, p, ctx) for g, p in plan["parts"]]
                newf = None
                for v in (0, 1, 2):
                    f = self._build(pe, plan, v)
                    if f == old or not self._taken(f):
                        newf = f
                        break
                if not newf:
                    raise ValueError("every derivation collides with an existing word; try different parts")
                ety = {"type": "derived" if len(pe) == 1 else "compound", "parts": [p["id"] for p in pe],
                       "part_glosses": [p["gloss"] for p in pe], "prefixes": plan["prefixes"],
                       "suffixes": plan["suffixes"], "how": plan["how"]}
            elif form:
                newf = form.lower()
                errs = self.ph.errors(newf)
                if errs:
                    raise ValueError("form %r breaks phonotactics: %s" % (form, "; ".join(errs)))
                if self._taken(newf) and newf != old:
                    raise ValueError("form %r already used by %s" % (form, [x["gloss"] for x in self.entries_by_form(newf)]))
                ety = {"type": "manual", "how": "set by review: " + reason}
            elif reroll:
                newf = self._root_form(e["gloss"], e["pos"], salt="reroll%d" % (e.get("rev", 0) + 1))
                ety = {"type": "root", "how": "re-rolled root: " + reason}
            else:
                newf = old
            if reason:
                ety["note"] = reason
            if newf != old:
                if keep_alias:
                    e["aliases"] = sorted(set(e.get("aliases", []) + [old]))
                e.setdefault("history", []).append({"at": now_iso(), "from": old, "to": newf, "reason": reason})
            e["form"], e["ipa"], e["etymology"] = newf, self.ph.ipa(newf), ety
            e["status"] = "revised" if newf != old else "approved"
            if sense:
                e["sense"] = sense
            if register:
                e["register"] = register
            e["rev"] = e.get("rev", 0) + 1
            e["updated_at"] = now_iso()
            self._index()
            self._dirty = True
            self.log("revised '%s' %s -> %s (%s)%s" % (e["gloss"], old, newf, reason or "no reason given",
                                                       "; old form kept as alias" if newf != old and keep_alias else ""))
            return e, [n["gloss"] for n in ctx["new"]]

    def alias(self, ref, form, pos=None, reason=""):
        with self.transaction():
            e = self._resolve(ref, pos)
            form = form.lower()
            if self._taken(form) and e["id"] not in self.by_form.get(form, []):
                raise ValueError("form %r already used" % form)
            e["aliases"] = sorted(set(e.get("aliases", []) + [form]))
            e["rev"] = e.get("rev", 0) + 1
            e["updated_at"] = now_iso()
            self._index_entry(e)
            self._dirty = True
            self.log("alias %s -> '%s' %s" % (form, e["gloss"], reason))
            return e

    def add_word(self, gloss, pos, parts=None, form=None, register=None, sense=None, note=None):
        with self.transaction():
            if self.find(gloss, pos):
                raise ValueError("'%s' (%s) already exists - use revise" % (gloss, pos))
            ctx = {"new": [], "status": "approved", "created_by": "ai", "register": register}
            if form:
                if self.ph.errors(form) or self._taken(form):
                    raise ValueError("form invalid or taken: %s" % (self.ph.errors(form) or "taken"))
                e = self._add_entry(gloss, pos, form.lower(), {"type": "manual", "how": note or "added by AI"}, ctx, register=register, sense=sense)
            elif parts:
                self.decomp[norm_gloss(gloss)] = {"pos": pos, "parts": parts}
                e = self.ensure(gloss, pos, ctx, register=register)
                if sense:
                    e["sense"] = sense
            else:
                e = self.ensure(gloss, pos, ctx, register=register)
            if note:
                e.setdefault("etymology", {})["note"] = note
            self.log("added word '%s' (%s) = %s%s" % (gloss, pos, e["form"], " - " + note if note else ""))
            return e, [n["gloss"] for n in ctx["new"] if n["id"] != e["id"]]

    def add_idiom(self, phrase, parts, meaning="", pos="INTJ"):
        key = " ".join(t["low"] for t in self.en.tokenize(phrase))
        with self.transaction():
            ctx = {"new": [], "status": "approved", "created_by": "ai"}
            ents = [self.ensure(p.split(":")[0], p.split(":")[1] if ":" in p else self._en_pos(p), ctx) for p in parts]
            self.lex["idioms"][key] = {"english": phrase, "entries": [e["id"] for e in ents],
                                       "literal": " ".join(e["gloss"] for e in ents), "meaning": meaning,
                                       "native": " ".join(e["form"] for e in ents), "pos": pos, "added_at": now_iso()}
            self._dirty = True
            self.log("idiom '%s' = %s (lit. '%s')" % (phrase, self.lex["idioms"][key]["native"], self.lex["idioms"][key]["literal"]))
            return self.lex["idioms"][key], [n["gloss"] for n in ctx["new"]]

    def add_slang(self, abbr, parts, expansion=None):
        with self.transaction():
            self.lex["slang"][abbr.lower()] = {"expansion": expansion or abbr, "parts": parts}
            old = self.find(abbr, "INTJ")
            self._dirty = True
            self.log("slang rule %s = %s" % (abbr, "+".join(parts)))
        self.slang_table[abbr.lower()] = {"expansion": expansion or abbr, "parts": parts}
        if old:
            return self.revise(abbr, "INTJ", parts=parts, reason="slang rule changed")[0]
        e, full = self.ensure_slang(abbr, {"new": [], "status": "approved", "created_by": "ai"})
        return e

    def add_decomp(self, gloss, parts, pos=None, note=None):
        p = os.path.join(self.dir, "decomp.json")
        with self.transaction():
            d = load_json(p, {})
            d[norm_gloss(gloss)] = {k: v for k, v in {"pos": pos, "parts": parts, "note": note}.items() if v}
            atomic_write_json(p, d)
            self.decomp[norm_gloss(gloss)] = d[norm_gloss(gloss)]
            self.log("decomposition '%s' = %s" % (gloss, " + ".join(parts)))
        return d[norm_gloss(gloss)]

    def add_pos(self, word, tags):
        p = os.path.join(self.dir, "english_extra.json")
        with self.transaction():
            d = load_json(p, {})
            d[word.lower()] = tags
            atomic_write_json(p, d)
            self.english_extra = d
            self.en = English(d)
            self.log("English POS '%s' = %s" % (word, "/".join(tags)))
        return d

    def evolve(self, changes, reason, bump="minor"):
        """Grammar/style evolution: set dotted spec keys, bump version. The lexicon is untouched."""
        with self.transaction():
            before = {}
            for k, v in changes.items():
                cur = get_dotted(self.spec, k, "<unset>")
                if cur == "<unset>" and not k.startswith(("notes.", "register.", "syntax.", "morphology.affixes.")):
                    raise KeyError("unknown spec key %s" % k)
                before[k] = cur
                set_dotted(self.spec, k, v)
            if any(k.startswith("morphology.") and not k.startswith("morphology.affixes") for k in changes):
                # new categories may need affixes
                fresh = build_spec(dict(self.spec, version=self.spec["version"]), slug=self.slug)
                for lab, a in fresh["morphology"]["affixes"].items():
                    self.spec["morphology"]["affixes"].setdefault(lab, a)
                self.spec["morphology"]["zero"] = fresh["morphology"]["zero"]
            major, minor, patch = (int(x) for x in self.spec.get("version", "1.0.0").split("."))
            if bump == "major":
                major, minor, patch = major + 1, 0, 0
            elif bump == "patch":
                patch += 1
            else:
                minor, patch = minor + 1, 0
            self.spec["version"] = "%d.%d.%d" % (major, minor, patch)
            self.spec.setdefault("evolution", []).append({"at": now_iso(), "version": self.spec["version"],
                                                          "changes": changes, "before": before, "reason": reason})
            self._save_spec()
            self._load_all()
            self._dirty = True
            self.log("EVOLVE -> v%s: %s (%s)" % (self.spec["version"], ", ".join("%s=%r" % kv for kv in changes.items()), reason))
        return self.spec["version"]

    # ------------------------------------------------------------------ audit / stats
    def audit(self):
        issues = {"homophones": [], "phonotactics": [], "broken_etymology": [], "near_homophones": [], "queue": len(self.queue())}
        for f, ids in self.by_form.items():
            ids = set(ids)
            for i in list(ids):  # an abbreviation that equals its own full form is a synonym, not a clash
                full = (self.lex["entries"][i].get("etymology") or {}).get("full")
                if full in ids:
                    ids.discard(i)
            if len(ids) > 1:
                issues["homophones"].append({"form": f, "glosses": [self.lex["entries"][i]["gloss"] for i in ids]})
        forms = {}
        for e in self.lex["entries"].values():
            errs = self.ph.errors(e["form"])
            if errs and (e.get("etymology") or {}).get("type") != "abbrev":
                issues["phonotactics"].append({"gloss": e["gloss"], "form": e["form"], "errors": errs})
            for pid in (e.get("etymology") or {}).get("parts", []):
                if pid not in self.lex["entries"]:
                    issues["broken_etymology"].append({"gloss": e["gloss"], "missing": pid})
            forms[e["form"]] = (e["gloss"], e["pos"])
        short = sorted(f for f in forms if len(f) <= 4)
        by_len = {}
        for f in short:
            by_len.setdefault(len(f), []).append(f)
        for L, fs in by_len.items():
            for i in range(len(fs)):
                for j in range(i + 1, len(fs)):
                    a, b = fs[i], fs[j]
                    if sum(x != y for x, y in zip(a, b)) == 1 and forms[a][1] == forms[b][1] and len(issues["near_homophones"]) < 25:
                        issues["near_homophones"].append("%s '%s' ~ %s '%s' (%s)" % (a, forms[a][0], b, forms[b][0], forms[a][1]))
        return issues

    def stats(self):
        ents = list(self.lex["entries"].values())
        def count(key):
            c = {}
            for e in ents:
                k = key(e)
                c[k] = c.get(k, 0) + 1
            return dict(sorted(c.items(), key=lambda kv: -kv[1]))
        lens = [len(self.ph.syllabify(self.ph.tokenize(e["form"]) or [])) for e in ents] or [0]
        return {"language": self.spec.get("name"), "slug": self.slug, "version": self.spec.get("version"),
                "revision": self.lex.get("revision"), "entries": len(ents), "idioms": len(self.lex.get("idioms", {})),
                "by_status": count(lambda e: e.get("status")), "by_pos": count(lambda e: e["pos"]),
                "by_etymology": count(lambda e: (e.get("etymology") or {}).get("type")),
                "by_register": count(lambda e: e.get("register")), "aliases": sum(len(e.get("aliases", [])) for e in ents),
                "avg_syllables": round(sum(lens) / len(lens), 2), "review_queue": len(self.queue()),
                "homophones": len(self.audit()["homophones"])}

    # ------------------------------------------------------------------ export
    def paradigm_examples(self, ctx):
        noun = self.find("sword", "N") or self.find("stone", "N") or next((e for e in self.lex["entries"].values() if e["pos"] == "N"), None)
        verb = self.find("fight", "V") or self.find("see", "V") or next((e for e in self.lex["entries"].values() if e["pos"] == "V"), None)
        return noun, verb

    def export_md(self, which="both"):
        self.refresh()
        s, m, syn, reg, ph = self.spec, self.m, self.syn, self.reg, self.spec["phonology"]
        L = []
        name = s.get("name", self.slug)
        if which in ("both", "grammar"):
            L += ["# %s - Grammar Reference" % name, "",
                  "_Version %s, lexicon revision %s, %d words. Generated by Tongueworks engine %s. This file is regenerated "
                  "from spec.json and lexicon.json, so edit the language with engine commands, not this file._" % (
                      s.get("version"), self.lex.get("revision"), len(self.lex["entries"]), ENGINE_VERSION), ""]
            if s.get("culture"):
                L += ["## The speakers", "", s["culture"], ""]
            rat = s.get("recommendation_rationale", []) + s.get("notes", {}).get("rationale", [])
            if rat:
                L += ["## Why it sounds and works this way", ""] + ["- %s" % r for r in rat] + [""]
            L += ["## 1. Sounds", "", "| Letter | IPA | Script | Type | Frequency |", "|---|---|---|---|---|"]
            for p, w in sorted(self.ph.cons.items(), key=lambda kv: -kv[1]):
                L.append("| %s | %s | %s | consonant | %s |" % (p, self.ph.ipa_map.get(p, p), self.ph.script_map.get(p, ""), "#" * min(w, 8)))
            for p, w in sorted(self.ph.vows.items(), key=lambda kv: -kv[1]):
                L.append("| %s | %s | %s | vowel | %s |" % (p, self.ph.ipa_map.get(p, p), self.ph.script_map.get(p, ""), "#" * min(w, 8)))
            L += ["", "**Syllable shapes:** %s (C = consonant, V = vowel).  " % ", ".join(
                "%s (%d)" % kv for kv in sorted(self.ph.templates.items(), key=lambda kv: -kv[1])),
                  "**Allowed onset clusters:** %s.  " % (", ".join("".join(c) for c in self.ph.onset_cl) or "none"),
                  "**Allowed final clusters:** %s.  " % (", ".join("".join(c) for c in self.ph.coda_cl) or "none"),
                  "**Never at the end of a syllable:** %s.  " % (", ".join(ph.get("coda_exclude", [])) or "-"),
                  "**Vowel sequences:** %s. **Doubled sounds:** %s.  " % ("allowed" if self.ph.allow_hiatus else "not allowed (a linking sound is inserted)",
                                                                          "not allowed" if self.ph.no_gem else "allowed"),
                  "**Stress:** %s syllable.  " % ph.get("stress", "penultimate"),
                  "**Linking vowel / consonant** (inserted when morphemes clash): `%s` / `%s`." % (self.ph.ev, self.ph.ec), ""]
            ctx = {"readonly": True, "new": []}
            noun, verb = self.paradigm_examples(ctx)
            L += ["## 2. Nouns", "", "Typology: **%s**. Alignment: **%s**. Precision tier: **%s**." % (
                m.get("typology"), m.get("alignment"), m.get("precision")), ""]
            L += ["| Case | Suffix | Use (English) | Example |", "|---|---|---|---|"]
            uses = {"NOM": "subject", "ACC": "direct object", "GEN": "of / 's", "DAT": "to (recipient)", "LOC": "at / in / on (and 'to' if no ALL)",
                    "INS": "with (tool)", "ABL": "from", "ALL": "to / towards", "COM": "with (together)", "BEN": "for",
                    "ERG": "subject of a transitive verb", "ABS": "object, or subject of an intransitive verb"}
            for c in m["cases"]:
                aff = "-" if c in self.zero else "-" + self.affixes.get(c, {}).get("form", "?")
                ex = ""
                if noun:
                    ex = self._w(noun, suf=[c])["form"]
                L.append("| %s | %s | %s | %s |" % (c, aff if c not in self.zero else "(none)", uses.get(c, ""), ex))
            L += [""]
            for n in m["numbers"]:
                if n not in self.zero and noun:
                    L.append("- **%s** `-%s`: %s -> %s" % (n, self.affixes[n]["form"], noun["form"], self._w(noun, suf=[n])["form"]))
            L += ["- Plural %s marked after numerals." % ("is" if m.get("plural_after_numerals") else "is NOT"),
                  "- Articles: %s." % {"none": "none (context decides)", "definite_suffix": "definite `-%s` / indefinite `-%s` suffixes" % (
                      self.affixes.get("DEF", {}).get("form", "?"), self.affixes.get("INDF", {}).get("form", "?")), "particles": "separate words"}.get(m.get("articles"), m.get("articles")),
                  "- Suffix order: stem-NUMBER-CASE.", ""]
            L += ["## 3. Verbs", "", "| Category | Value | Affix | Example |", "|---|---|---|---|"]
            for cat, vals in (("tense", m["tenses"]), ("aspect", m["aspects"]), ("mood", m["moods"]), ("evidential", m["evidentials"])):
                for v in vals:
                    a = self.affixes.get(v)
                    ex = self._w(verb, suf=[v])["form"] if verb else ""
                    L.append("| %s | %s | %s | %s |" % (cat, v, "(none)" if v in self.zero else ("-%s" % a["form"] if a else "?"), ex))
            if m.get("agreement") == "person":
                for p in ("1SG", "2SG", "3SG", "1PL", "2PL", "3PL"):
                    a = self.affixes.get(p)
                    L.append("| agreement | %s | %s | %s |" % (p, "(none)" if p in self.zero else "-%s" % a["form"], self._w(verb, suf=[p])["form"] if verb else ""))
            L += ["", "- Negation: %s." % ("prefix `%s-`" % self.affixes.get("NEG", {}).get("form") if m.get("negation") == "prefix" else "particle *%s* %s the verb" % (
                (self.find("not", "PART") or {}).get("form", "(coined on first use)"), "before" if syn.get("negation_position") == "before_verb" else "after")),
                  "- Copula ('to be'): %s." % {"verb": "a real verb", "zero": "never expressed ('chief strong')", "zero_present": "dropped in the present, used in past/future"}.get(m.get("copula"), m.get("copula")),
                  "- Suffix order: stem-(PASS)-(ASPECT)-TENSE-(AGREEMENT)-(EVIDENTIAL)-(HON).", ""]
            L += ["## 4. Word building", "", "| Affix | Meaning | Form |", "|---|---|---|"]
            mean = {"AGENT": "one who does", "ABSTR": "-ness, abstract quality", "PRIV": "-less, lacking", "PROP": "-ful, having",
                    "NMLZ": "action/thing noun from a verb", "VBLZ": "verb from a noun/adjective", "ADJZ": "adjective from a noun",
                    "PLACE": "place of", "INSTR": "tool for", "COLL": "group of", "DIM": "small / young", "AUG": "big",
                    "ADV": "adverb (-ly)", "COMP": "comparative (-er)", "SUPL": "superlative (-est)", "PASS": "passive voice",
                    "INF": "infinitive (to ...)", "ANTI": "un-, opposite", "POT": "-able", "HON": "honorific (formal register)"}
            for d in m.get("derivation", []) + ["HON"]:
                a = self.affixes.get(d)
                if a:
                    L.append("| %s | %s | %s |" % (d, mean.get(d, ""), ("%s-" if a["side"] == "prefix" else "-%s") % a["form"]))
            L += ["", "Compounds are written as one word, head %s%s. Example derivations from the dictionary:" % (
                "last" if m.get("compound_head", "final") == "final" else "first",
                ", non-head parts clipped to one syllable when the compound gets long" if m.get("compound_clip") else ""), ""]
            ex = [e for e in self.lex["entries"].values() if (e.get("etymology") or {}).get("type") in ("compound", "derived")][:12]
            for e in ex:
                ety = e["etymology"]
                L.append("- **%s** '%s' = %s" % (e["form"], e["gloss"], " + ".join(
                    ["%s-" % p for p in ety.get("prefixes", [])] + ["%s (%s)" % (self.get(i)["form"], self.get(i)["gloss"]) for i in ety.get("parts", []) if self.get(i)]
                    + ["-%s" % x for x in ety.get("suffixes", [])])))
            L += ["", "## 5. Sentences", "",
                  "- Basic order: **%s**. Time expressions first: %s." % (syn["word_order"], "yes" if syn.get("time_first") else "no"),
                  "- Adjectives come %s the noun. Possessors (genitive) come %s. Numbers come %s." % (syn.get("adjective"), syn.get("genitive"), syn.get("numeral")),
                  "- Uses %ss for relations with no case." % syn.get("adposition"),
                  "- Questions: %s; question words %s." % ({"particle_final": "a particle at the end", "particle_initial": "a particle at the start", "inversion": "verb first", "intonation": "intonation only"}.get(syn.get("question")),
                                                           "move to the front" if syn.get("wh_front") else "stay in place"),
                  "- Modals (can/must) come %s the verb." % syn.get("modal_position", "").replace("_verb", "").replace("_", " "), ""]
            L += ["### Worked examples", ""]
            samples = data_file("core.json").get("samples", []) + list(s.get("notes", {}).get("examples", []))
            for sent in samples[:10]:
                try:
                    r = self._translate(sent, "casual", None, False, {"readonly": True, "new": []})
                    L += ["> **%s**  " % r["romanized"], "> `%s`  " % r["gloss"], "> _%s_" % sent, ""]
                except NeedsWrite:
                    continue
            L += ["## 6. Register & slang", "", "- Levels: %s." % ", ".join(reg.get("levels", [])),
                  "- Formal: %s." % ", ".join(x for x in ["distinct formal 'you'" if reg.get("formal", {}).get("pronoun") else "",
                                                       "honorific verb suffix -%s" % self.affixes.get("HON", {}).get("form", "") if reg.get("formal", {}).get("verb_affix") else ""] if x),
                  "- Slang abbreviation rule: **%s**. Internet slang is first coined as a native compound, then shortened by this rule." % reg.get("abbreviation"), ""]
            sl = [e for e in self.lex["entries"].values() if e.get("register") == "slang"]
            if sl:
                L += ["| Slang | Native | From | Full form |", "|---|---|---|---|"]
                for e in sorted(sl, key=lambda e: e["gloss"]):
                    full = self.get((e.get("etymology") or {}).get("full") or "")
                    L.append("| %s | %s | %s | %s |" % (e["gloss"], e["form"], " + ".join(full["etymology"].get("part_glosses", [])) if full else "", full["form"] if full else ""))
                L.append("")
            if self.lex.get("idioms"):
                L += ["### Idioms", ""] + ["- **%s** = %s (lit. '%s')%s" % (i["english"], i["native"], i["literal"], " - " + i["meaning"] if i.get("meaning") else "")
                                           for i in self.lex["idioms"].values()] + [""]
            if s.get("evolution"):
                L += ["## 7. History", ""] + ["- v%s (%s): %s - %s" % (ev["version"], ev["at"][:10], ", ".join("%s=%s" % kv for kv in ev["changes"].items()), ev["reason"]) for ev in s["evolution"]] + [""]
        if which in ("both", "dictionary"):
            L += ["# %s - Dictionary" % name, "", "_Status: core = seeded at creation; approved/revised = reviewed; provisional = coined by the engine in play, awaiting review._", "",
                  "## English -> %s" % name, "", "| English | POS | %s | IPA | Etymology | Status |" % name, "|---|---|---|---|---|---|"]
            ents = sorted(self.lex["entries"].values(), key=lambda e: (e["gloss"], e["pos"]))
            for e in ents:
                L.append("| %s | %s | **%s**%s | /%s/ | %s | %s |" % (e["gloss"], e["pos"], e["form"],
                         " (old: %s)" % ", ".join(e["aliases"]) if e.get("aliases") else "", e.get("ipa", ""), self._ety_str(e), e.get("status")))
            L += ["", "## %s -> English" % name, "", "| %s | English | POS |" % name, "|---|---|---|"]
            rows = []
            for e in self.lex["entries"].values():
                rows.append((e["form"], e["gloss"], e["pos"]))
                for a in e.get("aliases", []):
                    rows.append((a, e["gloss"] + " (old form)", e["pos"]))
            for f, g, p in sorted(rows):
                L.append("| **%s** | %s | %s |" % (f, g, p))
            L.append("")
        return "\n".join(L)

    def _ety_str(self, e):
        ety = e.get("etymology") or {}
        t = ety.get("type")
        if t in ("compound", "derived"):
            return " + ".join(["%s-" % p for p in ety.get("prefixes", [])] + list(ety.get("part_glosses", [])) + ["-%s" % s for s in ety.get("suffixes", [])])
        if t == "abbrev":
            full = self.get(ety.get("full") or "")
            return "abbrev. of %s" % (full["form"] if full else "?")
        return t or ""

    # ------------------------------------------------------------------ bundles & sync
    def bundle(self, key=None):
        self.refresh()
        body = {"format": "conlang-bundle/1", "slug": self.slug, "created_at": now_iso(), "spec": self.spec,
                "lexicon": self.lex, "decomp": load_json(os.path.join(self.dir, "decomp.json"), {}),
                "english_extra": self.english_extra}
        if key is None:
            key = os.environ.get("CONLANG_SYNC_KEY")
        if key:
            body["sig"] = sign_bundle(body, key)
        return body

    def sync(self, bundle, key=None, take_spec=True):
        """Merge a bundle into this language. Never loses words: union by (gloss,pos); for conflicts the
        higher-rev (reviewed) entry wins and the losing form becomes an alias."""
        if key is None:
            key = os.environ.get("CONLANG_SYNC_KEY")
        if key:
            if not hmac.compare_digest(bundle.get("sig", ""), sign_bundle(bundle, key)):
                raise PermissionError("bad bundle signature")
        if bundle.get("slug") != self.slug:
            raise ValueError("bundle is for %r, not %r" % (bundle.get("slug"), self.slug))
        report = {"added": [], "updated": [], "kept_local": 0, "aliased": [], "spec_updated": False}
        with self.transaction():
            inc_spec = bundle.get("spec") if take_spec else None
            if inc_spec and _vtuple(inc_spec.get("version", "0")) > _vtuple(self.spec.get("version", "0")):
                self.spec = inc_spec
                self._save_spec()
                report["spec_updated"] = True
            for name in ("decomp", "english_extra"):
                if bundle.get(name):
                    p = os.path.join(self.dir, name + ".json")
                    cur = load_json(p, {})
                    cur.update(bundle[name])
                    atomic_write_json(p, cur)
            if report["spec_updated"] or bundle.get("decomp") or bundle.get("english_extra"):
                lex_backup = self.lex
                self._load_all()
                self.lex = lex_backup
                self._index()
            local = self.lex["entries"]
            for eid, inc in bundle["lexicon"].get("entries", {}).items():
                cur = local.get(eid)
                if not cur:
                    local[eid] = inc
                    report["added"].append(inc["gloss"])
                    continue
                if cur == inc:
                    continue
                ri, rc = inc.get("rev", 0), cur.get("rev", 0)
                if ri != rc:
                    win, lose = (inc, cur) if ri > rc else (cur, inc)
                elif ri > 0:  # both reviewed equally often: most recently reviewed wins
                    win, lose = (inc, cur) if (inc.get("updated_at") or "") > (cur.get("updated_at") or "") else (cur, inc)
                else:  # both unreviewed coinages: the first one coined (what players saw first) wins
                    win, lose = (cur, inc) if (cur.get("created_at") or "") <= (inc.get("created_at") or "") else (inc, cur)
                merged = dict(win)
                al = set(win.get("aliases", [])) | set(lose.get("aliases", []))
                if lose["form"] != win["form"]:
                    al.add(lose["form"])
                    report["aliased"].append("%s: %s -> %s" % (win["gloss"], lose["form"], win["form"]))
                merged["aliases"] = sorted(al - {win["form"]})
                if merged != cur:
                    local[eid] = merged
                    report["updated"].append(win["gloss"])
            report["kept_local"] = len([e for e in local if e not in bundle["lexicon"].get("entries", {})])
            for k, v in bundle["lexicon"].get("idioms", {}).items():
                self.lex["idioms"].setdefault(k, v)
            for k, v in bundle["lexicon"].get("slang", {}).items():
                self.lex["slang"][k] = v
            self._index()
            self._dirty = True
            self.log("sync: +%d new, %d updated, %d aliased, %d local-only kept%s" % (
                len(report["added"]), len(report["updated"]), len(report["aliased"]), report["kept_local"],
                ", spec -> v%s" % self.spec.get("version") if report["spec_updated"] else ""))
        return report


def _vtuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def sign_bundle(bundle, key):
    body = {k: v for k, v in bundle.items() if k != "sig"}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hmac.new(key.encode("utf-8"), raw, hashlib.sha256).hexdigest()


# ============================================================================ create / seed

def init_language(slug, answers, root=DEFAULT_LANG_ROOT, force=False):
    slug = slugify(slug)
    d = os.path.join(root, slug)
    if os.path.exists(os.path.join(d, "spec.json")) and not force:
        raise FileExistsError("%s already exists (use --force to rebuild the spec; the lexicon is kept)" % d)
    os.makedirs(d, exist_ok=True)
    spec = build_spec(answers, slug=slug)
    atomic_write_json(os.path.join(d, "spec.json"), spec)
    for name, default in (("decomp.json", {}), ("english_extra.json", {})):
        if not os.path.exists(os.path.join(d, name)):
            atomic_write_json(os.path.join(d, name), default)
    lang = Language(d)
    with lang.transaction():
        lang._dirty = True
        lang.log("init %s from onboarding answers (traits: %s)" % (spec["name"], ", ".join(spec.get("traits", [])) or "none"))
    return lang


def seed_language(lang, sets=("grammar", "swadesh", "media")):
    core = data_file("core.json")
    ctx = {"new": [], "status": "core", "created_by": "seed"}
    with lang.transaction():
        if "grammar" in sets:
            prons = ["I", "you", "we", "you (plural)", "they"]
            prons += ["he", "she", "it"] if lang.m.get("gender_pronouns", True) else ["he/she/it"]
            if lang.reg.get("formal", {}).get("pronoun"):
                prons.append("you (formal)")
            for p in prons:
                lang.ensure(p, "PRON", ctx)
            for pos, words in GRAMMATICAL.items():
                for w in words:
                    if pos == "PART" and w == "not" and lang.m.get("negation") == "prefix":
                        continue
                    lang.ensure(w, pos, ctx)
            if lang.m.get("copula", "verb") != "zero":
                lang.ensure("be", "V", ctx)
            lang.ensure("exist", "V", ctx)
        for name in ("swadesh", "media"):
            if name in sets:
                for item in core[name].split():
                    g, _, pos = item.partition(":")
                    lang.ensure(g, pos, ctx)
        lang.log("seeded %d words (%s)" % (len(ctx["new"]), "+".join(sets)))
    return ctx["new"]


# ============================================================================ HTTP server

def _find_web():
    for p in (os.path.join(HERE, "web", "index.html"), os.path.join(HERE, "templates", "web", "index.html")):
        if os.path.exists(p):
            return p
    return None


def make_server(lang_dir, host="127.0.0.1", port=8787):
    from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
    from urllib.parse import urlparse, parse_qs
    lang = Language.load(lang_dir)
    api_key = os.environ.get("CONLANG_API_KEY") or None
    cors = os.environ.get("CONLANG_CORS") or None
    sync_key = os.environ.get("CONLANG_SYNC_KEY") or None
    allow_url = os.environ.get("CONLANG_SYNC_ALLOW_URL") == "1"
    rate = int(os.environ.get("CONLANG_RATE_PER_MIN", "600"))
    buckets, block = {}, threading.Lock()

    class H(BaseHTTPRequestHandler):
        server_version = PRODUCT_NAME + "/" + ENGINE_VERSION

        def log_message(self, fmt, *a):
            if os.environ.get("CONLANG_QUIET") != "1":
                sys.stderr.write("[tongueworks] %s %s\n" % (self.address_string(), fmt % a))

        def _send(self, code, obj, ctype="application/json; charset=utf-8"):
            body = obj if isinstance(obj, (bytes, bytearray)) else (
                obj.encode("utf-8") if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False).encode("utf-8"))
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if cors:
                self.send_header("Access-Control-Allow-Origin", cors)
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-API-Key, Authorization")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers()
            self.wfile.write(body)

        def _auth(self, path):
            if path in ("/", "/health", "/index.html"):
                return True
            if not api_key:
                return True
            got = self.headers.get("X-API-Key") or (self.headers.get("Authorization") or "").replace("Bearer ", "")
            return hmac.compare_digest(got or "", api_key)

        def _rate_ok(self):
            ip = self.client_address[0]
            now = time.time()
            with block:
                tokens, t0 = buckets.get(ip, (rate, now))
                tokens = min(rate, tokens + (now - t0) * rate / 60.0)
                if tokens < 1:
                    buckets[ip] = (tokens, now)
                    return False
                buckets[ip] = (tokens - 1, now)
            return True

        def _body(self, limit):
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise ValueError("body too large")
            raw = self.rfile.read(n) if n else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")

        def do_OPTIONS(self):
            self._send(204, b"")

        def _handle(self, method):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            path = u.path.rstrip("/") or "/"
            if not self._rate_ok():
                return self._send(429, {"error": "rate limited"})
            if not self._auth(path):
                return self._send(401, {"error": "missing or bad API key (X-API-Key header)"})
            try:
                if path in ("/", "/index.html") and method == "GET":
                    p = _find_web()
                    html = open(p, encoding="utf-8").read() if p else "<h1>Tongueworks</h1><p>POST /translate</p>"
                    html = html.replace("{{LANG_NAME}}", lang.spec.get("name", lang.slug)).replace("{{SLUG}}", lang.slug)
                    return self._send(200, html, "text/html; charset=utf-8")
                if path == "/health":
                    lang.refresh()
                    return self._send(200, {"ok": True, "language": lang.slug, "name": lang.spec.get("name"),
                                            "version": lang.spec.get("version"), "revision": lang.lex.get("revision"),
                                            "entries": len(lang.lex["entries"]), "review_queue": len(lang.queue()),
                                            "engine": ENGINE_VERSION, "product": PRODUCT_NAME, "auth": bool(api_key)})
                if path == "/translate":
                    body = self._body(16384) if method == "POST" else q
                    text = str(body.get("text", ""))[:2000]
                    if not text.strip():
                        return self._send(400, {"error": "text is required"})
                    r = lang.translate(text, register=body.get("register", "casual"),
                                       speaker_id=(str(body.get("speaker_id"))[:64] if body.get("speaker_id") else None))
                    return self._send(200, r)
                if path == "/lookup":
                    word = q.get("q") or q.get("word") or ""
                    lang.refresh()
                    hits = [e for e in (lang.lex["entries"].get(i) for i in lang.by_gloss.get(norm_gloss(word), []))] + lang.entries_by_form(word)
                    return self._send(200, {"query": word, "results": hits})
                if path == "/reverse":
                    body = self._body(16384) if method == "POST" else q
                    return self._send(200, lang.reverse(str(body.get("text", ""))[:2000]))
                if path == "/export":
                    fmt = q.get("format", "md")
                    if fmt == "bundle":
                        return self._send(200, lang.bundle(sync_key))
                    if fmt == "json":
                        lang.refresh()
                        return self._send(200, lang.lex)
                    which = {"md": "both", "grammar": "grammar", "dictionary": "dictionary"}.get(fmt, "both")
                    return self._send(200, lang.export_md(which), "text/markdown; charset=utf-8")
                if path == "/queue":
                    lang.refresh()
                    return self._send(200, {"items": lang.queue()})
                if path == "/stats":
                    lang.refresh()
                    return self._send(200, lang.stats())
                if path == "/sync" and method == "POST":
                    if not sync_key and not api_key and self.client_address[0] not in ("127.0.0.1", "::1"):
                        return self._send(403, {"error": "set CONLANG_SYNC_KEY (or CONLANG_API_KEY) to allow remote sync"})
                    body = self._body(32 * 1024 * 1024)
                    if body.get("url"):
                        if not allow_url:
                            return self._send(403, {"error": "URL pull disabled (CONLANG_SYNC_ALLOW_URL=1)"})
                        from urllib.request import urlopen
                        body = json.loads(urlopen(body["url"], timeout=20).read().decode("utf-8"))
                    rep = lang.sync(body, key=sync_key)
                    return self._send(200, {"ok": True, "report": rep, "revision": lang.lex.get("revision")})
                return self._send(404, {"error": "not found", "endpoints": ["GET /", "GET /health", "POST /translate",
                                                                            "GET /lookup?q=", "GET /reverse?text=", "GET /export?format=md|grammar|dictionary|bundle|json",
                                                                            "GET /queue", "GET /stats", "POST /sync"]})
            except PermissionError as ex:
                return self._send(403, {"error": str(ex)})
            except (ValueError, KeyError) as ex:
                return self._send(400, {"error": str(ex)})
            except Exception as ex:  # pragma: no cover
                return self._send(500, {"error": "%s: %s" % (type(ex).__name__, ex)})

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    return srv, lang


def serve(lang_dir, host="127.0.0.1", port=8787):
    srv, lang = make_server(lang_dir, host, port)
    print("Tongueworks: serving %s v%s on http://%s:%d  (API key: %s, CORS: %s)" % (
        lang.spec.get("name"), lang.spec.get("version"), host, port, "on" if os.environ.get("CONLANG_API_KEY") else "off",
        os.environ.get("CONLANG_CORS") or "off"), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# ============================================================================ package

def _tmpl(name, lang):
    p = os.path.join(HERE, "templates", name)
    t = open(p, encoding="utf-8").read()
    return (t.replace("{{SLUG}}", lang.slug).replace("{{LANG_NAME}}", lang.spec.get("name", lang.slug))
             .replace("{{VERSION}}", str(lang.spec.get("version"))).replace("{{ENGINE_VERSION}}", ENGINE_VERSION))


def package(lang, out_root=None):
    """Write packages/<slug>/ (engine + data + language + server + docs) and packages/<slug>.zip."""
    out_root = out_root or os.path.join(os.path.dirname(HERE), "packages")
    pdir = os.path.join(out_root, lang.slug)
    live = os.path.join(pdir, "languages", lang.slug, "lexicon.json")
    merged = None
    if os.path.exists(live):  # never lose words coined inside a previously shipped package
        try:
            inc = Language(os.path.join(pdir, "languages", lang.slug)).bundle(key="")
            inc.pop("sig", None)
            merged = lang.sync(inc, key="", take_spec=False)
        except Exception as ex:  # pragma: no cover
            merged = {"error": str(ex)}
    os.makedirs(pdir, exist_ok=True)
    for f in ("conlang.py", "english.py", "tongueworks.py"):
        shutil.copy2(os.path.join(HERE, f), os.path.join(pdir, f))
    os.makedirs(os.path.join(pdir, "data"), exist_ok=True)
    for f in os.listdir(DATA):
        if f.endswith(".json"):
            shutil.copy2(os.path.join(DATA, f), os.path.join(pdir, "data", f))
    os.makedirs(os.path.join(pdir, "web"), exist_ok=True)
    shutil.copy2(os.path.join(HERE, "templates", "web", "index.html"), os.path.join(pdir, "web", "index.html"))
    os.makedirs(os.path.join(pdir, "templates", "web"), exist_ok=True)
    for f in os.listdir(os.path.join(HERE, "templates")):
        src = os.path.join(HERE, "templates", f)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(pdir, "templates", f))
    shutil.copy2(os.path.join(HERE, "templates", "web", "index.html"), os.path.join(pdir, "templates", "web", "index.html"))
    ldir = os.path.join(pdir, "languages", lang.slug)
    os.makedirs(ldir, exist_ok=True)
    lang.refresh()
    for f in ("spec.json", "lexicon.json", "decomp.json", "english_extra.json", "review_queue.json", "CHANGELOG.md"):
        src = os.path.join(lang.dir, f)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(ldir, f))
    atomic_write(os.path.join(ldir, "GRAMMAR.md"), lang.export_md("grammar"))
    atomic_write(os.path.join(ldir, "DICTIONARY.md"), lang.export_md("dictionary"))
    for name, dest in (("server.py.tmpl", "server.py"), ("Dockerfile.tmpl", "Dockerfile"), ("run.sh.tmpl", "run.sh"),
                       ("run.bat.tmpl", "run.bat"), ("INTEGRATION.md.tmpl", "INTEGRATION.md"), ("README.md.tmpl", "README.md")):
        txt = _tmpl(name, lang)
        if dest == "run.bat":
            txt = txt.replace("\r\n", "\n").replace("\n", "\r\n")
        atomic_write(os.path.join(pdir, dest), txt)
    os.chmod(os.path.join(pdir, "run.sh"), 0o755)
    os.chmod(os.path.join(pdir, "server.py"), 0o755)
    zpath = os.path.join(out_root, lang.slug + ".zip")
    tmpz = zpath + ".tmp"
    with zipfile.ZipFile(tmpz, "w", zipfile.ZIP_DEFLATED) as z:
        for base, dirs, files in os.walk(pdir):
            dirs[:] = [d for d in dirs if d not in ("__pycache__",)]
            for f in sorted(files):
                if f.startswith(".") and f.endswith((".lock", ".tmp")):
                    continue
                full = os.path.join(base, f)
                arc = os.path.join(lang.slug, os.path.relpath(full, pdir))
                zi = zipfile.ZipInfo(arc, date_time=(2026, 1, 1, 0, 0, 0))
                zi.external_attr = (0o755 if f in ("run.sh", "server.py") else 0o644) << 16
                zi.compress_type = zipfile.ZIP_DEFLATED
                with open(full, "rb") as fh:
                    z.writestr(zi, fh.read())
    os.replace(tmpz, zpath)
    lang.log("packaged -> %s (%d bytes)" % (os.path.relpath(zpath, os.path.dirname(out_root)), os.path.getsize(zpath)))
    return {"dir": pdir, "zip": zpath, "zip_bytes": os.path.getsize(zpath), "merged_from_previous_package": merged}


# ============================================================================ CLI

def _out(obj, as_json=False):
    if as_json or not isinstance(obj, str):
        print(json.dumps(obj, ensure_ascii=False, indent=1))
    else:
        print(obj)


def _fmt_translation(r):
    L = ["native:     %s" % r["native"], "romanized:  %s" % r["romanized"], "ipa:        %s" % r["ipa"]]
    for sent in r["interlinear"]:
        cols = [(w["native"], w["gloss"], w["english"]) for w in sent]
        widths = [max(len(a), len(b), len(c)) for a, b, c in cols]
        L.append("  " + "  ".join(a.ljust(n) for (a, _, _), n in zip(cols, widths)))
        L.append("  " + "  ".join(b.ljust(n) for (_, b, _), n in zip(cols, widths)))
        L.append("  " + "  ".join(c.ljust(n) for (_, _, c), n in zip(cols, widths)))
    if r["new_words"]:
        L.append("new words (provisional, saved): " + "; ".join(
            "%s=%s%s" % (w["gloss"], w["form"], " [%s]" % w["how"] if w.get("how") else "") for w in r["new_words"]))
    return "\n".join(L)


def _lang(args):
    return Language.load(os.path.join(args.root, args.slug) if os.path.isdir(os.path.join(args.root, args.slug)) else args.slug)


def _parts(s):
    return [p.strip() for p in s.split(",") if p.strip()] if s else None


def main(argv=None):
    argv0 = os.path.basename((sys.argv[0] if argv is None else "tongueworks.py"))
    if argv0 in ("python", "python3", "-c", ""):
        argv0 = "tongueworks.py"
    ap = argparse.ArgumentParser(prog=argv0, description="Tongueworks — deterministic constructed-language engine (stdlib only; no AI at runtime). Also invoked as conlang.py.")
    ap.add_argument("--root", default=DEFAULT_LANG_ROOT, help="folder holding languages/<slug> (default %(default)s)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    sp = ap.add_subparsers(dest="cmd", required=True)

    p = sp.add_parser("recommend", help="culture text/traits -> recommended answers + rationale")
    p.add_argument("--culture", default="")
    p.add_argument("--traits", default="", help="comma list, e.g. warlike,subterranean")
    p.add_argument("--list-traits", action="store_true")
    p.add_argument("--out", help="write the draft answers JSON here")

    p = sp.add_parser("init", help="create languages/<slug>/ from onboarding answers")
    p.add_argument("slug"); p.add_argument("--from-answers", required=True); p.add_argument("--force", action="store_true")
    p.add_argument("--no-seed", action="store_true", help="skip starter lexicon")

    p = sp.add_parser("seed", help="seed grammar words + ~190-word core lexicon")
    p.add_argument("slug"); p.add_argument("--sets", default="grammar,swadesh,media")

    p = sp.add_parser("coin", help="get or coin one word (deterministic)")
    p.add_argument("slug"); p.add_argument("gloss"); p.add_argument("--pos", default="N")
    p.add_argument("--fresh-root", action="store_true", help="ignore decomposition, force a new root (old form kept as alias)")

    p = sp.add_parser("translate", help="English -> language (no AI)")
    p.add_argument("slug"); p.add_argument("text", nargs="?")
    p.add_argument("--register", default="casual", choices=["casual", "formal", "slang"])
    p.add_argument("--speaker"); p.add_argument("--file", help="one sentence per line")
    p.add_argument("--debug", action="store_true", help="include the English parse")
    p.add_argument("--parsed", help="(debug) print the parse JSON for the text instead of translating")

    p = sp.add_parser("lookup", help="find by English gloss or native form"); p.add_argument("slug"); p.add_argument("word")
    p = sp.add_parser("reverse", help="native -> gloss + rough English"); p.add_argument("slug"); p.add_argument("text")
    p = sp.add_parser("export", help="grammar + dictionary markdown")
    p.add_argument("slug"); p.add_argument("--format", default="md", choices=["md", "grammar", "dictionary", "json", "bundle"])
    p.add_argument("--out")
    p = sp.add_parser("stats"); p.add_argument("slug")
    p = sp.add_parser("audit", help="homophones, phonotactics, broken etymologies"); p.add_argument("slug")
    p = sp.add_parser("queue", help="provisional words awaiting review"); p.add_argument("slug")
    p = sp.add_parser("approve"); p.add_argument("slug"); p.add_argument("refs", nargs="*"); p.add_argument("--pos")
    p.add_argument("--all", action="store_true"); p.add_argument("--note")
    p = sp.add_parser("revise", help="re-derive a word; old form kept as alias")
    p.add_argument("slug"); p.add_argument("ref"); p.add_argument("--pos")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--parts", help="e.g. 'fire,hit,+AGENT'"); g.add_argument("--form"); g.add_argument("--reroll", action="store_true")
    p.add_argument("--reason", default=""); p.add_argument("--no-alias", action="store_true")
    p.add_argument("--sense"); p.add_argument("--register")
    p = sp.add_parser("alias"); p.add_argument("slug"); p.add_argument("ref"); p.add_argument("form"); p.add_argument("--pos"); p.add_argument("--reason", default="")
    p = sp.add_parser("add-word", help="add a cultural concept/word directly (approved)")
    p.add_argument("slug"); p.add_argument("gloss"); p.add_argument("--pos", default="N"); p.add_argument("--parts"); p.add_argument("--form")
    p.add_argument("--register"); p.add_argument("--sense"); p.add_argument("--note")
    p = sp.add_parser("add-idiom"); p.add_argument("slug"); p.add_argument("phrase"); p.add_argument("--parts", required=True)
    p.add_argument("--meaning", default=""); p.add_argument("--pos", default="INTJ")
    p = sp.add_parser("add-slang"); p.add_argument("slug"); p.add_argument("abbr"); p.add_argument("--parts", required=True); p.add_argument("--expansion")
    p = sp.add_parser("add-decomp"); p.add_argument("slug"); p.add_argument("gloss"); p.add_argument("--parts", required=True)
    p.add_argument("--pos"); p.add_argument("--note")
    p = sp.add_parser("add-pos", help="teach the English parser a word"); p.add_argument("slug"); p.add_argument("word"); p.add_argument("tags", nargs="+")
    p = sp.add_parser("evolve", help="change grammar (dotted spec keys), bump version")
    p.add_argument("slug"); p.add_argument("--set", action="append", required=True, help="key=value (value parsed as JSON if possible)")
    p.add_argument("--reason", required=True); p.add_argument("--bump", default="minor", choices=["major", "minor", "patch"])
    p = sp.add_parser("bundle", help="signed sync bundle (CONLANG_SYNC_KEY)"); p.add_argument("slug"); p.add_argument("--out")
    p = sp.add_parser("sync", help="merge a bundle file or URL"); p.add_argument("slug"); p.add_argument("--bundle"); p.add_argument("--url")
    p = sp.add_parser("push", help="push this language's signed bundle to a running server's POST /sync")
    p.add_argument("slug"); p.add_argument("--server", required=True)
    p = sp.add_parser("pull", help="merge a running server's lexicon (players' coinages) into this language")
    p.add_argument("slug"); p.add_argument("--server", required=True)
    p = sp.add_parser("serve", help="HTTP JSON API + web demo"); p.add_argument("slug")
    p.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1")); p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8787")))
    p = sp.add_parser("package", help="build packages/<slug>/ + .zip (plug-and-play)"); p.add_argument("slug"); p.add_argument("--out")
    p = sp.add_parser("demo", help="translate the bundled sample sentences"); p.add_argument("slug")
    sp.add_parser("list", help="list languages")

    a = ap.parse_args(argv)
    try:
        return _run(a)
    except (KeyError, ValueError, FileExistsError, FileNotFoundError, PermissionError) as ex:
        print("error: %s" % ex, file=sys.stderr)
        return 2
    except OSError as ex:  # urllib HTTPError/URLError
        body = ex.read().decode("utf-8", "replace") if hasattr(ex, "read") else ""
        print("error: %s %s" % (ex, body), file=sys.stderr)
        return 3


def _http(method, url, body=None):
    from urllib.request import Request, urlopen
    headers = {"Content-Type": "application/json"}
    if os.environ.get("CONLANG_API_KEY"):
        headers["X-API-Key"] = os.environ["CONLANG_API_KEY"]
    data = json.dumps(body).encode("utf-8") if body is not None else None
    with urlopen(Request(url, data=data, headers=headers, method=method), timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def _run(a):
    if a.cmd == "recommend":
        T = data_file("traits.json")
        if a.list_traits:
            return _out({k: {"keywords": v["keywords"][:8], "precision": v.get("precision", 0), "rationale": v.get("rationale", [])} for k, v in T["traits"].items()})
        r = recommend(a.culture, _parts(a.traits))
        if a.out:
            atomic_write_json(a.out, r["answers"])
        return _out(r if a.json else "traits: %s  (precision %+d -> %s)\n%s%s\n\nword order %s, cases %s, tenses %s, abbreviation %s\nconsonants: %s\nvowels: %s%s" % (
            ", ".join(r["traits"]) or "-", r["precision"], r["tier"], "\n".join("- " + x for x in r["rationale"]),
            ("\nconflicts:\n" + "\n".join("- " + c for c in r["conflicts"])) if r["conflicts"] else "",
            r["answers"]["syntax"]["word_order"], ",".join(r["answers"]["morphology"]["cases"]),
            ",".join(r["answers"]["morphology"]["tenses"]), r["answers"]["register"]["abbreviation"],
            " ".join("%s(%d)" % kv for kv in sorted(r["answers"]["phonology"]["consonants"].items(), key=lambda kv: -kv[1])),
            " ".join("%s(%d)" % kv for kv in sorted(r["answers"]["phonology"]["vowels"].items(), key=lambda kv: -kv[1])),
            ("\n(draft answers written to %s)" % a.out) if a.out else ""))
    if a.cmd == "list":
        root = a.root
        langs = [d for d in sorted(os.listdir(root)) if os.path.exists(os.path.join(root, d, "spec.json"))] if os.path.isdir(root) else []
        return _out(langs if a.json else ("\n".join(langs) or "(none)"))
    if a.cmd == "init":
        answers = load_json(a.from_answers)
        lang = init_language(a.slug, answers, a.root, a.force)
        n = 0 if a.no_seed else len(seed_language(lang))
        return _out({"created": lang.dir, "version": lang.spec["version"], "seeded": n, "traits": lang.spec.get("traits")} if a.json else
                    "created %s (v%s), seeded %d words. Next: translate, export, package." % (lang.dir, lang.spec["version"], n))
    lang = _lang(a)
    if a.cmd == "seed":
        new = seed_language(lang, tuple(_parts(a.sets)))
        return _out({"seeded": len(new)} if a.json else "seeded %d new words" % len(new))
    if a.cmd == "coin":
        ctx = {"new": [], "status": "approved" if a.fresh_root else "provisional", "created_by": "cli"}
        e = lang.ensure(a.gloss, a.pos, ctx, fresh=a.fresh_root)
        if a.json:
            return _out({"entry": e, "new": [n["gloss"] for n in ctx["new"]]})
        return _out("%s (%s) = %s /%s/  [%s]%s" % (e["gloss"], e["pos"], e["form"], e["ipa"], lang._ety_str(e) or "root",
                                                   ("  new: " + ", ".join("%s=%s" % (n["gloss"], n["form"]) for n in ctx["new"])) if ctx["new"] else "  (existing)"))
    if a.cmd == "translate":
        if a.parsed:
            return _out(lang.en.parse(a.parsed, lang.phrases()))
        texts = [l.strip() for l in open(a.file, encoding="utf-8")] if a.file else [a.text or sys.stdin.read()]
        res = []
        for t in texts:
            if not t:
                continue
            r = lang.translate(t, a.register, a.speaker, a.debug)
            res.append(r)
            if not a.json:
                print("EN: %s%s" % (t, "  [%s]" % a.register if a.register != "casual" else ""))
                print(_fmt_translation(r))
                print()
        return _out(res if len(res) > 1 else res[0]) if a.json else 0
    if a.cmd == "lookup":
        lang.refresh()
        hits = [lang.lex["entries"][i] for i in lang.by_gloss.get(norm_gloss(a.word), [])] + lang.entries_by_form(a.word)
        if a.json:
            return _out(hits)
        if not hits:
            return _out("no entry for %r (translate or coin will create it)" % a.word)
        for e in hits:
            derived = [x["form"] + " '" + x["gloss"] + "'" for x in lang.lex["entries"].values() if e["id"] in (x.get("etymology") or {}).get("parts", [])]
            print("%s (%s) = %s /%s/ [%s] status=%s%s%s" % (e["gloss"], e["pos"], e["form"], e.get("ipa"), lang._ety_str(e) or "root", e.get("status"),
                                                           "  old forms: " + ", ".join(e["aliases"]) if e.get("aliases") else "",
                                                           "\n   used in: " + ", ".join(derived[:12]) if derived else ""))
        return 0
    if a.cmd == "reverse":
        r = lang.reverse(a.text)
        return _out(r if a.json else "gloss: %s\nrough English: %s" % (r["gloss"], r["rough_english"]))
    if a.cmd == "export":
        if a.format == "bundle":
            txt = json.dumps(lang.bundle(), ensure_ascii=False, indent=1)
        elif a.format == "json":
            txt = json.dumps(lang.lex, ensure_ascii=False, indent=1)
        else:
            txt = lang.export_md({"md": "both"}.get(a.format, a.format))
        if a.out:
            atomic_write(a.out, txt)
            return _out("wrote %s (%d bytes)" % (a.out, len(txt.encode())))
        return _out(txt)
    if a.cmd == "stats":
        return _out(lang.stats())
    if a.cmd == "audit":
        return _out(lang.audit())
    if a.cmd == "queue":
        q = lang.queue()
        if a.json:
            return _out(q)
        print("%d provisional word(s):" % len(q))
        for i in q:
            print("- %-16s %-5s %-14s %-34s src: %s%s" % (i["gloss"], i["pos"], i["form"], i["how"] or "root",
                                                          (i["source"] or "")[:60], " (by %s)" % i["speaker"] if i["speaker"] else ""))
        return 0
    if a.cmd == "approve":
        return _out({"approved": lang.approve(a.refs, a.pos, a.all, a.note)})
    if a.cmd == "revise":
        e, new = lang.revise(a.ref, a.pos, _parts(a.parts), a.form, a.reroll, a.reason, not a.no_alias, a.sense, a.register)
        return _out({"entry": e, "new_parts": new} if a.json else "%s = %s [%s]  old forms kept: %s%s" % (
            e["gloss"], e["form"], lang._ety_str(e), ", ".join(e.get("aliases", [])) or "-", ("  new parts: " + ", ".join(new)) if new else ""))
    if a.cmd == "alias":
        e = lang.alias(a.ref, a.form, a.pos, a.reason)
        return _out("%s now also accepts: %s" % (e["gloss"], ", ".join(e["aliases"])))
    if a.cmd == "add-word":
        e, new = lang.add_word(a.gloss, a.pos, _parts(a.parts), a.form, a.register, a.sense, a.note)
        return _out({"entry": e, "new_parts": new} if a.json else "%s (%s) = %s [%s]" % (e["gloss"], e["pos"], e["form"], lang._ety_str(e) or "root"))
    if a.cmd == "add-idiom":
        i, new = lang.add_idiom(a.phrase, _parts(a.parts), a.meaning, a.pos)
        return _out(i)
    if a.cmd == "add-slang":
        e = lang.add_slang(a.abbr, _parts(a.parts), a.expansion)
        return _out("%s = %s" % (a.abbr, e["form"] if e else "?"))
    if a.cmd == "add-decomp":
        return _out(lang.add_decomp(a.gloss, _parts(a.parts), a.pos, a.note))
    if a.cmd == "add-pos":
        lang.add_pos(a.word, a.tags)
        return _out("ok: %s = %s" % (a.word, "/".join(a.tags)))
    if a.cmd == "evolve":
        ch = {}
        for kv in a.set:
            k, _, v = kv.partition("=")
            try:
                ch[k] = json.loads(v)
            except ValueError:
                ch[k] = v
        return _out("now v%s" % lang.evolve(ch, a.reason, a.bump))
    if a.cmd == "bundle":
        b = lang.bundle()
        if a.out:
            atomic_write_json(a.out, b)
            return _out("wrote %s%s" % (a.out, " (signed)" if b.get("sig") else " (unsigned: set CONLANG_SYNC_KEY)"))
        return _out(b)
    if a.cmd == "sync":
        if a.url:
            from urllib.request import urlopen
            b = json.loads(urlopen(a.url, timeout=30).read().decode("utf-8"))
        else:
            b = load_json(a.bundle)
        return _out(lang.sync(b))
    if a.cmd == "push":
        return _out(_http("POST", a.server.rstrip("/") + "/sync", lang.bundle()))
    if a.cmd == "pull":
        b = _http("GET", a.server.rstrip("/") + "/export?format=bundle")
        return _out(lang.sync(b, take_spec=False))
    if a.cmd == "serve":
        return serve(lang.dir, a.host, a.port)
    if a.cmd == "package":
        return _out(package(lang, a.out))
    if a.cmd == "demo":
        for t in data_file("core.json").get("samples", []):
            r = lang.translate(t, "casual", "demo")
            print("EN: " + t)
            print(_fmt_translation(r))
            print()
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
