# Tongueworks

Tongueworks is a deterministic constructed-language engine. You (or an AI assistant) design a language from a culture concept; the engine then translates English into that language **with no model at runtime**. As people use the translator, it coins new words from the language's own rules, saves them, and reuses the same form for every later speaker — so a game, film, or community can grow a language that can actually be learned.

## What it is

- **Culture-aware design.** Trait recommendations (warlike, technical, mystical, and others) suggest sounds, grammar precision, word order, and slang style.
- **A real translator, not a prompt.** English is parsed by a bundled, rule-based parser. Unknown words are coined deterministically (decomposition table, morphology, or a fresh root that respects the sound rules), saved as `provisional`, and queued for review.
- **Consistency over time.** The same gloss always gets the same form. If a designer later revises a word, the old form is kept as an alias, so existing chat still reads correctly.
- **Plug-and-play for games.** `package` writes a folder and a zip: a stdlib HTTP server, a web demo, `GRAMMAR.md`, `DICTIONARY.md`, and `INTEGRATION.md` (curl, Python, JavaScript, Unity, Godot, Lua). No pip, no internet, no AI at runtime.

## Quickstart

Requires Python 3.8+ and nothing else.

```bash
# tongueworks.py and conlang.py are the same program
python3 engine/tongueworks.py --help

# Create a language from a culture concept, or from a trait shortcut
python3 engine/tongueworks.py recommend --culture "a warlike clan of mountain orcs" --out orcish.answers.json
# python3 engine/tongueworks.py recommend --traits warlike --out orcish.answers.json
python3 engine/tongueworks.py init orcish --from-answers orcish.answers.json

# Translate — the engine does this alone
python3 engine/tongueworks.py translate orcish "Hello friend"
python3 engine/tongueworks.py translate orcish "The blacksmith forged a sword for the chief."
python3 engine/tongueworks.py translate orcish "lol gg" --register slang

# Look up a word, read native text back, export, package
python3 engine/tongueworks.py lookup orcish blacksmith
python3 engine/tongueworks.py reverse orcish "Gas tukh"
python3 engine/tongueworks.py export orcish --out orcish.md
python3 engine/tongueworks.py package orcish
```

This repository includes a worked **Orcish** example in `languages/orcish` and `demo/`:

```bash
python3 engine/tongueworks.py translate orcish "We attack at dawn!"
```

In Python:

```python
import sys
sys.path.insert(0, "engine")
from conlang import Language
print(Language.load("languages/orcish").translate("Hello friend")["romanized"])
```

## How the split works

**The engine translates. An AI (or a human) builds and reviews the language.**

| Who | Does |
|-----|------|
| Engine (no AI) | Parse English, coin unknown words deterministically, save them immediately, serve HTTP `/translate`, and keep the lexicon consistent across speakers |
| Designer (AI or human) | Onboarding and cultural design, review the provisional queue (approve or re-derive), add idioms and slang, evolve grammar with a version bump — always through engine commands (`revise`, `alias`, `add-idiom`, …), never by hand-editing JSON |

`translate --parsed` only prints the English parse, for debugging. It is not a translation path.

## Plug-and-play server

```bash
python3 engine/tongueworks.py package orcish
cd packages/orcish
./run.sh          # macOS / Linux — http://127.0.0.1:8787/
# run.bat         # Windows
```

Or serve a language already on disk:

```bash
python3 engine/tongueworks.py serve orcish
```

The server is Python's standard library only. `POST /translate` with `{"text", "register", "speaker_id"}`. Two speakers who coin the same new word get the same form.

Integration snippets (curl, Python, JavaScript, Unity C#, Godot, Lua) and an honest note that retail World of Warcraft addons cannot make outbound HTTP calls are in [engine/templates/INTEGRATION.md.tmpl](engine/templates/INTEGRATION.md.tmpl). Environment variables: `CONLANG_API_KEY`, `CONLANG_CORS`, `CONLANG_SYNC_KEY`, `HOST`, `PORT`.

Sync: the designer pulls player coinages, reviews them, and pushes a signed bundle. Losing forms become aliases; player-coined words are not dropped.

## Releases

The engine-only archive (the interpreter, English data, and package templates — no example language) is [tongueworks-engine-v1.0.0.zip](https://github.com/GeminoLibi/tongueworks/releases/download/v1.0.0/tongueworks-engine-v1.0.0.zip) on the [v1.0.0](https://github.com/GeminoLibi/tongueworks/releases/tag/v1.0.0) release.

sha256: `ac3cd0f0637cbe611f44bbda255049a93259e625ab0eefc9ca196e8334b1de23`

## Repository layout

- `engine/` — Tongueworks itself (`tongueworks.py` / `conlang.py`, `english.py`, data, package templates)
- `languages/orcish/` — a complete example language
- `demo/` — onboarding answers and scripts that rebuild the Orcish walkthrough
- `tests/` — determinism, sound-rule checks, persistence, concurrent writes, packaging, HTTP
- `tools/build_skill_refs.py` — regenerates companion-bot skill reference parts from the engine

## Tests

```bash
python3 -m unittest tests.test_engine
```

## License

MIT, copyright GeminoLibi. See [LICENSE](LICENSE).
