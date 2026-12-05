#!/usr/bin/env python3
"""english.py - deterministic, rule-based English analyzer for the conlang engine.

No AI, no network, stdlib only. Pipeline:
    tokenize -> (phrase merge) -> lemmatize -> POS tag -> chunk (NP/PP/verb group) -> clause parse

It is heuristic by design: good on the short, plain sentences players type in games;
it will mis-parse garden paths, heavy subordination and rare idioms. Extend the bundled
POS data with `conlang.py add-pos` instead of patching code.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(HERE, "data", "english.json")

PRONOUNS = {
    "i": ("I", "NOM"), "me": ("I", "ACC"), "my": ("I", "POSS"), "mine": ("I", "POSSP"), "myself": ("I", "REFL"),
    "you": ("you", "ANY"), "your": ("you", "POSS"), "yours": ("you", "POSSP"), "yourself": ("you", "REFL"),
    "yourselves": ("you (plural)", "REFL"), "ye": ("you (plural)", "ANY"),
    "he": ("he", "NOM"), "him": ("he", "ACC"), "his": ("he", "POSS"), "himself": ("he", "REFL"),
    "she": ("she", "NOM"), "her": ("she", "ACC"), "hers": ("she", "POSSP"), "herself": ("she", "REFL"),
    "it": ("it", "ANY"), "its": ("it", "POSS"), "itself": ("it", "REFL"),
    "we": ("we", "NOM"), "us": ("we", "ACC"), "our": ("we", "POSS"), "ours": ("we", "POSSP"), "ourselves": ("we", "REFL"),
    "they": ("they", "NOM"), "them": ("they", "ACC"), "their": ("they", "POSS"), "theirs": ("they", "POSSP"),
    "themselves": ("they", "REFL"),
}
INDEF_PRON = {"someone", "somebody", "something", "everyone", "everybody", "everything", "nothing", "nobody",
              "anyone", "anybody", "anything", "none"}
DETS = {"the": "DEF", "a": "INDF", "an": "INDF", "this": "this", "that": "that", "these": "this", "those": "that",
        "every": "every", "each": "each", "all": "all", "some": "some", "any": "any", "no": "no", "many": "many",
        "few": "few", "much": "much", "several": "several", "another": "another", "both": "both", "more": "more",
        "most": "most", "enough": "enough", "which": "which", "whose": "whose", "what": "what"}
PLURAL_DETS = {"these", "those", "many", "few", "several", "both", "all"}
PREPS = {"of", "to", "toward", "towards", "for", "at", "in", "on", "from", "with", "by", "into", "onto", "about",
         "under", "over", "behind", "before", "after", "near", "across", "through", "against", "without", "between",
         "among", "beside", "above", "below", "around", "during", "until", "since", "upon", "within", "beyond",
         "inside", "outside", "along", "past", "like", "off", "out"}
CLAUSE_CONJ = {"and", "or", "but", "so", "because", "if", "when", "while", "then", "until", "although", "though",
               "unless", "nor", "yet", "before", "after", "since"}
COORD = {"and", "or", "nor"}
BE = {"am": "PRS", "is": "PRS", "are": "PRS", "was": "PST", "were": "PST", "be": None, "been": "PART", "being": "ING"}
HAVE = {"have": "PRS", "has": "PRS", "had": "PST", "having": "ING"}
DO = {"do": "PRS", "does": "PRS", "did": "PST"}
MODALS = {"will": ("FUT", None), "shall": ("FUT", None), "would": ("FUT", "would"), "can": (None, "can"),
          "could": ("PST", "can"), "may": (None, "may"), "might": (None, "may"), "must": (None, "must"),
          "should": (None, "should"), "ought": (None, "should")}
WH = {"who", "whom", "what", "where", "when", "why", "how", "which", "whose"}
NEG = {"not", "never", "n't"}
TIME_ADV = {"now", "then", "soon", "later", "today", "tomorrow", "yesterday", "tonight", "always", "often",
            "sometimes", "again", "already", "still", "yet", "early", "late", "once", "ever"}
EVID_ADV = {"apparently": "REP", "reportedly": "REP", "allegedly": "REP", "probably": "INF", "maybe": "INF",
            "perhaps": "INF", "certainly": "DIR", "surely": "DIR"}
INTENSIFIERS = {"very", "too", "so", "really", "quite"}
DITRANSITIVE = {"give", "send", "tell", "show", "bring", "offer", "teach", "buy", "make", "pay", "sell", "throw",
                "hand", "promise", "lend", "feed", "ask", "get"}

TOKEN_RE = re.compile(r"[A-Za-z]+(?:[-'][A-Za-z]+)*'?|\d+(?:[.,]\d+)*|[.!?,;:]|\S")


def _pairs(s, n=2):
    out = []
    for chunk in s.split("|"):
        parts = chunk.split()
        if len(parts) >= n:
            out.append(parts)
    return out


class English:
    """Loads bundled English data (+ optional per-language extras) and parses sentences."""

    def __init__(self, extra=None, data_file=DATA_FILE):
        with open(data_file, encoding="utf-8") as f:
            d = json.load(f)
        self.lex = {}
        for pos in ("N", "V", "ADJ", "ADV", "INTJ"):
            for w in d[pos].split():
                tags = self.lex.setdefault(w, [])
                if pos not in tags:
                    tags.append(pos)
        self.irr_past, self.irr_part = {}, {}
        for base, past, part in _pairs(d["irregular_verbs"], 3):
            self.irr_past.setdefault(past, base)
            self.irr_part.setdefault(part, base)
            self.lex.setdefault(base, []).append("V") if "V" not in self.lex.get(base, []) else None
        self.irr_nouns = {pl: sg for pl, sg in _pairs(d["irregular_nouns"])}
        self.irr_adj = {w: (b, deg) for w, b, deg in _pairs(d["irregular_adj"], 3)}
        self.numbers = {w: int(v) for w, v in _pairs(d["numbers"])}
        self.no_analysis = set(d.get("no_analysis", "").split())
        self.time_nouns = set(d.get("time_nouns", "").split())
        self.person_nouns = set(d.get("person_nouns", "").split())
        for w, tags in (extra or {}).items():
            cur = self.lex.get(w.lower(), [])
            self.lex[w.lower()] = list(tags) + [t for t in cur if t not in tags]

    # ------------------------------------------------------------------ lexicon helpers
    def has(self, w, pos=None):
        tags = self.lex.get(w)
        if not tags:
            return False
        return pos is None or pos in tags

    def primary_pos(self, w):
        if w in self.lex:
            return self.lex[w][0]
        if w in self.numbers:
            return "NUM"
        return None

    def is_function_word(self, w):
        return (w in PRONOUNS or w in DETS or w in PREPS or w in CLAUSE_CONJ or w in BE or w in HAVE or w in DO
                or w in MODALS or w in WH or w in NEG)

    # ------------------------------------------------------------------ tokenizer
    def tokenize(self, text):
        raw = TOKEN_RE.findall(text)
        out = []
        for tok in raw:
            low = tok.lower()
            cap = tok[:1].isupper()
            if low in ("y'all", "yall"):
                out += [(tok, "you", cap), ("", "all", False)]
                continue
            if "'" in low and re.match(r"[a-z]", low):
                if low.endswith("n't"):
                    base = low[:-3]
                    base = {"ca": "can", "wo": "will", "ai": "is", "sha": "shall"}.get(base, base)
                    out += [(tok, base, cap), ("", "not", False)]
                    continue
                m = re.match(r"^(.*?)'(ll|re|ve|m|d|s)$", low)
                if m:
                    stem, suf = m.groups()
                    out.append((tok, stem, cap))
                    out.append(("", {"ll": "will", "re": "are", "ve": "have", "m": "am", "d": "would",
                                     "s": "'s"}[suf], False))
                    continue
                if low.endswith("s'"):
                    out += [(tok, low[:-1], cap), ("", "'s", False)]
                    continue
                low = low.replace("'", "")
            out.append((tok, low, cap))
        # 's after pronoun / wh / there / here / that = "is"
        toks = []
        for i, (t, low, cap) in enumerate(out):
            if low == "'s" and toks and toks[-1]["low"] in (set(PRONOUNS) | WH | {"there", "here", "that", "this"}) \
                    and toks[-1]["low"] not in ("his", "its", "whose"):
                low = "is"
            toks.append({"text": t or low, "low": low, "cap": cap})
        return toks

    def split_sentences(self, toks):
        sents, cur = [], []
        for t in toks:
            cur.append(t)
            if t["low"] in (".", "!", "?"):
                sents.append(cur)
                cur = []
        if cur:
            sents.append(cur)
        return [s for s in sents if any(t["low"] not in ".!?,;:" for t in s)]

    # ------------------------------------------------------------------ lemmatizer
    def _s_stems(self, w):
        r = []
        if w.endswith("ies") and len(w) > 4:
            r.append(w[:-3] + "y")
        if w.endswith("ves"):
            r += [w[:-3] + "f", w[:-3] + "fe"]
        if w.endswith("es"):
            r.append(w[:-2])
        if w.endswith("s") and not w.endswith("ss") and len(w) > 2:
            r.append(w[:-1])
        return r

    def _ed_stems(self, w):
        r = []
        if w.endswith("ied"):
            r.append(w[:-3] + "y")
        if w.endswith("ed") and len(w) > 3:
            s = w[:-2]
            r += [s, w[:-1]]
            if len(s) > 2 and s[-1] == s[-2]:
                r.append(s[:-1])
        return r

    def _ing_stems(self, w):
        r = []
        if w.endswith("ying") and len(w) > 5:
            r.append(w[:-4] + "ie")
        if w.endswith("ing") and len(w) > 4:
            s = w[:-3]
            r += [s, s + "e"]
            if len(s) > 2 and s[-1] == s[-2]:
                r.append(s[:-1])
        return r

    def _er_stems(self, w, suf):
        r = []
        if w.endswith("i" + suf):
            r.append(w[:-len(suf) - 1] + "y")
        if w.endswith(suf):
            s = w[:-len(suf)]
            r += [s, s + "e"]
            if len(s) > 2 and s[-1] == s[-2]:
                r.append(s[:-1])
        return r

    def analyses(self, w):
        """All (pos, lemma, feats) readings of a lowercased content word."""
        out = []
        for p in self.lex.get(w, []):
            out.append((p, w, {}))
        if w in self.irr_past:
            out.append(("V", self.irr_past[w], {"vform": "past"}))
        if w in self.irr_part:
            out.append(("V", self.irr_part[w], {"vform": "part"}))
        if w in self.irr_nouns:
            out.append(("N", self.irr_nouns[w], {"num": "PL"}))
        if w in self.irr_adj:
            b, deg = self.irr_adj[w]
            out.append(("ADJ", b, {"degree": deg}))
        for s in self._s_stems(w):
            if self.has(s, "N"):
                out.append(("N", s, {"num": "PL"}))
            if self.has(s, "V"):
                out.append(("V", s, {"vform": "3sg"}))
        for s in self._ed_stems(w):
            if self.has(s, "V"):
                out += [("V", s, {"vform": "past"}), ("V", s, {"vform": "part"})]
        for s in self._ing_stems(w):
            if self.has(s, "V"):
                out.append(("V", s, {"vform": "ing"}))
        for suf, deg in (("er", "COMP"), ("est", "SUPL")):
            for s in self._er_stems(w, suf):
                if self.has(s, "ADJ"):
                    out.append(("ADJ", s, {"degree": deg}))
        if w.endswith("ly") and len(w) > 4:
            for s in (w[:-2], w[:-3] + "y" if w.endswith("ily") else None, w[:-2] + "e"):
                if s and self.has(s, "ADJ"):
                    out.append(("ADV", w, {"from_adj": s}))
                    break
        seen, uniq = set(), []
        for a in out:
            k = (a[0], a[1], tuple(sorted(a[2].items())))
            if k not in seen:
                seen.add(k)
                uniq.append(a)
        if uniq:
            return uniq
        return [self._guess(w)]

    def _guess(self, w):
        f = {"unknown": True}
        if w.endswith("ing") and len(w) > 5:
            return ("V", w[:-3], dict(f, vform="ing"))
        if w.endswith("ed") and len(w) > 4:
            return ("V", w[:-2] if not w.endswith("ied") else w[:-3] + "y", dict(f, vform="past"))
        if w.endswith("ly") and len(w) > 4:
            return ("ADV", w, f)
        if re.search(r"(tion|sion|ment|ness|ity|ship|hood|dom|ism|ist|er|or|ance|ence|age)$", w):
            return ("N", w, f)
        if re.search(r"(ous|ful|less|ive|able|ible|al|ic|ish|y)$", w):
            return ("ADJ", w, f)
        if re.search(r"(ize|ise|ify|ate)$", w):
            return ("V", w, f)
        if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
            return ("N", w[:-1], dict(f, num="PL"))
        return ("N", w, f)

    # ------------------------------------------------------------------ tagger
    def tag(self, toks, phrases=None):
        """Assign pos/lemma/feats to each token. phrases: {tuple(words): (pos, key)} merged first."""
        toks = self._merge_phrases(toks, phrases or {})
        toks = self._merge_numbers(toks)
        verb_seen = False
        n = len(toks)
        for i, t in enumerate(toks):
            if "pos" in t:
                if t["pos"] in ("V", "AUX", "MOD"):
                    verb_seen = True
                continue
            w = t["low"]
            prev = toks[i - 1] if i > 0 else None
            nxt = toks[i + 1] if i + 1 < n else None
            first = i == 0 or (prev and prev.get("pos") in ("PUNCT", "CONJ", "INTJ", "SLANG", "PHRASE"))
            t["feats"] = {}
            if w in ".!?,;:":
                t.update(pos="PUNCT", lemma=w)
                if w in ",;:":
                    verb_seen = verb_seen
                continue
            if re.fullmatch(r"\d+(?:[.,]\d+)*", w):
                t.update(pos="NUM", lemma=w, feats={"value": float(w.replace(",", "")) if "." in w else int(w.replace(",", ""))})
                continue
            if w == "'s":
                t.update(pos="POSSM", lemma="'s")
                continue
            if w in ("to",) and nxt and self._verbish(nxt["low"]):
                t.update(pos="TO", lemma="to")
                continue
            if w == "there" and nxt and nxt["low"] in BE:
                t.update(pos="EXIST", lemma="there")
                continue
            if w in PRONOUNS and not (w == "that"):
                lemma, case = PRONOUNS[w]
                if w == "her":
                    case = "POSS" if (nxt and self._nominal_start(nxt)) else "ACC"
                if lemma == "you" and nxt and nxt["low"] == "all":
                    lemma = "you (plural)"
                    nxt["pos"], nxt["lemma"], nxt["feats"] = "SKIP", "all", {}
                t.update(pos="POSS" if case == "POSS" else "PRON", lemma=lemma, feats={"case": case})
                continue
            if w in INDEF_PRON:
                t.update(pos="N", lemma=w, feats={"indef": True})
                continue
            if w in WH and not (w in ("what", "which", "whose") and nxt and self._nominal_start(nxt) and nxt["low"] not in BE):
                if w == "when" and i > 0 and not first:
                    t.update(pos="CONJ", lemma="when")
                    continue
                t.update(pos="WH", lemma=w)
                continue
            if w in ("this", "that") and (not nxt or not self._nominal_start(nxt)):
                if w == "that" and prev and prev.get("pos") in ("V", "N") and nxt and nxt["low"] not in ".!?,":
                    t.update(pos="CONJ", lemma="that")
                    continue
                t.update(pos="N", lemma=w, feats={"demonstrative": True})
                continue
            if w in DETS:
                t.update(pos="DET", lemma=DETS[w], feats={"num": "PL"} if w in PLURAL_DETS else {})
                continue
            if w in NEG:
                t.update(pos="NEG", lemma="not" if w != "never" else "never")
                continue
            if w in MODALS:
                t.update(pos="MOD", lemma=w)
                verb_seen = True
                continue
            if w in BE or w in HAVE or w in DO:
                # 'have'/'do' as main verb when no verb follows soon
                q_inv = first and toks[-1]["low"] == "?"
                if (w in HAVE or w in DO) and not q_inv and not self._verb_follows(toks, i):
                    t.update(pos="V", lemma="have" if w in HAVE else "do",
                             feats={"vform": "past" if w in ("had", "did") else ("3sg" if w in ("has", "does") else "base")})
                else:
                    t.update(pos="AUX", lemma=w)
                verb_seen = True
                continue
            if w in PREPS and not (w in ("before", "after", "since", "until") and nxt and self._clause_follows(toks, i)):
                if w in ("out", "off", "back", "up", "down", "away") and nxt and nxt.get("low") in ".!?," :
                    t.update(pos="ADV", lemma=w)
                    continue
                t.update(pos="ADP", lemma=w)
                continue
            if w in CLAUSE_CONJ:
                t.update(pos="CONJ", lemma=w)
                verb_seen = False
                continue
            if w in self.numbers:
                t.update(pos="NUM", lemma=w, feats={"value": self.numbers[w]})
                continue
            if w in INTENSIFIERS:
                t.update(pos="INT", lemma=w)
                continue
            if t["cap"] and not self.lex.get(w) and not (w in self.irr_past or w in self.irr_nouns) \
                    and not any(a[0] != "N" or not a[2].get("unknown") for a in self.analyses(w)[:1] if not a[2].get("unknown")):
                t.update(pos="PROPN", lemma=t["text"], feats={})
                continue
            cands = self.analyses(w)
            tags = []
            for c in cands:
                if c[0] not in tags:
                    tags.append(c[0])
            if len(tags) == 1:
                choice = tags[0]
            else:
                ppos = prev.get("pos") if prev else None
                plow = prev["low"] if prev else ""
                nxt_tags = self._tags_of(nxt) if nxt else set()
                if ppos in ("DET", "POSS", "NUM", "ADP", "POSSM") or (ppos == "ADJ"):
                    order = ["ADJ", "N", "V"] if ("N" in nxt_tags and "ADJ" in tags) else ["N", "ADJ", "V"]
                elif ppos == "AUX" and plow in BE:
                    order = ["V", "ADJ", "N"] if any(c[2].get("vform") in ("ing", "part") for c in cands) else ["ADJ", "V", "N"]
                elif ppos in ("PRON", "AUX", "MOD", "NEG", "TO") or (ppos == "ADV" and verb_seen is False and i > 1):
                    order = ["V", "ADJ", "N"]
                    if ppos == "PRON" and prev["feats"].get("case") == "ACC":
                        order = ["N", "ADJ", "V"]
                elif ppos in ("N", "PROPN") and not verb_seen:
                    order = ["V", "N", "ADJ"]
                elif first or ppos in (None, "PUNCT", "CONJ", "INTJ", "SLANG", "PHRASE"):
                    if nxt_tags & {"DET", "PRON", "POSS", "NUM", "N", "ADP", "PROPN"} and "V" in tags:
                        order = ["V", "N", "ADJ"]
                    else:
                        order = ["N", "ADJ", "INTJ", "V"]
                elif ppos == "V":
                    order = ["N", "ADJ", "ADV", "V"]
                else:
                    order = ["N", "ADJ", "V", "ADV", "INTJ"]
                choice = next((o for o in order if o in tags), tags[0])
            # pick the reading of that POS; for V prefer by context
            rs = [c for c in cands if c[0] == choice]
            reading = rs[0]
            if choice == "V" and len(rs) > 1:
                ppos = prev.get("pos") if prev else None
                want = "part" if (ppos == "AUX" and prev["low"] in set(HAVE) | set(BE)) else "past"
                reading = next((r for r in rs if r[2].get("vform") == want), rs[0])
            t.update(pos=choice, lemma=reading[1], feats=dict(reading[2]))
            if choice == "V":
                verb_seen = True
        return [t for t in toks if t.get("pos") != "SKIP"]

    def _tags_of(self, t):
        w = t["low"]
        if w in DETS:
            return {"DET"}
        if w in PRONOUNS:
            return {"PRON"}
        if w in PREPS:
            return {"ADP"}
        if w in self.numbers or re.fullmatch(r"\d+", w):
            return {"NUM"}
        if t.get("cap") and not self.lex.get(w):
            return {"PROPN"}
        return {a[0] for a in self.analyses(w)}

    def _verbish(self, w):
        return any(a[0] == "V" for a in self.analyses(w)) and w not in DETS and w not in PRONOUNS

    def _nominal_start(self, t):
        w = t["low"]
        if w in DETS or w in self.numbers or w in PRONOUNS and PRONOUNS[w][1] == "POSS":
            return True
        if w in PREPS or w in CLAUSE_CONJ or w in BE or w in MODALS or w in NEG or w in ".!?,;:":
            return False
        tags = {a[0] for a in self.analyses(w)}
        return bool(tags & {"N", "ADJ"}) or (t.get("cap") and not self.lex.get(w))

    def _verb_follows(self, toks, i):
        for t in toks[i + 1:i + 4]:
            w = t["low"]
            if w in ".!?,;:" or w in DETS:
                return False
            if w in NEG or (w in PRONOUNS and PRONOUNS[w][1] in ("NOM", "ANY")) or w == "there":
                continue
            if self.is_function_word(w):
                return False
            return any(x[0] == "V" for x in self.analyses(w))
        return False

    def _clause_follows(self, toks, i):
        for t in toks[i + 1:i + 4]:
            if t["low"] in PRONOUNS and PRONOUNS[t["low"]][1] == "NOM":
                return True
        return False

    def _merge_phrases(self, toks, phrases):
        if not phrases:
            return toks
        maxlen = max(len(k) for k in phrases)
        out, i = [], 0
        while i < len(toks):
            hit = None
            for L in range(min(maxlen, len(toks) - i), 0, -1):
                key = tuple(t["low"] for t in toks[i:i + L])
                if key in phrases:
                    hit = (L, phrases[key])
                    break
            if hit:
                L, (pos, key) = hit
                out.append({"text": " ".join(t["text"] for t in toks[i:i + L]), "low": " ".join(
                    t["low"] for t in toks[i:i + L]), "cap": toks[i]["cap"], "pos": pos, "lemma": key,
                    "feats": {"phrase": True}})
                i += L
            else:
                out.append(toks[i])
                i += 1
        return out

    def _merge_numbers(self, toks):
        out, i = [], 0
        while i < len(toks):
            t = toks[i]
            parts = re.split(r"-", t["low"]) if "-" in t["low"] else [t["low"]]
            if "pos" not in t and all(p in self.numbers for p in parts):
                vals, j = [], i
                while j < len(toks) and "pos" not in toks[j]:
                    ps = toks[j]["low"].split("-")
                    if all(p in self.numbers for p in ps):
                        vals += [self.numbers[p] for p in ps]
                        j += 1
                    elif toks[j]["low"] == "and" and j + 1 < len(toks) and toks[j + 1]["low"] in self.numbers and vals and vals[-1] >= 100:
                        j += 1
                    else:
                        break
                total, cur = 0, 0
                for v in vals:
                    if v in (100,):
                        cur = max(cur, 1) * v
                    elif v >= 1000:
                        total += max(cur, 1) * v
                        cur = 0
                    else:
                        cur += v
                total += cur
                out.append({"text": " ".join(x["text"] for x in toks[i:j]), "low": " ".join(x["low"] for x in toks[i:j]),
                            "cap": t["cap"], "pos": "NUM", "lemma": str(total), "feats": {"value": total}})
                i = j
            else:
                out.append(t)
                i += 1
        return out

    # ------------------------------------------------------------------ chunker / parser
    def parse(self, text, phrases=None):
        """Parse text into a list of sentence dicts (see README 'Parse format')."""
        toks = self.tokenize(text)
        sents = []
        for s in self.split_sentences(toks):
            tagged = self.tag(s, phrases)
            sents.append(self.parse_sentence(tagged))
        return sents

    def parse_sentence(self, toks):
        punct = toks[-1]["low"] if toks and toks[-1]["pos"] == "PUNCT" and toks[-1]["low"] in ".!?" else "."
        body = [t for t in toks if not (t["pos"] == "PUNCT" and t["low"] in ".!?")]
        # leading/trailing interjections, slang and fixed phrases
        intj = []
        while body and body[0]["pos"] in ("INTJ", "SLANG", "PHRASE"):
            intj.append(body.pop(0))
            if body and body[0]["pos"] == "PUNCT":
                body.pop(0)
        tail = []
        while body and body[-1]["pos"] in ("INTJ", "SLANG", "PHRASE"):
            tail.insert(0, body.pop())
            if body and body[-1]["pos"] == "PUNCT":
                body.pop()
        # vocatives: "friend, how are you" / "we attack, brothers"
        vocs = []
        nominal = ("N", "PROPN", "ADJ", "DET", "POSS", "PRON", "NUM")
        commas = [k for k, t in enumerate(body) if t["pos"] == "PUNCT" and t["low"] == ","]
        if commas:
            k = commas[0]
            left, right = body[:k], body[k + 1:]
            if left and all(t["pos"] in nominal for t in left) and self._has_verb(right):
                vocs.append(left)
                body = right
        commas = [k for k, t in enumerate(body) if t["pos"] == "PUNCT" and t["low"] == ","]
        if commas:
            k = commas[-1]
            left, right = body[:k], body[k + 1:]
            if right and all(t["pos"] in nominal for t in right) and self._has_verb(left):
                vocs.append(right)
                body = left
        vocatives = [c for v in vocs for c in self.chunk(v) if c["type"] == "NP"]
        # split into clauses at conjunctions/commas where both sides have a verb
        clauses, cur, conj = [], [], None
        for k, t in enumerate(body):
            if t["pos"] in ("CONJ",) or (t["pos"] == "PUNCT" and t["low"] in ",;"):
                rest = body[k + 1:]
                if self._has_verb(cur) and self._has_verb(rest) and not (t["lemma"] in COORD and self._np_then_no_verb(rest)):
                    clauses.append((conj, cur))
                    cur, conj = [], (t["lemma"] if t["pos"] == "CONJ" else None)
                    continue
                if t["pos"] == "CONJ" and not cur:
                    conj = t["lemma"]
                    continue
                if t["pos"] == "PUNCT":
                    continue
            cur.append(t)
        if cur or not clauses:
            clauses.append((conj, cur))
        parsed = []
        prev_subj = None
        for idx, (cj, ctoks) in enumerate(clauses):
            cl = self.parse_clause(ctoks, punct, idx == 0)
            cl["conj"] = cj
            if cl["subject"] is None and cl["mood"] != "IMP" and prev_subj is not None and cl["verb"]:
                cl["subject_elided"] = True
            if cl["subject"] is not None:
                prev_subj = cl["subject"]
            parsed.append(cl)
        stype = "question" if punct == "?" or any(c["question"] for c in parsed) else (
            "command" if parsed and parsed[0]["mood"] == "IMP" else "statement")
        return {"type": stype, "punct": punct, "interjections": [self._intj(t) for t in intj + tail], "vocatives": vocatives,
                "clauses": parsed, "tokens": [(t["text"], t["pos"], t["lemma"]) for t in toks]}

    def _intj(self, t):
        return {"lemma": t["lemma"], "pos": t["pos"], "text": t["text"]}

    def _has_verb(self, toks):
        return any(t["pos"] in ("V", "MOD") or (t["pos"] == "AUX") for t in toks)

    def _np_then_no_verb(self, toks):
        return not self._has_verb(toks)

    def chunk(self, toks):
        chunks, i, n = [], 0, len(toks)
        while i < n:
            t = toks[i]
            p = t["pos"]
            if p in ("DET", "POSS", "NUM", "ADJ", "N", "PROPN", "PRON", "INT") and not (
                    p == "INT" and not (i + 1 < n and toks[i + 1]["pos"] == "ADJ")):
                np, i = self._np(toks, i)
                if np is None:
                    i += 1
                    continue
                # NP 'and' NP coordination
                while i + 1 < n and toks[i]["pos"] == "CONJ" and toks[i]["lemma"] in COORD and \
                        toks[i + 1]["pos"] in ("DET", "POSS", "NUM", "ADJ", "N", "PROPN", "PRON"):
                    cj = toks[i]["lemma"]
                    np2, j = self._np(toks, i + 1)
                    if np2 is None:
                        break
                    if np.get("coord_conj") == cj:
                        np["coord"].append(np2)
                    else:
                        np = {"type": "NP", "coord": [np, np2], "coord_conj": cj, "plural": True,
                              "head": None, "hpos": "COORD"}
                    i = j
                # NP of NP -> genitive
                if i + 1 < n and toks[i]["lemma"] == "of" and toks[i]["pos"] == "ADP":
                    of_np, j = self._np(toks, i + 1)
                    if of_np is not None:
                        while j + 1 < n and toks[j]["pos"] == "CONJ" and toks[j]["lemma"] in COORD:
                            np2, j2 = self._np(toks, j + 1)
                            if np2 is None:
                                break
                            of_np = {"type": "NP", "coord": [of_np, np2] if of_np.get("hpos") != "COORD" else of_np["coord"] + [np2],
                                     "coord_conj": toks[j]["lemma"], "plural": True, "head": None, "hpos": "COORD"}
                            j = j2
                        tgt = np["coord"][-1] if np.get("hpos") == "COORD" else np
                        tgt["of"] = of_np
                        i = j
                chunks.append(np)
                continue
            if p == "ADP":
                if i + 1 < n:
                    np, j = self._np(toks, i + 1)
                    if np is not None:
                        while j + 1 < n and toks[j]["pos"] == "CONJ" and toks[j]["lemma"] in COORD:
                            np2, j2 = self._np(toks, j + 1)
                            if np2 is None:
                                break
                            np = {"type": "NP", "coord": [np, np2], "coord_conj": toks[j]["lemma"], "plural": True,
                                  "head": None, "hpos": "COORD"}
                            j = j2
                        chunks.append({"type": "PP", "prep": t["lemma"], "np": np})
                        i = j
                        continue
                    if toks[i + 1]["pos"] == "WH":
                        chunks.append({"type": "PP", "prep": t["lemma"], "np": {"type": "NP", "head": toks[i + 1]["lemma"], "hpos": "WH", "plural": False}})
                        i += 2
                        continue
                chunks.append({"type": "ADV", "lemma": t["lemma"], "time": False})
                i += 1
                continue
            if p in ("AUX", "MOD", "V", "NEG"):
                vtoks = []
                while i < n and (toks[i]["pos"] in ("AUX", "MOD", "V", "NEG") or (
                        toks[i]["pos"] == "ADV" and i + 1 < n and toks[i + 1]["pos"] in ("V", "AUX", "NEG")) or (
                        toks[i]["pos"] == "TO" and vtoks and vtoks[-1]["lemma"] == "go" and vtoks[-1]["feats"].get("vform") == "ing")):
                    vtoks.append(toks[i])
                    i += 1
                    # stop after a main verb unless followed by another verb via 'to'
                    if vtoks[-1]["pos"] == "V" and not (vtoks[-1]["lemma"] == "go" and vtoks[-1]["feats"].get("vform") == "ing"
                                                        and i < n and toks[i]["pos"] == "TO"):
                        break
                chunks.append({"type": "VERB", "toks": vtoks})
                continue
            if p == "TO":
                if i + 1 < n and toks[i + 1]["pos"] == "V":
                    chunks.append({"type": "INF", "lemma": toks[i + 1]["lemma"]})
                    i += 2
                    continue
                i += 1
                continue
            if p == "ADV" or p == "INT":
                low = t["low"]
                chunks.append({"type": "ADV", "lemma": t["feats"].get("from_adj") or t["lemma"], "from_adj": bool(t["feats"].get("from_adj")),
                               "time": low in TIME_ADV, "evid": EVID_ADV.get(low), "word": low})
                i += 1
                continue
            if p == "WH":
                chunks.append({"type": "WH", "lemma": t["lemma"]})
                i += 1
                continue
            if p == "EXIST":
                chunks.append({"type": "EXIST"})
                i += 1
                continue
            if p in ("INTJ", "SLANG", "PHRASE"):
                chunks.append({"type": "INTJ", "lemma": t["lemma"], "pos": p, "text": t["text"]})
                i += 1
                continue
            if p == "CONJ":
                chunks.append({"type": "CONJ", "lemma": t["lemma"]})
                i += 1
                continue
            i += 1
        return chunks

    def _np(self, toks, i):
        n = len(toks)
        np = {"type": "NP", "head": None, "hpos": None, "plural": False, "det": None, "quant": [], "num": None,
              "adjs": [], "mods": [], "poss": None, "of": None, "case_hint": None, "text": ""}
        start = i
        if i < n and toks[i]["pos"] == "PRON":
            t = toks[i]
            np.update(head=t["lemma"], hpos="PRON", case_hint=t["feats"].get("case"),
                      plural=t["lemma"] in ("we", "they", "you (plural)"))
            np["text"] = t["text"]
            return np, i + 1
        while i < n and toks[i]["pos"] in ("DET", "POSS", "NUM"):
            t = toks[i]
            if t["pos"] == "DET":
                if t["lemma"] in ("DEF", "INDF"):
                    np["det"] = t["lemma"]
                elif t["lemma"] in ("this", "that"):
                    np["det"] = t["lemma"]
                    if t["feats"].get("num") == "PL":
                        np["plural"] = True
                else:
                    np["quant"].append(t["lemma"])
                    if t["feats"].get("num") == "PL":
                        np["plural"] = True
            elif t["pos"] == "POSS":
                np["poss"] = {"type": "NP", "head": t["lemma"], "hpos": "PRON", "plural": t["lemma"] in ("we", "they"),
                              "case_hint": "POSS"}
            else:
                np["num"] = t["feats"].get("value")
                if np["num"] not in (1,):
                    np["plural"] = True
            i += 1
        while i < n and (toks[i]["pos"] == "ADJ" or (toks[i]["pos"] == "INT" and i + 1 < n and toks[i + 1]["pos"] == "ADJ")):
            if toks[i]["pos"] == "INT":
                np["adjs"].append({"lemma": toks[i]["lemma"], "pos": "ADV", "degree": None})
            else:
                np["adjs"].append({"lemma": toks[i]["lemma"], "pos": "ADJ", "degree": toks[i]["feats"].get("degree")})
            i += 1
        nouns = []
        while i < n and toks[i]["pos"] in ("N", "PROPN"):
            nouns.append(toks[i])
            i += 1
            if i < n and toks[i]["pos"] == "POSSM":
                break
        if not nouns:
            if np["adjs"]:
                a = np["adjs"].pop()
                np.update(head=a["lemma"], hpos="ADJ")
            elif np["num"] is not None:
                np.update(head=str(np["num"]), hpos="NUM")
            elif np["quant"]:
                np.update(head=np["quant"].pop(), hpos="QUANT")
            elif np["det"] in ("this", "that"):
                np.update(head=np["det"], hpos="N")
                np["det"] = None
            else:
                return None, start
        else:
            h = nouns[-1]
            np.update(head=h["lemma"], hpos=h["pos"])
            if h["feats"].get("num") == "PL":
                np["plural"] = True
            np["mods"] = [x["lemma"] for x in nouns[:-1]]
            if h["pos"] == "PROPN" and len(nouns) > 1 and all(x["pos"] == "PROPN" for x in nouns):
                np["head"] = " ".join(x["lemma"] for x in nouns)
                np["mods"] = []
        np["text"] = " ".join(t["text"] for t in toks[start:i])
        if i < n and toks[i]["pos"] == "POSSM":
            # NP 's NP
            owner = np
            nxt, j = self._np(toks, i + 1)
            if nxt is not None:
                nxt["poss"] = owner
                return nxt, j
            return owner, i + 1
        return np, i

    def parse_clause(self, toks, punct, is_first):
        chunks = self.chunk(toks)
        cl = {"subject": None, "verb": None, "objects": [], "iobj": None, "obliques": [], "complement": None,
              "advs": [], "neg": False, "tense": "PRS", "aspect": None, "voice": "ACT", "mood": "IND",
              "modal": None, "question": None, "wh": None, "wh_role": None, "intj": [], "inf": None,
              "copula": False, "existential": False, "evid": None, "fragment": False, "chunks_debug": [c["type"] for c in chunks]}
        cl["intj"] = [c for c in chunks if c["type"] == "INTJ"]
        chunks = [c for c in chunks if c["type"] not in ("INTJ", "CONJ")]
        if chunks and chunks[0]["type"] == "WH":
            cl["wh"] = chunks.pop(0)["lemma"]
            cl["question"] = "wh"
        if any(c["type"] == "EXIST" for c in chunks):
            cl["existential"] = True
            chunks = [c for c in chunks if c["type"] != "EXIST"]
        vidx = [k for k, c in enumerate(chunks) if c["type"] == "VERB"]
        if not vidx:
            cl["fragment"] = True
            cl["objects"] = [c for c in chunks if c["type"] == "NP"]
            cl["obliques"] = [(c["prep"], c["np"]) for c in chunks if c["type"] == "PP"]
            cl["advs"] = [c for c in chunks if c["type"] == "ADV"]
            if punct == "?":
                cl["question"] = cl["question"] or "yn"
            return cl
        v0 = vidx[0]
        vtoks = list(chunks[v0]["toks"])
        before = chunks[:v0]
        after = chunks[v0 + 1:]
        # inversion: AUX/MOD + NP + (VERB) ...
        inverted = False
        if all(t["pos"] in ("AUX", "MOD", "NEG") for t in vtoks) and after and after[0]["type"] == "NP" and \
                not any(c["type"] == "NP" for c in before) and (punct == "?" or cl["wh"] or is_first and not before):
            if len(vidx) > 1 and vidx[1] == v0 + 2:
                cl["subject"] = after[0]
                vtoks += chunks[vidx[1]]["toks"]
                after = chunks[vidx[1] + 1:]
                inverted = True
            elif vtoks[0]["low"] in BE and punct == "?":
                cl["subject"] = after[0]
                after = after[1:]
                inverted = True
        if inverted and not cl["wh"]:
            cl["question"] = "yn"
        elif punct == "?" and not cl["question"]:
            cl["question"] = "yn"
        self._verb_group(vtoks, cl)
        if not inverted:
            nps_before = [c for c in before if c["type"] == "NP"]
            if nps_before:
                cl["subject"] = nps_before[0]
                for extra in nps_before[1:]:
                    cl["objects"].append(extra)
        for c in before:
            if c["type"] == "WH" and not cl["wh"]:
                cl["wh"], cl["question"] = c["lemma"], "wh"
            if c["type"] == "PP":
                cl["obliques"].append((c["prep"], c["np"]))
            elif c["type"] == "ADV":
                cl["advs"].append(c)
        nps_after = []
        for c in after:
            if c["type"] == "NP":
                nps_after.append(c)
            elif c["type"] == "PP":
                cl["obliques"].append((c["prep"], c["np"]))
            elif c["type"] == "ADV":
                cl["advs"].append(c)
            elif c["type"] == "INF":
                cl["inf"] = c["lemma"]
            elif c["type"] == "WH":
                cl["wh"] = cl["wh"] or c["lemma"]
            elif c["type"] == "VERB":
                # serial verbs we could not group: treat extra main verb as infinitive complement
                vs = [t for t in c["toks"] if t["pos"] == "V"]
                if vs and not cl["inf"]:
                    cl["inf"] = vs[-1]["lemma"]
        if cl["existential"]:
            if nps_after:
                cl["subject"] = nps_after.pop(0)
            cl["verb"] = "exist"
            cl["copula"] = False
        if cl["copula"]:
            if nps_after:
                cl["complement"] = nps_after.pop(0)
            else:
                adjs = [c for c in after if c["type"] == "ADV" and c.get("from_adj") is False and self.has(c["lemma"], "ADJ")]
                if adjs:
                    cl["complement"] = {"type": "NP", "head": adjs[0]["lemma"], "hpos": "ADJ", "plural": False}
                    cl["advs"].remove(adjs[0])
            if cl["complement"] is None and cl["wh"]:
                cl["wh_role"] = "complement"
        if len(nps_after) >= 2 and cl["verb"] in DITRANSITIVE:
            cl["iobj"] = nps_after[0]
            cl["objects"] += nps_after[1:]
        else:
            cl["objects"] += nps_after
        # wh role
        if cl["wh"] and not cl["wh_role"]:
            if cl["wh"] in ("who", "what", "whom", "which"):
                if cl["subject"] is None:
                    cl["wh_role"] = "subject"
                elif cl["copula"] and cl["complement"] is None:
                    cl["wh_role"] = "complement"
                elif not cl["objects"]:
                    cl["wh_role"] = "object"
                else:
                    cl["wh_role"] = "adjunct"
            else:
                cl["wh_role"] = "adjunct"
        # imperative: no subject, base verb, first clause or after 'and'
        if cl["subject"] is None and cl["wh_role"] != "subject" and cl["verb"] and not cl["existential"] and \
                cl["question"] is None and not cl["copula_aux_only"]:
            cl["mood"] = "IMP"
        # passive with by-agent -> active
        if cl["voice"] == "PASS":
            agents = [o for o in cl["obliques"] if o[0] == "by"]
            if agents:
                cl["obliques"].remove(agents[0])
                patient = cl["subject"]
                cl["subject"] = agents[0][1]
                if patient:
                    cl["objects"].insert(0, patient)
                cl["voice"] = "ACT"
        for a in list(cl["advs"]):
            if a.get("evid"):
                cl["evid"] = a["evid"]
        return cl

    def _verb_group(self, vtoks, cl):
        tense, aspect, voice, neg, modal = None, None, "ACT", False, None
        main = None
        be_seen = have_seen = False
        cl["copula_aux_only"] = False
        for t in vtoks:
            w, p = t["low"], t["pos"]
            if p == "NEG":
                neg = True
                if t["lemma"] == "never":
                    cl["advs"].append({"type": "ADV", "lemma": "ever", "time": True, "word": "ever"})
                continue
            if p == "MOD":
                mt, mm = MODALS[w]
                if mt and tense is None:
                    tense = mt
                if mm and mm != "would":
                    modal = mm
                continue
            if p == "ADV":
                cl["advs"].append({"type": "ADV", "lemma": t["feats"].get("from_adj") or t["lemma"],
                                   "from_adj": bool(t["feats"].get("from_adj")), "time": w in TIME_ADV,
                                   "evid": EVID_ADV.get(w), "word": w})
                continue
            if p == "TO":
                continue
            if p == "AUX":
                if w in BE:
                    be_seen = True
                    if BE[w] in ("PRS", "PST") and tense is None:
                        tense = BE[w]
                elif w in HAVE:
                    have_seen = True
                    if HAVE[w] in ("PRS", "PST") and tense is None:
                        tense = HAVE[w]
                elif w in DO:
                    if DO[w] and tense is None:
                        tense = DO[w]
                continue
            if p == "V":
                if t["lemma"] == "go" and t["feats"].get("vform") == "ing" and be_seen and vtoks.index(t) < len(vtoks) - 1:
                    tense = "FUT"
                    be_seen = False
                    continue
                main = t
        if main is not None:
            vf = main["feats"].get("vform")
            if vf == "ing" and be_seen:
                aspect = "PROG"
            elif vf == "part" and have_seen:
                aspect = "PERF"
            elif vf in ("part", "past") and be_seen:
                voice = "PASS"
            if tense is None:
                tense = "PST" if vf == "past" else "PRS"
            cl["verb"] = main["lemma"]
        else:
            if be_seen:
                cl["copula"] = True
                cl["verb"] = "be"
            elif have_seen:
                cl["verb"] = "have"
            elif modal:
                cl["verb"] = None
            cl["copula_aux_only"] = be_seen
            if tense is None:
                tense = "PRS"
        cl.update(tense=tense or "PRS", aspect=aspect, voice=voice, neg=neg, modal=modal)


if __name__ == "__main__":
    import sys
    e = English()
    print(json.dumps(e.parse(" ".join(sys.argv[1:])), indent=1, default=str))
