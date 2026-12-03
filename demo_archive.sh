#!/usr/bin/env bash
# 档案馆外借席演示：审核席损坏后重建会话，两份同内容封段先后换场次。
# 一份已在租期（旧场同意，保留），一份是新学员加借（须当前重建会话同意）。
# 课上有一拍断开馆端；按封存件服务离线照看。全部使用合成文字、日期和订户。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
A="$HERE/bin/simulcast-access"
NV="$HERE/bin/new-viewer"
OV="$HERE/bin/old-viewer"
ROOT="$HERE/runtime/lending"
C1="$ROOT/trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json"
C2="$ROOT/trusted/consents/CONS-REBUILT-A17.consent.json"

section() { printf '\n\n================ %s ================\n' "$1"; }

must_fail() {
  set +e
  "$@" >/tmp/archive-demo-expected-failure.out 2>&1
  local code=$?
  set -e
  if [[ $code -eq 0 ]]; then
    echo "错误：本应被策略拒绝，却成功执行: $*" >&2
    cat /tmp/archive-demo-expected-failure.out >&2
    exit 1
  fi
  echo "[预期拒绝，exit=$code] $(tail -n 1 /tmp/archive-demo-expected-failure.out)"
}

rm -rf "$ROOT"
"$A" init --root "$ROOT" --force >/dev/null

section "1. 第一代会话：导播送入实际文本，两席确认，来源岗登记清单"
"$A" negotiate --root "$ROOT" --consent "$C1"
"$A" send --root "$ROOT" --sequence SUB-001 --version 1 \
  --text "合成正文：本场回看用句甲。" --note "值班备注：仅供当班新席，永不外借。"
"$NV" view MSG-SUB-001-v1 --root "$ROOT" >/dev/null
"$OV" view MSG-SUB-001-v1 --root "$ROOT" >/dev/null
"$A" confirm-same-text --root "$ROOT" --sequence SUB-001 --version 1 >/dev/null
"$A" archive manifest --root "$ROOT" \
  --proof "$ROOT/access/proofs/MSG-SUB-001-v1.same-text.proof.json" \
  --sequence SUB-001 --version 1 --archive-no ARC-A
# 第一代仍为当前，可当期封存。
"$A" archive seal --root "$ROOT" \
  --proof "$ROOT/access/proofs/MSG-SUB-001-v1.same-text.proof.json" \
  --archive-no ARC-A --sequence SUB-001 --version 1 --kind current >/dev/null

section "2. 订户甲在租期：以第一代同意签章授权并借出 ARC-A，已验封存"
"$A" archive issue-stamp --root "$ROOT" --subscriber 订户-甲 \
  --valid-from 2031-01-01 --valid-until 2031-12-31 --stamp-id STAMP-甲 >/dev/null
GEN1="$(python3 - <<PY
import json
print(json.load(open("$ROOT/access/active-session.json"))["active_session_id"])
PY
)"
"$A" archive authorize --root "$ROOT" --subscriber 订户-甲 --stamp STAMP-甲 \
  --consent "$C1" --session "$GEN1" \
  --segment SUB-001:1 --valid-from 2031-01-01 --valid-until 2031-12-31 \
  --authorization-id AUTH-甲 >/dev/null
"$A" archive request-loan --root "$ROOT" --archive-no ARC-A \
  --authorization AUTH-甲 --subscriber 订户-甲 --at 2031-04-01 --due 2031-08-31

section "3. 审核席损坏：旧会话停用，按原接入程序重建第二代会话与新同意"
"$A" suspend-session --root "$ROOT" \
  --reason "审核席损坏，应按原接入程序重新建立会话" --replacement-seat old-2 >/dev/null
"$A" issue-consent --root "$ROOT" \
  --profile direct-common-text/v1 --seats new-1,old-2 --consent-id CONS-REBUILT-A17 >/dev/null
"$A" negotiate --root "$ROOT" --consent "$C2" >/dev/null
GEN2="$(python3 - <<PY
import json
print(json.load(open("$ROOT/access/active-session.json"))["active_session_id"])
PY
)"
echo "第二代当前会话: $GEN2"

section "4. 旧场同文证明仍可独立历史核验，但不能给新订户借阅"
echo "旧证明独立核验（历史范围）:"
"$A" verify-proof "$ROOT/access/proofs/MSG-SUB-001-v1.same-text.proof.json" --root "$ROOT" | tail -n 1
"$A" archive manifest --root "$ROOT" \
  --proof "$ROOT/access/proofs/MSG-SUB-001-v1.same-text.proof.json" \
  --sequence SUB-001 --version 1 --archive-no ARC-A | tail -n 4

section "5. 新学员加借：给 ARC-A 签新订户章后又用旧同意，应挂起且不签出"
"$A" archive issue-stamp --root "$ROOT" --subscriber 订户-乙 \
  --valid-from 2031-05-01 --valid-until 2031-12-31 --stamp-id STAMP-乙 >/dev/null
"$A" archive authorize --root "$ROOT" --subscriber 订户-乙 --stamp STAMP-乙 \
  --consent "$C1" --session SES-A-17-001 --segment SUB-001:1 \
  --valid-from 2031-05-01 --valid-until 2031-12-31 --authorization-id AUTH-乙-旧同意 >/dev/null
must_fail "$A" archive request-loan --root "$ROOT" --archive-no ARC-A \
  --authorization AUTH-乙-旧同意 --subscriber 订户-乙 --at 2031-06-01
echo "旧场同意不能给新订户借阅；ARC-A 的租期内公开版本仍在新订户改名后保持不变。"

section "6. 第二段同内容封段换到第二代：新学员按当前同意加借并签出"
"$A" send --root "$ROOT" --sequence SUB-002 --version 1 \
  --text "合成正文：本场回看用句甲。" --note "值班备注：仍仅供当班。"
"$NV" view MSG-SUB-002-v1 --root "$ROOT" >/dev/null
"$OV" --seat old-2 view MSG-SUB-002-v1 --root "$ROOT" >/dev/null
"$A" confirm-same-text --root "$ROOT" --sequence SUB-002 --version 1 >/dev/null
"$A" archive seal --root "$ROOT" \
  --proof "$ROOT/access/proofs/MSG-SUB-002-v1.same-text.proof.json" \
  --archive-no ARC-B --sequence SUB-002 --version 1 --kind current >/dev/null
"$A" archive authorize --root "$ROOT" --subscriber 订户-乙 --stamp STAMP-乙 \
  --consent "$C2" --session "$GEN2" --segment SUB-002:1 \
  --valid-from 2031-05-01 --valid-until 2031-12-31 --authorization-id AUTH-乙-当前 >/dev/null
"$A" archive request-loan --root "$ROOT" --archive-no ARC-B \
  --authorization AUTH-乙-当前 --subscriber 订户-乙 --at 2031-06-01 --due 2031-06-30

section "7. 两份同内容封段：证明两单拿的不是同一版授权"
"$A" archive compare --root "$ROOT" --a ARC-A --b ARC-B | python3 -c \
  'import sys,json; d=json.load(sys.stdin); print("same_content:",d["same_content"]); print("different_package:",d["different_package"]); print("different_authorization_version:",d["different_authorization_version"]); print("ARC-A:",d["bindings"]["ARC-A"]); print("ARC-B:",d["bindings"]["ARC-B"]); print(d["credential"])'

section "8. 课上一拍断开馆端：借阅员离线照看已验封存件"
"$A" archive open --root "$ROOT" --archive-no ARC-A --subscriber 订户-甲 \
  --at 2031-06-01 --local-only | head -n 6
"$A" archive open --root "$ROOT" --archive-no ARC-B --subscriber 订户-乙 \
  --at 2031-06-01 --local-only | head -n 6
echo "谁在这拍确实打开了哪份正文（供记录/审计）："
"$A" archive who-opened --root "$ROOT" --at 2031-06-01

section "9. 到期收回：到期后不可再打开，取回表记录已收回"
must_fail "$A" archive open --root "$ROOT" --archive-no ARC-B \
  --subscriber 订户-乙 --at 2031-07-05 --local-only
"$A" archive recall-due --root "$ROOT" --at 2031-07-05
"$A" archive status --root "$ROOT" | python3 -c \
  'import sys,json; d=json.load(sys.stdin); [print(k, v.get("status"), v["public_version"]) for k,v in d["register"]["items"].items()]'

section "演示完成"
cat <<EOF
回放件  : $ROOT/archive/packages/
来源清单: $ROOT/archive/manifests/
借章/授权: $ROOT/archive/stamps/  $ROOT/archive/authorizations/
借件/收回: $ROOT/archive/loans/  $ROOT/archive/suspensions/
取回表  : $ROOT/archive/retrieval-register.json
打开记录: $ROOT/archive/opens.jsonl

结论：旧场同文证明可独立历史核验；但旧场同意不能给新订户借阅。
新订户借件必须绑定当前重建会话的同意，且只限于当前会话真正重确认的段；
不满足则挂起、不签出。两份同内容封段凭各自 package_digest / consent_id /
session_id / authorization_id 证明拿到的是不同版授权。封存件只含公用正文，
值班备注永不在包内且不可从包/回执还原。
EOF
