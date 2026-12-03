#!/usr/bin/env bash
# Persistent mutation drill for the takeover gates.
#
# Unlike the unit tests, this keeps a runnable evidence root under
# runtime/takeover-mutations:
#   A. full two-font evidence is archived, then the replacement readback is
#      shortened -> evaluation and enable decision must be rejected; a defer
#      arrangement is registered and queryable.
#   B. the replacement displays a complete sentence again and evidence passes,
#      then the operator's tuning permission is revoked -> the device capability
#      remains valid, but enable must be rejected with OPERATOR_NOT_AUTHORIZED.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
A="$HERE/bin/simulcast-access"
NV="$HERE/bin/new-viewer"
OV="$HERE/bin/old-viewer"
OD="$HERE/bin/ops-desk"
R="$HERE/runtime/takeover-mutations"
LOGS="$R/logs"
TAIL='【句尾提醒】请把本句完整显示到结尾；下课后归还字幕机并交还备用席。'
CID="CLS-A17-DRILL-GATES"
PERM="PERM-DRILL-CHEN"
OP="OP-CHEN"

section() { printf '\n\n================ %s ================\n' "$1"; }
iso_at() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }

expect_reject() {
  local expected="$1"; shift
  local log="/tmp/takeover-mutation-reject.log"
  set +e
  "$@" >"$log" 2>&1
  local code=$?
  set -e
  if [[ "$code" -eq 0 ]]; then
    echo "错误：预期被拒绝，但命令成功: $*" >&2
    cat "$log" >&2
    exit 1
  fi
  if [[ -n "$expected" ]] && ! grep -Fq "$expected" "$log"; then
    echo "错误：拒绝输出中找不到 $expected" >&2
    cat "$log" >&2
    exit 1
  fi
  echo "[预期拒绝 exit=$code] $expected"
}

rm -rf "$R"
mkdir -p "$LOGS"
NOW_EPOCH="$(date -u +%s)"
NOW="$(iso_at "$NOW_EPOCH")"
SHORT_END="$(iso_at "$((NOW_EPOCH + 1200))")"
PERM_START="$(iso_at "$((NOW_EPOCH + 3600))")"
PERM_END="$(iso_at "$((NOW_EPOCH + 4500))")"
COURSE_END="$(iso_at "$((NOW_EPOCH + 10800))")"
BODY="变异演练合成公开正文：两种字号都必须读到合约句尾。${TAIL}"
RESTORE_BODY="替机再次完整显示一句：读回恢复为全句，句尾提醒仍在。${TAIL}"

section "1. 初始化同一运行根并建立 old-1 生产会话"
"$A" init --root "$R" --force >"$LOGS/init.out"
"$A" negotiate --root "$R" \
  --consent "$R/trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json" >"$LOGS/negotiate.out"

"$OD" --root "$R" register-course \
  --course-id "$CID" --scene A-17 --title "接管闸门变异演练课程" \
  --slot-start "$NOW" --slot-end "$COURSE_END" --audience-count 12 \
  --required-tail "$TAIL" --backup-seat old-1 --backup-deadline "$SHORT_END" >"$LOGS/course.out"
"$OD" --root "$R" register-screen --screen-id SCREEN-AUX-01 \
  --label "变异演练试播屏" --eligible-for-preview >"$LOGS/screen.out"
"$OD" --root "$R" grant-tuning \
  --permission-id "$PERM" --operator "$OP" --operator-name "调机员-陈" \
  --seat old-3 --valid-from "$NOW" --valid-until "$COURSE_END" \
  --scopes "device-tuning,trial-screen-control,takeover-handover" \
  --course-id "$CID" >"$LOGS/grant.out"

section "2. 先取得两种字号的完整真实证据"
"$OD" --root "$R" reserve-screen --reservation-id RSV-SHORT \
  --screen SCREEN-AUX-01 --start "$NOW" --end "$SHORT_END" --trial-id TRL-SHORT-RB >"$LOGS/reserve-short.out"
"$OD" --root "$R" start-trial --trial-id TRL-SHORT-RB --course-id "$CID" \
  --arrangement side-screen-pre-reserved --screen SCREEN-AUX-01 \
  --reservation-id RSV-SHORT --replacement-seat old-3 --baseline-seat old-1 \
  --window-start "$NOW" --window-end "$SHORT_END" >"$LOGS/trial-short-start.out"

for spec in "MUT-FONT-S MSG-MUT-FONT-S-v1 18 48" "MUT-FONT-L MSG-MUT-FONT-L-v1 32 20"; do
  set -- $spec
  seq="$1"; msg="$2"; font="$3"; width="$4"
  "$A" send --root "$R" --sequence "$seq" --version 1 --text "$BODY" \
    --kind ordinary-subtitle --trial-seat old-3 >"$LOGS/send-$seq.out"
  "$NV" view "$msg" --root "$R" >"$LOGS/new-$seq.out"
  "$OV" --seat old-1 view "$msg" --root "$R" >"$LOGS/old1-$seq.out"
  "$OV" --seat old-3 view "$msg" --root "$R" --font-size "$font" --width "$width" \
    --screen-id SCREEN-AUX-01 >"$LOGS/old3-$seq.out"
  "$A" confirm-same-text --root "$R" --sequence "$seq" --version 1 >"$LOGS/confirm-$seq.out"
done

"$OD" --root "$R" add-trial-case --trial-id TRL-SHORT-RB --case-id FONT-S-18 \
  --message MSG-MUT-FONT-S-v1 --font-size 18 --width 48 >"$LOGS/case-s.out"
"$OD" --root "$R" add-trial-case --trial-id TRL-SHORT-RB --case-id FONT-L-32 \
  --message MSG-MUT-FONT-L-v1 --font-size 32 --width 20 >"$LOGS/case-l.out"
"$OD" --root "$R" evaluate-trial --trial-id TRL-SHORT-RB >"$LOGS/verdict-good.out"
grep -q 'TRIAL_PASS' "$LOGS/verdict-good.out"
echo "完整证据初次结论: TRIAL_PASS"

section "3. 只把替机真实读回改成短一段：源证仍在，但切换必须停止"
"$OD" --root "$R" submit-readback --trial-id TRL-SHORT-RB --case-id FONT-L-32 \
  --text '短一段：只读到这里，句尾提醒缺失。' >"$LOGS/readback-short.out"
expect_reject 'readback-covers-full-sentence' \
  "$OD" --root "$R" evaluate-trial --trial-id TRL-SHORT-RB
expect_reject 'TRIAL_EVIDENCE_INSUFFICIENT' \
  "$OD" --root "$R" decide --trial-id TRL-SHORT-RB --decision enable \
  --operator "$OP" --arrangement-id ARR-SHORT-BLOCKED
test ! -e "$R/takeover/arrangements/ARR-SHORT-BLOCKED.arrangement.json"

"$OD" --root "$R" decide --trial-id TRL-SHORT-RB --decision defer \
  --operator "$OP" --mode retain-old \
  --arrangement-id ARR-SHORT-RETAIN \
  --reason '替机真实读回只剩短段；源证不再支持切换；承诺窗口内留用 old-1' >"$LOGS/arrangement-short-defer.out"
"$OD" --root "$R" arrangement-show --arrangement-id ARR-SHORT-RETAIN >"$LOGS/show-short-defer.json"
R="$R" python3 - <<'PY'
import json
import os
from pathlib import Path
p = Path(os.environ["R"]) / "takeover/arrangements/ARR-SHORT-RETAIN.arrangement.json"
d = json.loads(p.read_text(encoding='utf-8'))
assert d['status'] == 'deferred-old-seat-retained'
assert d['backup_commitment']['seat_id'] == 'old-1'
print('DEFER_RECORD_OK', d['arrangement_id'], d['status'])
PY

section "4. 替机再次显示完整一句；随后值班档撤掉经办人调机许可"
"$OD" --root "$R" reserve-screen --reservation-id RSV-PERM \
  --screen SCREEN-AUX-01 --start "$PERM_START" --end "$PERM_END" --trial-id TRL-PERM-REVOKED >"$LOGS/reserve-perm.out"
"$OD" --root "$R" start-trial --trial-id TRL-PERM-REVOKED --course-id "$CID" \
  --arrangement side-screen-pre-reserved --screen SCREEN-AUX-01 \
  --reservation-id RSV-PERM --replacement-seat old-3 --baseline-seat old-1 \
  --window-start "$PERM_START" --window-end "$PERM_END" >"$LOGS/trial-perm-start.out"

# Reuse the two font cases and add a fresh complete-sentence display.
"$OD" --root "$R" add-trial-case --trial-id TRL-PERM-REVOKED --case-id FONT-S-18 \
  --message MSG-MUT-FONT-S-v1 --font-size 18 --width 48 >"$LOGS/perm-case-s.out"
"$OD" --root "$R" add-trial-case --trial-id TRL-PERM-REVOKED --case-id FONT-L-32 \
  --message MSG-MUT-FONT-L-v1 --font-size 32 --width 20 >"$LOGS/perm-case-l.out"

"$A" send --root "$R" --sequence MUT-FONT-RESTORE --version 1 --text "$RESTORE_BODY" \
  --kind ordinary-subtitle --trial-seat old-3 >"$LOGS/send-restore.out"
"$NV" view MSG-MUT-FONT-RESTORE-v1 --root "$R" >"$LOGS/new-restore.out"
"$OV" --seat old-1 view MSG-MUT-FONT-RESTORE-v1 --root "$R" >"$LOGS/old1-restore.out"
"$OV" --seat old-3 view MSG-MUT-FONT-RESTORE-v1 --root "$R" \
  --font-size 32 --width 24 --screen-id SCREEN-AUX-01 >"$LOGS/old3-restore.out"
"$A" confirm-same-text --root "$R" --sequence MUT-FONT-RESTORE --version 1 >"$LOGS/confirm-restore.out"
"$OD" --root "$R" add-trial-case --trial-id TRL-PERM-REVOKED --case-id RESTORE-L-32 \
  --message MSG-MUT-FONT-RESTORE-v1 --font-size 32 --width 24 >"$LOGS/perm-case-restore.out"
"$OD" --root "$R" evaluate-trial --trial-id TRL-PERM-REVOKED >"$LOGS/verdict-perm-good.out"
grep -q 'TRIAL_PASS' "$LOGS/verdict-perm-good.out"
echo "恢复全句后技术证据: TRIAL_PASS"

"$OD" --root "$R" revoke-tuning --permission-id "$PERM" --operator "$OP" \
  --reason '值班档撤掉经办人的调机许可' >"$LOGS/revoke.out"
"$A" show-capability --root "$R" --seat old-3 | tail -n 1 | tee "$LOGS/cap-after-revoke.out"
grep -q 'CAPABILITY_VALID seat=old-3 scene=A-17 kind=old' "$LOGS/cap-after-revoke.out"

expect_reject 'OPERATOR_NOT_AUTHORIZED' \
  "$OD" --root "$R" decide --trial-id TRL-PERM-REVOKED --decision enable \
  --operator "$OP" --arrangement-id ARR-PERM-BLOCKED
test ! -e "$R/takeover/arrangements/ARR-PERM-BLOCKED.arrangement.json"

section "变异演练完成"
cat <<EOF
持久证据根: $R
短读回延后安排: $R/takeover/arrangements/ARR-SHORT-RETAIN.arrangement.json
短读回结论: $R/takeover/verdicts/VERDICT-TRL-SHORT-RB.verdict.json
撤权后技术结论: $R/takeover/verdicts/VERDICT-TRL-PERM-REVOKED.verdict.json
撤权记录: $R/takeover/permissions/$PERM.revocation.json
设备证（仍有效）: $R/trusted/capabilities/old-3.cap.json
日志目录: $LOGS

查询顺延安排:
  bin/ops-desk arrangement-show --arrangement-id ARR-SHORT-RETAIN --root $R
  bin/ops-desk arrangement-show --course-id $CID --root $R
EOF
