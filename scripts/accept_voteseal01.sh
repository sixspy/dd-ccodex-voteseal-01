#!/usr/bin/env bash
# voteseal-01 收工验收：五页接口 + 主链路 + 并发 race_snap_publish
set -u
BASE=http://127.0.0.1:8140
PY=/workspace/.venv/bin/python
TOKEN=$(curl -s -X POST $BASE/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin123"}' | $PY -c "import sys,json;print(json.load(sys.stdin)['token'])")
H="Authorization: Bearer $TOKEN"
pass=0; fail=0
chk(){ if [ "$1" = "$2" ]; then echo "  ✓ $3"; pass=$((pass+1)); else echo "  ✗ $3 (got=$1 want=$2)"; fail=$((fail+1)); fi; }

echo "== 收工五页（逐页接口点开）=="
echo "[页1 投票快照页] /api/snapshots"
curl -s $BASE/api/snapshots -H "$H" | $PY -c "import sys,json;[print('   ',r['code'],r['status'],'frozen_at=',r['frozen_at']) for r in json.load(sys.stdin)]"
chk "$(curl -s $BASE/api/snapshots -H "$H" | $PY -c "import sys,json;print(len(json.load(sys.stdin)))")" "2" "快照页返回2条且含冻结时刻"

echo "[页2 提案页] /api/proposals"
curl -s $BASE/api/proposals -H "$H" | $PY -c "import sys,json;[print('   ',r['code'],r['status']) for r in json.load(sys.stdin)[:5]]"
chk "$(curl -s -o /dev/null -w '%{http_code}' $BASE/api/proposals -H "$H")" "200" "提案页200"

echo "[页3 总览页] /api/dashboard（不打齐套补丁）"
DASH=$(curl -s $BASE/api/dashboard -H "$H")
echo "$DASH" | $PY -c "import sys,json;d=json.load(sys.stdin);print('    frozen_snapshots=',d['frozen_snapshots'],'has_readiness_key=',('all_ready' in d or 'snapshot_ready' in d))"
chk "$(echo "$DASH" | $PY -c "import sys,json;d=json.load(sys.stdin);print('all_ready' not in d and 'snapshot_ready' not in d)")" "True" "总览未塞齐套判定"

echo "[页4 时间线页] /api/history/timeline"
chk "$(curl -s -o /dev/null -w '%{http_code}' $BASE/api/history/timeline -H "$H")" "200" "时间线页200"

echo "[页5 议事会页] /api/councils"
chk "$(curl -s -o /dev/null -w '%{http_code}' $BASE/api/councils -H "$H")" "200" "议事会页200"

echo; echo "== 主链路：草稿挂票拒写 → 冻结 → 原子升正 =="
ST=$(date +%s%N)
SNAP=$(curl -s -X POST $BASE/api/snapshots -H "$H" -H 'Content-Type: application/json' \
  -d "{\"code\":\"SNAP-LIVE-$ST\",\"council_id\":1,\"block_label\":\"blk-$ST\"}")
SID=$(echo "$SNAP" | $PY -c "import sys,json;print(json.load(sys.stdin)['id'])")
PROP=$(curl -s -X POST $BASE/api/proposals -H "$H" -H 'Content-Type: application/json' \
  -d "{\"code\":\"PROP-LIVE-$ST\",\"council_id\":1,\"title\":\"验收\",\"body\":\"b\",\"calldata_digest\":\"cd-$ST\"}")
PID=$(echo "$SNAP" >/dev/null; echo "$PROP" | $PY -c "import sys,json;print(json.load(sys.stdin)['id'])")
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST $BASE/api/proposals/$PID/publish -H "$H" -H 'Content-Type: application/json' -d "{\"snapshot_id\":$SID,\"voting_secs\":3600}")
chk "$CODE" "409" "草稿快照挂票整笔拒写409"
AFTER=$(curl -s $BASE/api/proposals/$PID -H "$H" | $PY -c "import sys,json;d=json.load(sys.stdin);print(d['status'],d['snapshot_id'],d['published_at'])")
chk "$AFTER" "draft None None" "拒写后正式提案零改(draft/未绑/无公示时刻)"
curl -s -X POST $BASE/api/snapshots/$SID/freeze -H "$H" -o /dev/null
CODE2=$(curl -s -o /dev/null -w '%{http_code}' -X POST $BASE/api/proposals/$PID/publish -H "$H" -H 'Content-Type: application/json' -d "{\"snapshot_id\":$SID,\"voting_secs\":3600}")
chk "$CODE2" "200" "冻结后同写口原子升正200"
chk "$(curl -s $BASE/api/proposals/$PID -H "$H" | $PY -c "import sys,json;print(json.load(sys.stdin)['status'])")" "voting" "升正后状态voting"

echo; echo "== 独立核验台（旁路假绿另挂服务）=="
curl -s $BASE/api/governance-readiness/proposals -H "$H" | $PY -c "
import sys,json
d=json.load(sys.stdin)
print('    all_ready=',d['all_ready'],' open_voting=',d['open_voting_count'])
for x in d['items']:
    if x['open_voting']: print('    ',x['proposal_code'],x['snapshot_status'],'ready=',x['ready'])
"
chk "$(curl -s -o /dev/null -w '%{http_code}' $BASE/api/governance-readiness/freeze-publish-table -H "$H")" "200" "冻结时刻×公示提案号对照表200"

echo; echo "== 并发 race_snap_publish：双请求抢同一挂票写口 =="
ST2=$(date +%s%N)
SID2=$(curl -s -X POST $BASE/api/snapshots -H "$H" -H 'Content-Type: application/json' -d "{\"code\":\"SNAP-RC-$ST2\",\"council_id\":1,\"block_label\":\"r-$ST2\"}" | $PY -c "import sys,json;print(json.load(sys.stdin)['id'])")
curl -s -X POST $BASE/api/snapshots/$SID2/freeze -H "$H" -o /dev/null
PID2=$(curl -s -X POST $BASE/api/proposals -H "$H" -H 'Content-Type: application/json' -d "{\"code\":\"PROP-RC-$ST2\",\"council_id\":1,\"title\":\"rc\",\"body\":\"b\",\"calldata_digest\":\"c-$ST2\"}" | $PY -c "import sys,json;print(json.load(sys.stdin)['id'])")
curl -s -X POST $BASE/api/proposals/$PID2/publish -H "$H" -H 'Content-Type: application/json' -d "{\"snapshot_id\":$SID2,\"voting_secs\":3600}" -o /tmp/rc1.json -w '%{http_code}\n' > /tmp/rc_code1 &
curl -s -X POST $BASE/api/proposals/$PID2/publish -H "$H" -H 'Content-Type: application/json' -d "{\"snapshot_id\":$SID2,\"voting_secs\":3600}" -o /tmp/rc2.json -w '%{http_code}\n' > /tmp/rc_code2 &
wait
C1=$(cat /tmp/rc_code1); C2=$(cat /tmp/rc_code2)
SORTED=$(printf '%s\n%s\n' "$C1" "$C2" | sort -n | tr '\n' ',' | sed 's/,$//')
chk "$SORTED" "200,409" "并发一成一败(无锁双成已杜绝)"
echo "    败方回执: $(cat /tmp/rc2.json /tmp/rc1.json | grep -o '快照挂票互斥' | head -1)"

echo; echo "== 审计痕：拒写/争用可回看 =="
curl -s "$BASE/api/audit?limit=500" -H "$H" | $PY -c "
import sys,json
acts={}
for r in json.load(sys.stdin):
    if r['action'].startswith('proposal.publish'): acts[r['action']]=acts.get(r['action'],0)+1
print('    审计动作统计:',acts)
"

echo; echo "RESULT pass=$pass fail=$fail"
[ "$fail" -eq 0 ]
