#!/usr/bin/env python3
"""Engine tests: determinism, no-duplicate, phonotactics, persistence, concurrency, sync, server, package.
Run: python3 tests/test_engine.py   (stdlib unittest; ~20 s)"""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "engine")
sys.path.insert(0, ENGINE)
import conlang  # noqa: E402

ORC = json.load(open(os.path.join(ROOT, "demo", "orcish.answers.json")))
TECH = json.load(open(os.path.join(ROOT, "demo", "vetari.answers.json")))
GLOSSES = ("river stone shield spear helmet ghost dragon wizard healer darkness fearless kingdom warlord sunrise "
           "fireplace bloodlust axe tower bridge storm lightning crown banner drum feast hero coward rune map ship "
           "wheel rope chain cage throne ring signal network sensor protocol error message logic theory engine").split()


def make(tmp, answers, slug, seed=True):
    lang = conlang.init_language(slug, answers, root=tmp)
    if seed:
        conlang.seed_language(lang)
    return lang


def cli(*args, root):
    return subprocess.run([sys.executable, os.path.join(ENGINE, "conlang.py"), "--root", root, "--json"] + list(args),
                          capture_output=True, text=True, timeout=120)


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="conlang-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_determinism_across_fresh_languages(self):
        a = make(os.path.join(self.tmp, "a"), ORC, "orc")
        b = make(os.path.join(self.tmp, "b"), ORC, "orc")
        self.assertEqual({k: e["form"] for k, e in a.lex["entries"].items()},
                         {k: e["form"] for k, e in b.lex["entries"].items()})
        for g in GLOSSES:
            self.assertEqual(a.ensure(g, "N")["form"], b.ensure(g, "N")["form"], g)
        s = "The blacksmith forged a sword for the chief."
        self.assertEqual(a.translate(s)["romanized"], b.translate(s)["romanized"])
        other = make(os.path.join(self.tmp, "c"), ORC, "orc-two")  # different slug -> different words
        self.assertNotEqual(a.find("sword", "N")["form"], other.find("sword", "N")["form"])

    def test_no_duplicates(self):
        lang = make(self.tmp, ORC, "orc")
        n = len(lang.lex["entries"])
        e1 = lang.ensure("blacksmith", "N")
        e2 = lang.ensure("blacksmith", "N")
        self.assertEqual(e1["id"], e2["id"])
        r1 = lang.translate("The troll shaman forged a hammer.")
        r2 = lang.translate("The troll shaman forged a hammer.")
        self.assertTrue(r1["new_words"])
        self.assertEqual(r2["new_words"], [])
        self.assertEqual(r1["romanized"], r2["romanized"])
        keys = [(e["gloss"], e["pos"]) for e in lang.lex["entries"].values()]
        self.assertEqual(len(keys), len(set(keys)))
        forms = [e["form"] for e in lang.lex["entries"].values() if (e.get("etymology") or {}).get("type") != "abbrev"]
        self.assertEqual(len(forms), len(set(forms)), "homophones among non-abbreviation entries")
        self.assertGreater(len(lang.lex["entries"]), n)

    def test_phonotactics_valid(self):
        for answers, slug in ((ORC, "orc"), (TECH, "tech")):
            lang = make(os.path.join(self.tmp, slug), answers, slug)
            for g in GLOSSES:
                lang.ensure(g, "N")
            lang.translate("lol gg brb omg afk wp")
            bad = [(e["gloss"], e["form"], lang.ph.errors(e["form"])) for e in lang.lex["entries"].values()
                   if lang.ph.errors(e["form"])]
            self.assertEqual(bad, [], slug)
            self.assertEqual(lang.audit()["homophones"], [], slug)

    def test_derivation_and_flags(self):
        lang = make(self.tmp, ORC, "orc")
        bs = lang.ensure("blacksmith", "N")
        self.assertEqual(bs["etymology"]["part_glosses"], ["fire", "hit"])
        self.assertIn("AGENT", bs["etymology"]["suffixes"])
        hunter = lang.ensure("hunter", "N")
        self.assertEqual(hunter["etymology"]["part_glosses"], ["hunt"])
        fresh = lang.ensure("blacksmith", "N", fresh=True)
        self.assertEqual(fresh["etymology"]["type"], "root")
        self.assertIn(bs["form"], fresh["aliases"])

    def test_persistence_across_processes(self):
        r = cli("init", "orc", "--from-answers", os.path.join(ROOT, "demo", "orcish.answers.json"), root=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        r1 = json.loads(cli("translate", "orc", "The wyvern devoured the goblin king.", "--speaker", "a", root=self.tmp).stdout)
        new = {w["gloss"]: w["form"] for w in r1["new_words"]}
        self.assertIn("wyvern", new)
        r2 = json.loads(cli("translate", "orc", "The wyvern devoured the goblin king.", "--speaker", "b", root=self.tmp).stdout)
        self.assertEqual(r2["new_words"], [])
        self.assertEqual(r1["romanized"], r2["romanized"])
        look = json.loads(cli("lookup", "orc", "wyvern", root=self.tmp).stdout)
        self.assertEqual(look[0]["form"], new["wyvern"])
        self.assertEqual(look[0]["status"], "provisional")
        self.assertEqual(look[0]["speaker"], "a")

    def test_concurrent_writers(self):
        make(self.tmp, ORC, "orc")
        code = ("import sys,json;sys.path.insert(0,%r);import conlang;L=conlang.Language(%r);"
                "out={}\n"
                "for i in range(6):\n"
                "  r=L.translate('The %%s gnoll ate %%s berries near the shared basilisk.'%%(sys.argv[1],['wyrm','kraken','yeti','ogre','imp','naga'][i]),speaker_id=sys.argv[1])\n"
                "  out.update({w['gloss']:w['form'] for w in r['new_words']})\n"
                "out['basilisk']=L.find('basilisk','N')['form'];print(json.dumps(out))") % (ENGINE, os.path.join(self.tmp, "orc"))
        names = ["red", "blue", "green", "old", "young", "big", "small", "dark"]
        procs = [subprocess.Popen([sys.executable, "-c", code, n], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in names]
        outs = []
        for p in procs:
            o, e = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, e)
            outs.append(json.loads(o))
        lex = json.load(open(os.path.join(self.tmp, "orc", "lexicon.json")))  # valid JSON = no torn write
        ents = list(lex["entries"].values())
        keys = [(e["gloss"], e["pos"]) for e in ents]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len({o["basilisk"] for o in outs}), 1, "all writers must agree on a shared new word")
        final = conlang.Language(os.path.join(self.tmp, "orc"))
        for o in outs:  # every word any writer coined is on disk with exactly the form that writer saw
            for gloss, form in o.items():
                if gloss != "basilisk":
                    hits = [e for e in final.lex["entries"].values() if e["gloss"] == gloss]
                    self.assertTrue(hits, gloss)
                    self.assertIn(form, [h["form"] for h in hits])
        self.assertGreaterEqual(len(set().union(*[set(o) for o in outs])), 8)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "orc", ".lexicon.lock")))

    def test_revise_keeps_old_form_parsable(self):
        lang = make(self.tmp, ORC, "orc")
        r = lang.translate("The blacksmith forged a sword.")
        old = lang.find("forge", "V")["form"]
        e, _ = lang.revise("forge", "V", parts=["fire", "shape:V"], reason="test")
        self.assertNotEqual(e["form"], old)
        self.assertIn(old, e["aliases"])
        rev = lang.reverse(r["romanized"])
        self.assertIn("forge-PST", rev["gloss"])
        self.assertNotEqual(lang.translate("The blacksmith forged a sword.")["romanized"], r["romanized"])

    def test_sync_merges_without_losing_words(self):
        bot = make(os.path.join(self.tmp, "bot"), ORC, "orc")
        game = make(os.path.join(self.tmp, "game"), ORC, "orc")
        game.translate("The wyvern ate the goblin.", speaker_id="player")
        bot.translate("The wyvern ate the goblin.")
        bot.revise("wyvern", "N", parts=["fire", "snake"], reason="review")
        game.translate("A basilisk appeared.", speaker_id="player2")  # coined during review
        rep = game.sync(bot.bundle(key="k"), key="k")
        self.assertIn("wyvern", rep["updated"])
        self.assertTrue(game.find("basilisk", "N"))
        w = game.find("wyvern", "N")
        self.assertEqual(w["form"], bot.find("wyvern", "N")["form"])
        self.assertTrue(w["aliases"])
        b = bot.bundle(key="k")
        b["lexicon"]["entries"]["x"] = {}
        with self.assertRaises(PermissionError):
            game.sync(b, key="k")

    def test_server_concurrent_and_auth(self):
        make(self.tmp, ORC, "orc")
        os.environ["CONLANG_API_KEY"] = "secret"
        os.environ["CONLANG_QUIET"] = "1"
        try:
            srv, lang = conlang.make_server(os.path.join(self.tmp, "orc"), "127.0.0.1", 0)
        finally:
            del os.environ["CONLANG_API_KEY"]
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = "http://127.0.0.1:%d" % port

        def post(text, sp, key="secret"):
            req = urllib.request.Request(base + "/translate", method="POST", data=json.dumps({"text": text, "speaker_id": sp}).encode(),
                                         headers={"Content-Type": "application/json", "X-API-Key": key})
            return json.load(urllib.request.urlopen(req, timeout=30))
        res = []
        ths = [threading.Thread(target=lambda i=i: res.append(post("The manticore guards the %s gate." % ["north", "south", "east", "west"][i % 4], "p%d" % i))) for i in range(12)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(len(res), 12)
        forms = {r["interlinear"][0][0]["native"] for r in res}
        self.assertEqual(len(forms), 1, "same new word for every concurrent speaker")
        self.assertEqual(json.load(urllib.request.urlopen(base + "/health"))["ok"], True)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            post("hello", "x", key="wrong")
        self.assertEqual(cm.exception.code, 401)
        srv.shutdown()

    def test_package_is_standalone(self):
        lang = make(os.path.join(self.tmp, "langs"), ORC, "orc")
        info = conlang.package(lang, out_root=os.path.join(self.tmp, "pk"))
        dest = os.path.join(self.tmp, "unzipped")
        zipfile.ZipFile(info["zip"]).extractall(dest)
        code = ("import sys;sys.path.insert(0,'orc');from conlang import Language;"
                "print(Language.load('orc/languages/orc').translate('We attack at dawn!').romanized)")
        r = subprocess.run([sys.executable, "-I", "-c", code], cwd=dest, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), lang.translate("We attack at dawn!")["romanized"])
        for f in ("server.py", "run.sh", "run.bat", "Dockerfile", "INTEGRATION.md", "web/index.html",
                  "languages/orc/GRAMMAR.md", "languages/orc/DICTIONARY.md", "languages/orc/review_queue.json"):
            self.assertTrue(os.path.exists(os.path.join(dest, "orc", f)), f)

    def test_stdlib_only(self):
        std = set(sys.stdlib_module_names) | {"english", "conlang"}
        for f in ("conlang.py", "english.py"):
            tree = ast.parse(open(os.path.join(ENGINE, f)).read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    mods = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    mods = [(node.module or "").split(".")[0]]
                else:
                    continue
                for m in mods:
                    self.assertIn(m, std, "%s imports non-stdlib %s" % (f, m))


if __name__ == "__main__":
    unittest.main(verbosity=2)
