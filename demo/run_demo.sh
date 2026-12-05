#!/bin/sh
# End-to-end Orcish demo. Every translation below is produced by engine/tongueworks.py alone:
# no LLM, no network. Re-running from scratch yields identical forms (deterministic).
set -e
cd "$(dirname "$0")/.."
E="python3 engine/tongueworks.py"
rm -rf languages/orcish packages/orcish packages/orcish.zip
echo "### 1. onboarding answers -> init + starter lexicon"
$E recommend --culture "$(python3 -c 'import json;print(json.load(open("demo/orcish.answers.json"))["culture"])')"
$E init orcish --from-answers demo/orcish.answers.json
echo
echo "### 2. translations (player1), zero LLM involvement"
while IFS= read -r line; do
  [ -z "$line" ] && continue
  $E translate orcish "$line" --speaker player1
done <<'SENTENCES'
Hello friend
The blacksmith forged a sword for the chief.
We attack at dawn!
lol gg
brb
The chief is strong.
I will kill the enemy with my axe.
Where is the gold?
Do you fear the dark?
My brothers did not run from the battle.
Give me meat and water.
The old warriors sang songs of blood and fire.
They burned 3 villages yesterday.
Grommash is our chief.
Are you ready for war?
The warlord's wolves are hungry.
SENTENCES
$E translate orcish "Honored chief, we bring tribute." --register formal --speaker player3
$E translate orcish "lol, I am going to get food. brb" --register slang --speaker player3
echo
echo "### 3. consistency: a later sentence (different speaker) reusing sword + blacksmith"
$E translate orcish "The blacksmith sold his best sword to Thrall." --speaker player2
$E lookup orcish sword
$E lookup orcish blacksmith
echo
echo "### 4. review queue after the demo"
$E queue orcish
echo
echo "### 5. AI-style review pass (all through engine commands)"
$E revise orcish forge --pos V --parts "fire,shape:V" --reason "forging is fire-shaping; matches blacksmith = fire-hit-AGENT"
$E add-idiom orcish "good luck" --parts "strong:ADJ,blood:N" --meaning "orc blessing: may your blood stay strong"
$E approve orcish --all --note "reviewed in demo pass"
$E translate orcish "The blacksmith forged a sword for the chief." --speaker player1
$E reverse orcish "Ganmunom pot mat gizag gezgkabash."
$E translate orcish "good luck, brothers!"
echo
echo "### 6. export + package"
$E export orcish --out demo/orcish-GRAMMAR-and-DICTIONARY.md
$E stats orcish
$E audit orcish
$E package orcish
