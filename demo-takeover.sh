#!/usr/bin/env bash
# End-to-end takeover drill for the A-17 replacement subtitle seat.
#
# Chosen arrangement: side-screen pre-reserved compatibility trial while the
# old seat keeps serving.  The shared trial/preview screen conflict is resolved
# by allocating the second public preview screen.  The positive path proves:
#   1. two font sizes are really sent/displayed/read back with the mandatory tail;
#   2. operations has a valid operator permission and a usable window;
#   3. the trial verdict registers an enable arrangement;
#   4. the original access program still requires suspend/consent/negotiate;
#   5. the new seat is activated only after a real full-sentence proof;
#   6. the accepted course has a queryable arrangement record.
#
# The readback-short and permission-revocation gates are exercised by
# tests/test_takeover.py at the end of this script.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
A="$HERE/bin/simulcast-access"
NV="$HERE/bin/new-viewer"
OV="$HERE/bin/old-viewer"
OD="$HERE/bin/ops-desk"
R="$HERE/runtime/takeover"
LOGS="$R/logs"

CID="CLS-A17-20261203-EVENING"
TRIAL="TRL-A17-001"
ARR="ARR-A17-20261203-EVENING-001"
PERM="PERM-CHEN-OLD3"
OP="OP-CHEN"
PREVIEW="PREVIEW-A17-1900"
RESERVATION="RSV-TRIAL-A17-001"
TAIL='【句尾提醒】请把本句完整显示到结尾；下课后归还字幕机并交还备用席。'

section() {
  printf '\n\n================ %s ================\n' "$1"
}

assert_contains() {
  local file="$1" needle="$2"
  grep -Fq "$needle" "$file" || {
    echo "断言失败：$file 缺少 $needle" >&2
    exit 1
  }
}

iso_at() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }

rm -rf "$R"
mkdir -p "$LOGS"

NOW_EPOCH="$(date -u +%s)"
NOW="$(iso_at "$NOW_EPOCH")"
TRIAL_END="$(iso_at "$((NOW_EPOCH + 900))")"
PREVIEW_START="$(iso_at "$((NOW_EPOCH + 300))")"
PREVIEW_END="$(iso_at "$((NOW_EPOCH + 900))")"
COURSE_START="$(iso_at "$((NOW_EPOCH + 1200))")"
COURSE_END="$(iso_at "$((NOW_EPOCH + 5400))")"

section "1. 初始化原联播接入根；替机 old-3 的设备证可亮屏，但登录不等于接管"
"$A" init --root "$R" --force
"$A" login --root "$R" --seat new-1 >/dev/null
"$A" login --root "$R" --seat old-1 >/dev/null
"$A" login --root "$R" --seat old-3
"$A" show-capability --root "$R" --seat old-3 | tail -n 2
"$A" negotiate --root "$R" \
  --consent "$R/trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json" \
  | tail -n 6

section "2. 运营接管席登记已售课程、备用席交还承诺、屏位和经办人许可"
"$OD" --root "$R" register-course \
  --course-id "$CID" --scene A-17 \
  --title "同一堂已售课堂（观众已领字幕服务）" \
  --slot-start "$COURSE_START" --slot-end "$COURSE_END" \
  --audience-count 36 --required-tail "$TAIL" \
  --backup-seat old-1 --backup-deadline "$TRIAL_END"

"$OD" --root "$R" register-screen \
  --screen-id SCREEN-AUX-01 --label "控制区观众不可见试播屏（兼场前预览候选屏）" \
  --eligible-for-preview
"$OD" --root "$R" register-screen \
  --screen-id SCREEN-PUB-02 --label "场前公开预览二号屏" \
  --audience-visible --eligible-for-preview

"$OD" --root "$R" grant-tuning \
  --permission-id "$PERM" --operator "$OP" --operator-name "调机员-陈" \
  --seat old-3 --valid-from "$NOW" --valid-until "$COURSE_END" \
  --scopes "device-tuning,trial-screen-control,takeover-handover" \
  --course-id "$CID"

section "3. 方案一：旧席继续服务时预占旁屏；同时段场前预览改走二号屏"
"$OD" --root "$R" reserve-screen \
  --reservation-id "$RESERVATION" --screen SCREEN-AUX-01 \
  --start "$NOW" --end "$TRIAL_END" --trial-id "$TRIAL"

"$OD" --root "$R" schedule-preview \
  --preview-id "$PREVIEW" --course-id "$CID" \
  --start "$PREVIEW_START" --end "$PREVIEW_END" \
  --requested-screen SCREEN-AUX-01 \
  --eligible-screens "SCREEN-AUX-01,SCREEN-PUB-02" \
  2>&1 | tee "$LOGS/preview-allocation.out"
"$OD" --root "$R" check-preview --preview-id "$PREVIEW"

section "4. 建立兼容试播档；用同一类课堂的合成公开正文做两种字号真实送稿"
"$OD" --root "$R" start-trial \
  --trial-id "$TRIAL" --course-id "$CID" \
  --arrangement side-screen-pre-reserved \
  --screen SCREEN-AUX-01 --reservation-id "$RESERVATION" --preview-id "$PREVIEW" \
  --replacement-seat old-3 --baseline-seat old-1 \
  --window-start "$NOW" --window-end "$TRIAL_END"

BODY="兼容试播合成公开正文：A-17 同一堂已售课程；两种字号与窄屏折行均须完整保留合约句尾。${TAIL}"

"$A" send --root "$R" --sequence TRIAL-FONT-S --version 1 \
  --text "$BODY" --kind ordinary-subtitle --trial-seat old-3 | tee "$LOGS/send-font-s.out"
"$A" send --root "$R" --sequence TRIAL-FONT-L --version 1 \
  --text "$BODY" --kind ordinary-subtitle --trial-seat old-3 | tee "$LOGS/send-font-l.out"

section "5. 两席真实显示：同场 old-1 出回单/证明；old-3 分别用 18px/32px 窄宽读回"
"$NV" view MSG-TRIAL-FONT-S-v1 --root "$R" >"$LOGS/new-s.out"
"$OV" --seat old-1 view MSG-TRIAL-FONT-S-v1 --root "$R" >"$LOGS/old1-s.out"
"$OV" --seat old-3 view MSG-TRIAL-FONT-S-v1 --root "$R" \
  --font-size 18 --width 48 --screen-id SCREEN-AUX-01 >"$LOGS/old3-font-s.out"

"$NV" view MSG-TRIAL-FONT-L-v1 --root "$R" >"$LOGS/new-l.out"
"$OV" --seat old-1 view MSG-TRIAL-FONT-L-v1 --root "$R" >"$LOGS/old1-l.out"
"$OV" --seat old-3 view MSG-TRIAL-FONT-L-v1 --root "$R" \
  --font-size 32 --width 20 --screen-id SCREEN-AUX-01 >"$LOGS/old3-font-l.out"

"$A" confirm-same-text --root "$R" --sequence TRIAL-FONT-S --version 1 | tail -n 3
"$A" verify-proof --root "$R" "$R/access/proofs/MSG-TRIAL-FONT-S-v1.same-text.proof.json" | tail -n 2
"$A" confirm-same-text --root "$R" --sequence TRIAL-FONT-L --version 1 | tail -n 3
"$A" verify-proof --root "$R" "$R/access/proofs/MSG-TRIAL-FONT-L-v1.same-text.proof.json" | tail -n 2

assert_contains "$R/seats/old-3/screens/MSG-TRIAL-FONT-S-v1.screen.txt" "$TAIL"
assert_contains "$R/seats/old-3/screens/MSG-TRIAL-FONT-L-v1.screen.txt" "$TAIL"
assert_contains "$R/seats/old-1/screens/MSG-TRIAL-FONT-L-v1.screen.txt" "$TAIL"

TAIL="$TAIL" R="$R" python3 - <<'PY'
import json
import os
from pathlib import Path

root = Path(os.environ["R"])
tail = os.environ["TAIL"]
expected = {
    "MSG-TRIAL-FONT-S-v1": 18,
    "MSG-TRIAL-FONT-L-v1": 32,
}
for message_id, font_size in expected.items():
    readback = json.loads(
        (root / "seats/old-3/readbacks" / f"{message_id}.readback.json").read_text(encoding="utf-8")
    )
    assert readback["font_size_px"] == font_size
    assert tail in readback["readback_text"], message_id
    receipt = json.loads(
        (root / "seats/old-3/receipts" / f"{message_id}.receipt.json").read_text(encoding="utf-8")
    )
    assert receipt["display_screen_id"] == "SCREEN-AUX-01"
    print(f"READBACK_OK {message_id} font={font_size}px tail=present sha={readback['readback_sha256'][:16]}")
PY

section "6. 兼容试播岗归档取证并签发结论；运营台凭许可/窗口登记启用"
"$OD" --root "$R" add-trial-case \
  --trial-id "$TRIAL" --case-id FONT-S-18 \
  --message MSG-TRIAL-FONT-S-v1 --font-size 18 --width 48
"$OD" --root "$R" add-trial-case \
  --trial-id "$TRIAL" --case-id FONT-L-32 \
  --message MSG-TRIAL-FONT-L-v1 --font-size 32 --width 20
"$OD" --root "$R" evaluate-trial --trial-id "$TRIAL" | tee "$LOGS/verdict.out"

"$OD" --root "$R" decide \
  --trial-id "$TRIAL" --decision enable \
  --operator "$OP" --arrangement-id "$ARR" --preview-id "$PREVIEW" \
  --reason "两种字号真实送稿/显示/读回均保住句尾；许可与窗口有效" \
  | tee "$LOGS/decision-enable.out"

section "7. 按原程序规则停用旧会话、重新同意/协商 old-3，首场全句证明后激活安排"
"$A" suspend-session --root "$R" \
  --reason "试播结论通过；按既有旧席换机规程将 old-1 换为可读新字号的 old-3" \
  --replacement-seat old-3 | tee "$LOGS/suspend.out"
"$A" issue-consent --root "$R" --profile direct-common-text/v1 \
  --seats new-1,old-3 --consent-id CONS-A17-DIRECT-OLD3 | tee "$LOGS/consent-old3.out"
"$A" negotiate --root "$R" \
  --consent "$R/trusted/consents/CONS-A17-DIRECT-OLD3.consent.json" | tee "$LOGS/negotiate-old3.out"

HANDOFF_BODY="课堂字幕接管首句：已验替机 old-3 进入 A-17 课程窗口。${TAIL}"
"$A" send --root "$R" --sequence CLASS-HANDOVER --version 1 \
  --text "$HANDOFF_BODY" --kind ordinary-subtitle | tee "$LOGS/send-handoff.out"
"$NV" view MSG-CLASS-HANDOVER-v1 --root "$R" >"$LOGS/new-handoff.out"
"$OV" --seat old-3 view MSG-CLASS-HANDOVER-v1 --root "$R" \
  --font-size 32 --width 24 --screen-id MAIN-A-17-OLD-POSITION >"$LOGS/old3-handoff.out"
"$A" confirm-same-text --root "$R" --sequence CLASS-HANDOVER --version 1 | tail -n 3
"$A" verify-proof --root "$R" "$R/access/proofs/MSG-CLASS-HANDOVER-v1.same-text.proof.json" | tail -n 2

SESSION_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["active_session_id"])' "$R/access/active-session.json")"
echo "新生产会话: $SESSION_ID"
"$OD" --root "$R" activate-arrangement \
  --arrangement-id "$ARR" --session-id "$SESSION_ID" --message MSG-CLASS-HANDOVER-v1 \
  | tee "$LOGS/activate.out"

"$OD" --root "$R" arrangement-report --arrangement-id "$ARR" >"$R/接管安排-${CID}.md"
"$OD" --root "$R" arrangement-show --course-id "$CID" | tee "$R/arrangement-latest.json" >/dev/null
echo "可读安排记录: $R/接管安排-${CID}.md"

section "8. 原程序历史回单/证明按原方式复核"
"$A" verify-proof --root "$R" "$R/access/proofs/MSG-TRIAL-FONT-S-v1.same-text.proof.json" | tail -n 2
"$A" verify-proof --root "$R" "$R/access/proofs/MSG-TRIAL-FONT-L-v1.same-text.proof.json" | tail -n 2
"$A" show-session --root "$R" --session-id SES-A-17-001 | tail -n 2

section "9. 策略变异与既有换机回归测试（短读回拒绝切换、撤权不开放、旧席重协商）"
if [[ "${SKIP_TAKEOVER_TESTS:-0}" == "1" ]]; then
  echo "SKIP_TAKEOVER_TESTS=1，已跳过 unittest；可手动运行 python3 -m unittest tests.test_takeover tests.test_e2e"
else
  python3 -m unittest tests.test_takeover tests.test_e2e >"$LOGS/test-results.log" 2>&1
  tail -n 12 "$LOGS/test-results.log"
fi

section "演练完成"
cat <<EOF
运行根: $R
安排记录: $R/接管安排-${CID}.md
安排 JSON: $R/takeover/arrangements/$ARR.arrangement.json
试播结论: $R/takeover/verdicts/VERDICT-$TRIAL.verdict.json
预览分配: $R/takeover/previews/$PREVIEW.json
激活证明: $R/access/proofs/MSG-CLASS-HANDOVER-v1.same-text.proof.json
测试日志: $LOGS/test-results.log

结论摘要:
- 观众在课程窗口 $COURSE_START 起看到已验 old-3；演练中的实际激活回单见安排 JSON。
- SCREEN-AUX-01 被试播预占时，$PREVIEW 改在 SCREEN-PUB-02 正常开。
- 短读回或撤权会被 tests.test_takeover 阻断；失败分支登记 retain-old/postpone 安排并可按 course-id 查询。
EOF
