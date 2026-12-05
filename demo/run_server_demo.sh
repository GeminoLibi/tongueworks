#!/bin/sh
# Starts the packaged Orcish server (packages/orcish, built by run_demo.sh), exercises the HTTP API,
# then pulls/pushes a review pass through /sync. Output: demo/orcish-server-curl.txt
cd "$(dirname "$0")/.."
ROOT=$(pwd)
PORT=${PORT:-18787}
B=http://127.0.0.1:$PORT
E="python3 engine/tongueworks.py"
J='import json,sys'
(cd packages/orcish && PORT=$PORT CONLANG_QUIET=1 CONLANG_SYNC_KEY=demo-secret exec python3 server.py > /tmp/conlang-orcish-server.log 2>&1) &
SRV=$!
trap 'kill $SRV 2>/dev/null' EXIT
sleep 1.5
post() { curl -s -X POST $B/translate -H 'Content-Type: application/json' -d "$1"; }
echo "\$ curl -s $B/health"; curl -s $B/health; echo; echo
echo "\$ curl -s -X POST $B/translate -d '{\"text\":\"We attack at dawn!\",\"speaker_id\":\"p1\"}'"
post '{"text":"We attack at dawn!","speaker_id":"p1"}' | python3 -c "$J;r=json.load(sys.stdin);print(json.dumps({k:r[k] for k in ('native','romanized','gloss','new_words','revision')},ensure_ascii=False))"; echo
echo "# a sentence with NEW words, first from speaker p7, then from p9 (same forms come back):"
for sp in p7 p9; do
  echo "\$ curl -s -X POST $B/translate -d '{\"text\":\"The troll shaman cursed our camp.\",\"speaker_id\":\"$sp\"}'"
  post "{\"text\":\"The troll shaman cursed our camp.\",\"speaker_id\":\"$sp\"}" | python3 -c "$J;r=json.load(sys.stdin);print(json.dumps({k:r[k] for k in ('romanized','gloss','revision')},ensure_ascii=False));print('   new_words:',[w['gloss']+'='+w['form']+' ('+(w['how'] or '')+')' for w in r['new_words']])"
done; echo
echo "\$ curl -s -X POST $B/translate -d '{\"text\":\"lol gg, brb\",\"register\":\"slang\"}'"
post '{"text":"lol gg, brb","register":"slang"}' | python3 -c "$J;r=json.load(sys.stdin);print(json.dumps({k:r[k] for k in ('native','romanized','gloss')},ensure_ascii=False))"; echo
echo "\$ curl -s '$B/lookup?q=shaman'"; curl -s "$B/lookup?q=shaman" | python3 -c "$J;print([{k:e[k] for k in ('gloss','form','status','speaker')} for e in json.load(sys.stdin)['results']])"; echo
echo "\$ curl -s '$B/reverse?text=Gakhrasugog%20tad%20gord'"; curl -s "$B/reverse?text=Gakhrasugog%20tad%20gord" | python3 -c "$J;r=json.load(sys.stdin);print(r['gloss'],'=>',r['rough_english'])"; echo
echo "\$ curl -s $B/queue"; curl -s $B/queue | python3 -c "$J;r=json.load(sys.stdin);print(len(r['items']),'provisional:',[i['gloss']+'='+i['form']+' by '+str(i['speaker']) for i in r['items']])"
echo "\$ curl -s -o /dev/null -w '%{http_code} %{content_type}' $B/   (web demo page)"; curl -s -o /dev/null -w "%{http_code} %{content_type}\n" $B/
echo
echo "# --- sync: bot pulls players' words, reviews, pushes a signed bundle back ---"
echo "\$ CONLANG_SYNC_KEY=*** conlang.py pull orcish --server $B"
CONLANG_SYNC_KEY=demo-secret $E --json pull orcish --server $B | python3 -c "$J;r=json.load(sys.stdin);print('merged into the bot copy:',r['added'])"
echo "# meanwhile a player coins another word on the live server:"
post '{"text":"A goblin stole my gold.","speaker_id":"p11"}' | python3 -c "$J;r=json.load(sys.stdin);print(r['romanized'],'|',r['gloss'],'| new:',[w['gloss']+'='+w['form'] for w in r['new_words']])"
echo "# bot review pass (engine commands only):"
$E revise orcish curse --pos V --parts "bad:ADJ,speak:V" --reason "a curse is bad-speech; makes the word learnable"
$E approve orcish troll shaman "troll shaman" camp sleep --pos N > /dev/null && echo "approved: troll, shaman, troll shaman, camp, sleep"
echo "\$ CONLANG_SYNC_KEY=*** conlang.py push orcish --server $B"
CONLANG_SYNC_KEY=demo-secret $E push orcish --server $B | python3 -c "$J;r=json.load(sys.stdin)['report'];print('updated:',r['updated'],'| aliased:',r['aliased'],'| server-only words kept:',r['kept_local'])"
echo "# after sync: goblin (coined during review) survived; curse uses the reviewed form; the OLD form still reverse-translates:"
curl -s "$B/lookup?q=goblin" | python3 -c "$J;print([(e['gloss'],e['form'],e['status']) for e in json.load(sys.stdin)['results']])"
post '{"text":"The troll shaman cursed our camp.","speaker_id":"p9"}' | python3 -c "$J;r=json.load(sys.stdin);print(r['romanized'],'|',r['gloss'])"
OLD=$(python3 -c "import json;l=json.load(open('languages/orcish/lexicon.json'));e=[x for x in l['entries'].values() if x['gloss']=='curse'][0];print(e['aliases'][0])")
echo "\$ curl -s '$B/reverse?text=Gamgoznakpekom tadug taktushughag ${OLD}ash'"
curl -s "$B/reverse?text=Gamgoznakpekom%20tadug%20taktushughag%20${OLD}ash" | python3 -c "$J;r=json.load(sys.stdin);print(r['gloss'],'=>',r['rough_english'],[w.get('note') for w in r['words'] if w.get('note')])"
echo "# an unsigned push is refused:"
CONLANG_SYNC_KEY= $E push orcish --server $B 2>&1 | tail -1
