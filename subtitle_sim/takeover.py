"""Operations takeover ledger for the A-17 replacement subtitle seat.

This module deliberately does not replace the simulcast access protocol.  It
records the independent operations-desk facts (sold course slots, tuning
permissions, screen calendars and backup promises), consumes the real SIMSG
delivery/receipt/proof evidence produced by ``subtitle_sim.engine``, and only
registers a handover after the compatibility trial passes.  The actual old-seat
replacement still goes through suspend -> consent -> negotiate in the original
access program.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import engine
from .common import (
    SimError,
    Store,
    doc_hash,
    now_iso,
    sha256_hex,
    sign_doc,
    verify_doc,
)
from .viewer import normalize_readback_text

OPS_DESK = "ops-desk"
TRIAL_OFFICER = "trial-officer"
TRIAL_STAFF = "兼容试播岗-沈"
OPS_STAFF = "运营接管席-顾"

# The contract's sentence-ending reminder.  It is public audience text because
# it is inside --BODY--; it is never the duty-only note section.
TAIL_REMINDER = "【句尾提醒】请把本句完整显示到结尾；下课后归还字幕机并交还备用席。"


# ---------------------------------------------------------------------------
# Small signed-ledger helpers
# ---------------------------------------------------------------------------

def takeover_root(store: Store) -> Path:
    return store.root / "takeover"


def _rel(path: Path, store: Store) -> str:
    try:
        return str(path.resolve().relative_to(store.root.resolve()))
    except ValueError:
        return str(path)


def _resolve(store: Store, path_value: str | Path) -> Path:
    p = Path(path_value)
    return p if p.is_absolute() else store.root / p


def write_signed(
    store: Store, doc: Dict[str, Any], actor: str, rel_path: str
) -> Tuple[Dict[str, Any], Path]:
    signed = sign_doc(doc, store.key(actor)["secret_hex"])
    path = store.root / rel_path
    store.write_json(path, signed)
    return signed, path


def read_signed(store: Store, rel_path: str, actor: str) -> Tuple[Dict[str, Any], Path]:
    path = store.root / rel_path
    if not path.exists():
        raise SimError(f"缺少运营/试播记录: {rel_path}")
    doc = store.read_json(path)
    if not verify_doc(doc, store.public_for(actor)):
        raise SimError(f"记录签名无效或不是 {actor} 签署: {rel_path}")
    return doc, path


def audit(store: Store, actor: str, action: str, **details: Any) -> None:
    engine.append_audit(store, actor, action, **details)


def parse_time(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def intervals_overlap(start_a: str, end_a: str, start_b: str, end_b: str) -> bool:
    return parse_time(start_a) < parse_time(end_b) and parse_time(start_b) < parse_time(end_a)


def print_json(doc: Any) -> None:
    print(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True))


# ---------------------------------------------------------------------------
# Sold course slots and backup promise
# ---------------------------------------------------------------------------

def register_course(
    store: Store,
    course_id: str,
    scene_id: str,
    title: str,
    slot_start: str,
    slot_end: str,
    audience_count: int,
    required_tail: str,
    backup_seat: str,
    backup_deadline: str,
) -> Dict[str, Any]:
    if parse_time(slot_end) <= parse_time(slot_start):
        raise SimError("课程时段结束时间必须晚于开始时间")
    if not required_tail:
        raise SimError("必须登记合约指定的句尾提醒")
    doc = {
        "schema": "subtitle-sim/ops-course-slot/v1",
        "course_id": course_id,
        "scene_id": scene_id,
        "title": title,
        "slot_start": slot_start,
        "slot_end": slot_end,
        "audience_count": audience_count,
        "subtitle_service_sold": True,
        "service_status": "已售字幕服务且观众已领取",
        "required_public_tail": required_tail,
        "backup_seat": backup_seat,
        "backup_return_promise": {
            "seat_id": backup_seat,
            "deadline": backup_deadline,
            "rule": (
                "短停/交接窗口结束前若没有替机已播全句的签名回单，"
                "必须在承诺窗口内留用备用旧席，或给出真实顺延；计划画面不能充回单"
            ),
        },
        "registered_by": OPS_STAFF,
        "registered_at": now_iso(),
    }
    signed, path = write_signed(
        store, doc, OPS_DESK, f"takeover/courses/{course_id}.course.json"
    )
    audit(store, OPS_DESK, "course-slot-registered", course_id=course_id, path=_rel(path, store))
    print(f"已登记已售课堂时段: {course_id} {slot_start}..{slot_end}")
    print(f"  合约必留句尾: {required_tail}")
    print(f"  备用席承诺: {backup_seat} 截止 {backup_deadline}")
    return signed


def load_course(store: Store, course_id: str) -> Dict[str, Any]:
    doc, _ = read_signed(store, f"takeover/courses/{course_id}.course.json", OPS_DESK)
    return doc


# ---------------------------------------------------------------------------
# Operator tuning permissions (separate from device capability validity)
# ---------------------------------------------------------------------------

def grant_tuning_permission(
    store: Store,
    permission_id: str,
    operator_id: str,
    operator_name: str,
    seat_id: str,
    valid_from: str,
    valid_until: str,
    scopes: List[str],
    course_id: Optional[str] = None,
) -> Dict[str, Any]:
    # Loading the capability verifies the device certificate even when an
    # operational permission is later revoked.
    cap = store.load_capability(seat_id)
    if cap.get("scene_id") != "A-17" and course_id:
        course = load_course(store, course_id)
        if cap.get("scene_id") != course["scene_id"]:
            raise SimError("调机许可指向的设备能力声明场次与课程不一致")
    if parse_time(valid_until) <= parse_time(valid_from):
        raise SimError("调机许可有效期无效")
    doc = {
        "schema": "subtitle-sim/device-tuning-permission/v1",
        "permission_id": permission_id,
        "operator_id": operator_id,
        "operator_name": operator_name,
        "seat_id": seat_id,
        "course_id": course_id,
        "scopes": scopes,
        "status": "active",
        "valid_from": valid_from,
        "valid_until": valid_until,
        "device_capability_hash": doc_hash(cap),
        "granted_by": OPS_STAFF,
        "issued_at": now_iso(),
    }
    signed, path = write_signed(
        store, doc, OPS_DESK, f"takeover/permissions/{permission_id}.grant.json"
    )
    audit(
        store,
        OPS_DESK,
        "tuning-permission-granted",
        permission_id=permission_id,
        operator_id=operator_id,
        seat_id=seat_id,
        scopes=scopes,
    )
    print(f"已授予调机许可: {operator_id}({operator_name}) -> {seat_id} [{','.join(scopes)}]")
    return signed


def revoke_tuning_permission(
    store: Store, permission_id: str, operator_id: str, reason: str
) -> Dict[str, Any]:
    grant, _ = read_signed(
        store, f"takeover/permissions/{permission_id}.grant.json", OPS_DESK
    )
    if grant.get("operator_id") != operator_id:
        raise SimError(f"许可 {permission_id} 不属于经办人 {operator_id}")
    doc = {
        "schema": "subtitle-sim/device-tuning-permission-revocation/v1",
        "permission_id": permission_id,
        "operator_id": operator_id,
        "seat_id": grant["seat_id"],
        "reason": reason,
        "revoked_by": OPS_STAFF,
        "revoked_at": now_iso(),
        "grant_hash": doc_hash(grant),
        "rule": "撤权只关闭运营调机入口；设备能力声明仍按原签名/场次独立验证",
    }
    signed, path = write_signed(
        store, doc, OPS_DESK, f"takeover/permissions/{permission_id}.revocation.json"
    )
    audit(
        store,
        OPS_DESK,
        "tuning-permission-revoked",
        permission_id=permission_id,
        operator_id=operator_id,
        reason=reason,
        path=_rel(path, store),
    )
    print(f"已撤销调机许可 {permission_id}（{operator_id}）: {reason}")
    print("设备证不会因撤权而失效；但运营接管决策不得再使用该经办许可。")
    return signed


def active_tuning_permission(
    store: Store, operator_id: str, seat_id: str
) -> Optional[Dict[str, Any]]:
    perm_dir = takeover_root(store) / "permissions"
    if not perm_dir.exists():
        return None
    now = parse_time(now_iso())
    matches: List[Dict[str, Any]] = []
    for grant_path in sorted(perm_dir.glob("*.grant.json")):
        grant = store.read_json(grant_path)
        if not verify_doc(grant, store.public_for(OPS_DESK)):
            raise SimError(f"调机许可签名无效: {grant_path}")
        if grant.get("operator_id") != operator_id or grant.get("seat_id") != seat_id:
            continue
        rev_path = grant_path.with_name(f"{grant['permission_id']}.revocation.json")
        if rev_path.exists():
            revocation = store.read_json(rev_path)
            if not verify_doc(revocation, store.public_for(OPS_DESK)):
                raise SimError("调机许可撤销记录签名无效")
            if revocation.get("permission_id") == grant["permission_id"]:
                continue
        if not (parse_time(grant["valid_from"]) <= now <= parse_time(grant["valid_until"])):
            continue
        matches.append(grant)
    return sorted(matches, key=lambda d: d.get("issued_at", ""))[-1] if matches else None


# ---------------------------------------------------------------------------
# Screen calendar and pre-show preview allocation
# ---------------------------------------------------------------------------

def register_screen(
    store: Store,
    screen_id: str,
    label: str,
    audience_visible: bool,
    eligible_for_preview: bool,
) -> Dict[str, Any]:
    doc = {
        "schema": "subtitle-sim/screen-resource/v1",
        "screen_id": screen_id,
        "label": label,
        "audience_visible": audience_visible,
        "eligible_for_preview": eligible_for_preview,
        "registered_by": OPS_STAFF,
        "registered_at": now_iso(),
    }
    signed, _ = write_signed(
        store, doc, OPS_DESK, f"takeover/resources/screens/{screen_id}.json"
    )
    audit(store, OPS_DESK, "screen-resource-registered", screen_id=screen_id)
    print(f"已登记屏位资源: {screen_id} / {label}")
    return signed


def load_screen(store: Store, screen_id: str) -> Dict[str, Any]:
    doc, _ = read_signed(store, f"takeover/resources/screens/{screen_id}.json", OPS_DESK)
    return doc


def _calendar_events(store: Store) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    res_dir = takeover_root(store) / "reservations"
    if res_dir.exists():
        for p in sorted(res_dir.glob("*.json")):
            doc = store.read_json(p)
            if not verify_doc(doc, store.public_for(OPS_DESK)):
                raise SimError(f"屏位预约签名无效: {p}")
            events.append(
                {
                    "id": doc.get("reservation_id"),
                    "screen_id": doc["screen_id"],
                    "start": doc["start"],
                    "end": doc["end"],
                    "status": doc.get("status", "reserved"),
                    "kind": "trial-reservation",
                }
            )
    prev_dir = takeover_root(store) / "previews"
    if prev_dir.exists():
        for p in sorted(prev_dir.glob("*.json")):
            doc = store.read_json(p)
            if not verify_doc(doc, store.public_for(OPS_DESK)):
                raise SimError(f"场前预览记录签名无效: {p}")
            screen_id = doc.get("allocated_screen_id") or doc.get("requested_screen_id")
            if screen_id and doc.get("status") != "blocked":
                events.append(
                    {
                        "id": doc["preview_id"],
                        "screen_id": screen_id,
                        "start": doc["start"],
                        "end": doc["end"],
                        "status": doc.get("status", "scheduled"),
                        "kind": "pre-show-preview",
                    }
                )
    return events


def _conflicting_event(
    events: List[Dict[str, Any]],
    screen_id: str,
    start: str,
    end: str,
    ignore_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    for event in events:
        if event["screen_id"] != screen_id:
            continue
        if ignore_id and event["id"] == ignore_id:
            continue
        if event.get("status") in ("cancelled", "completed"):
            continue
        if intervals_overlap(start, end, event["start"], event["end"]):
            return event
    return None


def reserve_screen(
    store: Store,
    reservation_id: str,
    screen_id: str,
    start: str,
    end: str,
    trial_id: str,
    purpose: str = "compatibility-trial",
) -> Dict[str, Any]:
    load_screen(store, screen_id)
    if parse_time(end) <= parse_time(start):
        raise SimError("屏位预约结束时间必须晚于开始时间")
    conflict = _conflicting_event(_calendar_events(store), screen_id, start, end)
    if conflict:
        raise SimError(
            f"SCREEN_CONFLICT: {screen_id} 在 {start}..{end} 已被 {conflict['kind']} "
            f"{conflict['id']} 占用（{conflict['start']}..{conflict['end']}）"
        )
    doc = {
        "schema": "subtitle-sim/screen-reservation/v1",
        "reservation_id": reservation_id,
        "screen_id": screen_id,
        "purpose": purpose,
        "trial_id": trial_id,
        "start": start,
        "end": end,
        "audience_visible": False,
        "status": "reserved",
        "reserved_by": OPS_STAFF,
        "reserved_at": now_iso(),
        "rule": "试播屏在试播窗口内不向观众显示；它仍占屏位日历容量",
    }
    signed, path = write_signed(
        store, doc, OPS_DESK, f"takeover/reservations/{reservation_id}.json"
    )
    audit(store, OPS_DESK, "screen-reserved", reservation_id=reservation_id, screen_id=screen_id)
    print(f"已预占试播屏: {screen_id} {start}..{end} -> {reservation_id}")
    return signed


def schedule_preview(
    store: Store,
    preview_id: str,
    course_id: Optional[str],
    start: str,
    end: str,
    requested_screen: Optional[str],
    eligible_screens: List[str],
) -> Dict[str, Any]:
    if parse_time(end) <= parse_time(start):
        raise SimError("场前预览结束时间必须晚于开始时间")
    registry = {}
    screen_dir = takeover_root(store) / "resources" / "screens"
    if screen_dir.exists():
        for p in screen_dir.glob("*.json"):
            doc = store.read_json(p)
            if verify_doc(doc, store.public_for(OPS_DESK)):
                registry[doc["screen_id"]] = doc

    candidates: List[str] = []
    if requested_screen:
        candidates.append(requested_screen)
    for sid in eligible_screens:
        if sid not in candidates:
            candidates.append(sid)
    if not candidates:
        candidates = [sid for sid, doc in registry.items() if doc.get("eligible_for_preview")]

    events = _calendar_events(store)
    avoided: List[Dict[str, Any]] = []
    allocated: Optional[str] = None
    allocation_reason = ""
    for sid in candidates:
        screen = registry.get(sid)
        if screen is None:
            raise SimError(f"屏位资源未登记: {sid}")
        if not screen.get("eligible_for_preview"):
            continue
        conflict = _conflicting_event(events, sid, start, end, ignore_id=preview_id)
        if conflict:
            avoided.append(
                {
                    "screen_id": sid,
                    "conflicting_id": conflict["id"],
                    "conflicting_kind": conflict["kind"],
                    "window": [conflict["start"], conflict["end"]],
                }
            )
            continue
        allocated = sid
        if requested_screen == sid:
            allocation_reason = "requested-screen-free"
        elif requested_screen:
            allocation_reason = "requested-screen-busy-allocated-alternate"
        else:
            allocation_reason = "auto-allocated-free-screen"
        break

    doc: Dict[str, Any] = {
        "schema": "subtitle-sim/pre-show-preview/v1",
        "preview_id": preview_id,
        "course_id": course_id,
        "start": start,
        "end": end,
        "requested_screen_id": requested_screen,
        "eligible_screens": candidates,
        "required_screens": 1,
        "avoided_conflicts": avoided,
        "scheduled_by": OPS_STAFF,
        "scheduled_at": now_iso(),
    }
    if allocated is None:
        doc.update(
            {
                "allocated_screen_id": None,
                "status": "blocked",
                "allocation_reason": "no-eligible-screen-free",
            }
        )
        write_signed(store, doc, OPS_DESK, f"takeover/previews/{preview_id}.json")
        raise SimError(
            f"PREVIEW_SCREEN_BLOCKED: 场前预览 {preview_id} 在 {start}..{end} 没有可用屏；"
            f"冲突={json.dumps(avoided, ensure_ascii=False)}"
        )

    doc.update(
        {
            "allocated_screen_id": allocated,
            "status": "scheduled",
            "allocation_reason": allocation_reason,
            "audience_visible": True,
        }
    )
    signed, path = write_signed(store, doc, OPS_DESK, f"takeover/previews/{preview_id}.json")
    audit(
        store,
        OPS_DESK,
        "pre-show-preview-scheduled",
        preview_id=preview_id,
        allocated_screen=allocated,
        requested_screen=requested_screen,
        path=_rel(path, store),
    )
    print(f"场前预览 {preview_id} 已排期: {start}..{end}")
    print(f"  请求屏位: {requested_screen or '自动'}；实际开屏: {allocated}（{allocation_reason}）")
    if avoided:
        print(f"  避开冲突: {json.dumps(avoided, ensure_ascii=False)}")
    return signed


def check_preview(store: Store, preview_id: str) -> Dict[str, Any]:
    doc, _ = read_signed(store, f"takeover/previews/{preview_id}.json", OPS_DESK)
    if doc.get("status") == "blocked" or not doc.get("allocated_screen_id"):
        raise SimError(f"预览 {preview_id} 没有已分配屏位，不能正常开")
    conflict = _conflicting_event(
        _calendar_events(store),
        doc["allocated_screen_id"],
        doc["start"],
        doc["end"],
        ignore_id=preview_id,
    )
    if conflict:
        raise SimError(f"预览 {preview_id} 开屏前发现新冲突: {conflict['id']}")
    print(f"PREVIEW_OPENABLE {preview_id} on {doc['allocated_screen_id']}")
    return doc


# ---------------------------------------------------------------------------
# Compatibility trial and evidence
# ---------------------------------------------------------------------------

def start_trial(
    store: Store,
    trial_id: str,
    course_id: str,
    arrangement: str,
    screen_id: str,
    replacement_seat: str,
    baseline_seat: str,
    window_start: str,
    window_end: str,
    reservation_id: Optional[str] = None,
    preview_id: Optional[str] = None,
) -> Dict[str, Any]:
    course = load_course(store, course_id)
    if arrangement not in ("side-screen-pre-reserved", "short-stop-at-old-position"):
        raise SimError("接管安排只能是 side-screen-pre-reserved 或 short-stop-at-old-position")
    if parse_time(window_end) <= parse_time(window_start):
        raise SimError("试播窗口无效")

    reservation = None
    if arrangement == "side-screen-pre-reserved":
        if not reservation_id:
            raise SimError("旁屏预占方案必须提供 screen reservation_id")
        reservation, _ = read_signed(
            store, f"takeover/reservations/{reservation_id}.json", OPS_DESK
        )
        if reservation["screen_id"] != screen_id:
            raise SimError("试播记录屏位与预占屏位不一致")
        if reservation.get("status") != "reserved":
            raise SimError(f"试播屏预约状态不是 reserved: {reservation.get('status')}")
        if not (
            parse_time(reservation["start"]) <= parse_time(window_start)
            and parse_time(window_end) <= parse_time(reservation["end"])
        ):
            raise SimError("试播窗口超出已预占屏位窗口")
    elif screen_id != f"MAIN-{course['scene_id']}-OLD-POSITION":
        # The short-stop plan reuses the old seat's original display position.
        # Keep the identifier explicit so no side-screen reservation is implied.
        raise SimError("短停借位方案的 screen-id 必须是旧席原显示位 MAIN-<scene>-OLD-POSITION")

    replacement_cap = store.load_capability(replacement_seat)
    baseline_cap = store.load_capability(baseline_seat)
    for seat_id, cap in ((replacement_seat, replacement_cap), (baseline_seat, baseline_cap)):
        if cap.get("scene_id") != course["scene_id"]:
            raise SimError(f"试播席 {seat_id} 能力声明场次与已售课程不一致")
    if replacement_cap.get("kind") != "old":
        raise SimError("替机是旧席型公开字幕端点；不能用新席能力代替")
    if not replacement_cap.get("display", {}).get("readable_new_font"):
        raise SimError("替机能力声明没有可读新字号显示能力")

    doc = {
        "schema": "subtitle-sim/compatibility-trial/v1",
        "trial_id": trial_id,
        "course_id": course_id,
        "arrangement": arrangement,
        "screen_id": screen_id,
        "reservation_id": reservation_id,
        "preview_id": preview_id,
        "replacement_seat": replacement_seat,
        "baseline_seat": baseline_seat,
        "window_start": window_start,
        "window_end": window_end,
        "staff": TRIAL_STAFF,
        "status": "collecting-evidence",
        "cases": [],
        "created_at": now_iso(),
    }
    signed, path = write_signed(store, doc, TRIAL_OFFICER, f"takeover/trials/{trial_id}.trial.json")
    audit(store, TRIAL_OFFICER, "compatibility-trial-started", trial_id=trial_id, path=_rel(path, store))
    print(f"兼容试播已建档: {trial_id} arrangement={arrangement} screen={screen_id}")
    return signed


def load_trial(store: Store, trial_id: str) -> Dict[str, Any]:
    doc, _ = read_signed(store, f"takeover/trials/{trial_id}.trial.json", TRIAL_OFFICER)
    return doc


def save_trial(store: Store, trial: Dict[str, Any]) -> Dict[str, Any]:
    trial_id = trial["trial_id"]
    trial["updated_at"] = now_iso()
    signed, _ = write_signed(store, trial, TRIAL_OFFICER, f"takeover/trials/{trial_id}.trial.json")
    return signed


def add_trial_case(
    store: Store,
    trial_id: str,
    case_id: str,
    message_id: str,
    font_size_px: int,
    display_width_cols: int,
) -> Dict[str, Any]:
    trial = load_trial(store, trial_id)
    course = load_course(store, trial["course_id"])
    replacement_seat = trial["replacement_seat"]
    baseline_seat = trial["baseline_seat"]
    tail = course["required_public_tail"]

    meta = engine.load_message_meta(store, message_id)
    session = store.load_session(meta["session_id"])
    if meta.get("scene_id") != course["scene_id"]:
        raise SimError("试播消息场次与课程记录不一致")
    if replacement_seat not in meta.get("trial_seats", []):
        raise SimError(
            f"{message_id} 的原程序路由没有把公开正文实际送达试播替机 {replacement_seat}"
        )

    body_path = store.audience_dir / f"{message_id}.audience.txt"
    if not body_path.exists():
        raise SimError(f"找不到观众公开正文归宿: {body_path}")
    body = body_path.read_text(encoding="utf-8").rstrip("\r\n")
    if sha256_hex(body) != meta["body_sha256"]:
        raise SimError("公开正文文件摘要与接入程序元数据不符")

    replacement_receipt = engine.load_receipt(store, replacement_seat, message_id)
    replacement_screen = engine._screen_text_from_receipt(store, replacement_receipt)
    readback_path = store.seat_readbacks(replacement_seat) / f"{message_id}.readback.json"
    if not readback_path.exists():
        raise SimError(f"替机尚未真实显示并产生读回: {readback_path}")
    readback = store.read_json(readback_path)
    if not verify_doc(readback, store.public_for(replacement_seat)):
        raise SimError("替机屏幕读回签名无效")

    # The same original message is normally routed to the active old seat.
    # Its receipt is bound to the production session and confirmed by the
    # original same-text proof; this is the on-site same-scene observation.
    baseline_receipt = engine.load_receipt(store, baseline_seat, message_id)
    engine.verify_receipt_for_session(baseline_receipt, session, store)
    baseline_screen = engine._screen_text_from_receipt(store, baseline_receipt)
    proof_path = store.proofs_dir / f"{message_id}.same-text.proof.json"
    if not proof_path.exists():
        raise SimError(f"同场旧席缺少原程序同文证明: {proof_path}")
    proof_result = engine.verify_saved_proof(store, proof_path)
    if not proof_result.get("valid"):
        raise SimError("同场旧席同文证明验证未通过")
    proof_doc = store.read_json(proof_path)
    if proof_doc.get("body_sha256") != meta["body_sha256"]:
        raise SimError("同场旧席证明的正文摘要与本次试播源稿不一致")

    checks = {
        "source_body_hash": sha256_hex(body) == meta["body_sha256"],
        "contract_tail_in_source": tail in body,
        "full_source_in_replacement_screen": body in replacement_screen,
        "contract_tail_in_replacement_screen": tail in replacement_screen,
        "replacement_readback_signature": verify_doc(
            readback, store.public_for(replacement_seat)
        ),
        "contract_tail_in_readback": tail in readback.get("readback_text", ""),
        "readback_covers_full_sentence": normalize_readback_text(
            readback.get("readback_text", "")
        )
        == normalize_readback_text(body),
        "baseline_receipt_session_bound": True,
        "baseline_proof_valid": proof_result["valid"],
        "same_body_hash_as_baseline_proof": proof_doc.get("body_sha256") == meta["body_sha256"],
        "contract_tail_in_baseline_screen": tail in baseline_screen,
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise SimError(f"试播证据 case {case_id} 不完整: {failed}")

    observation = {
        "schema": "subtitle-sim/trial-observation/v1",
        "observation_id": f"OBS-{trial_id}-{case_id}",
        "trial_id": trial_id,
        "case_id": case_id,
        "course_id": course["course_id"],
        "scene_id": course["scene_id"],
        "observer_role": TRIAL_STAFF,
        "observed_at": now_iso(),
        "message_id": message_id,
        "same_source_body_sha256": meta["body_sha256"],
        "replacement_seat": replacement_seat,
        "baseline_seat": baseline_seat,
        "baseline_receipt_path": str(
            (store.seat_receipts(baseline_seat) / f"{message_id}.receipt.json").relative_to(store.root)
        ),
        "baseline_screen_sha256": sha256_hex(baseline_screen),
        "baseline_proof_path": _rel(proof_path, store),
        "replacement_screen_sha256": replacement_receipt["screen_sha256"],
        "replacement_readback_path": _rel(readback_path, store),
        "on_site_finding": (
            "兼容试播岗核对原程序送达的同一合成公开正文；替机实际屏稿/读回与同场旧席"
            "真实回单、同文证明相互印证，合约句尾提醒未被窄屏或缩字截去"
        ),
        "checks": checks,
    }
    obs_signed, obs_path = write_signed(
        store,
        observation,
        TRIAL_OFFICER,
        f"takeover/trials/{trial_id}/observations/{case_id}.observation.json",
    )

    case = {
        "case_id": case_id,
        "message_id": message_id,
        "font_size_px": font_size_px,
        "display_width_cols": display_width_cols,
        "display_screen_id": replacement_receipt.get("display_screen_id"),
        "source": {
            "body_sha256": meta["body_sha256"],
            "body_path": _rel(body_path, store),
            "required_tail": tail,
        },
        "replacement": {
            "seat_id": replacement_seat,
            "receipt_path": _rel(
                store.seat_receipts(replacement_seat) / f"{message_id}.receipt.json", store
            ),
            "receipt_hash": doc_hash(replacement_receipt),
            "screen_path": replacement_receipt["screen_file"],
            "screen_sha256": replacement_receipt["screen_sha256"],
            "readback_path": _rel(readback_path, store),
            "readback_hash": doc_hash(readback),
        },
        "baseline": {
            "seat_id": baseline_seat,
            "receipt_path": observation["baseline_receipt_path"],
            "screen_sha256": observation["baseline_screen_sha256"],
            "proof_path": observation["baseline_proof_path"],
            "proof_check_count": len(proof_result["checks"]),
        },
        "observation_path": _rel(obs_path, store),
        "checks": checks,
    }
    trial["cases"] = [c for c in trial.get("cases", []) if c["case_id"] != case_id]
    trial["cases"].append(case)
    trial["status"] = "evidence-collected"
    save_trial(store, trial)
    audit(
        store,
        TRIAL_OFFICER,
        "trial-case-evidence-recorded",
        trial_id=trial_id,
        case_id=case_id,
        message_id=message_id,
        font_size_px=font_size_px,
        observation_path=_rel(obs_path, store),
    )
    print(f"试播证据已归档: {trial_id}/{case_id} {message_id} font={font_size_px}px width={display_width_cols}")
    return case


def submit_trial_readback(
    store: Store,
    trial_id: str,
    case_id: str,
    text: Optional[str] = None,
    text_file: Optional[str] = None,
) -> Dict[str, Any]:
    trial = load_trial(store, trial_id)
    case = next((c for c in trial.get("cases", []) if c["case_id"] == case_id), None)
    if case is None:
        raise SimError(f"试播 {trial_id} 没有 case {case_id}；请先真实显示并归档证据")
    if text_file:
        text = Path(text_file).read_text(encoding="utf-8").rstrip("\r\n")
    if text is None:
        raise SimError("必须提供 --text 或 --text-file 的替机真实读回内容")
    seat_id = trial["replacement_seat"]
    message_id = case["message_id"]
    readback = {
        "schema": "subtitle-sim/device-screen-readback/v1",
        "readback_type": "device-readback-submission",
        "seat_id": seat_id,
        "message_id": message_id,
        "trial_id": trial_id,
        "case_id": case_id,
        "readback_text": text,
        "readback_sha256": sha256_hex(text),
        "read_at": now_iso(),
        "channel": "simulated-replacement-screen-readback-endpoint",
    }
    path = takeover_root(store) / "trials" / trial_id / "readbacks" / f"{case_id}.readback.json"
    signed, _ = write_signed(
        store,
        readback,
        seat_id,
        _rel(path, store),
    )
    case["replacement"]["readback_path"] = _rel(path, store)
    case["replacement"]["readback_hash"] = doc_hash(signed)
    case["replacement"]["readback_submission"] = "external-device-readback"
    save_trial(store, trial)
    audit(
        store,
        seat_id,
        "device-readback-recorded",
        trial_id=trial_id,
        case_id=case_id,
        message_id=message_id,
        readback_sha256=readback["readback_sha256"],
        chars=len(text),
    )
    print(f"已记录替机读回: {trial_id}/{case_id} {len(text)} 字 sha256={readback['readback_sha256'][:16]}…")
    return signed


def _check_case_evidence(
    store: Store, trial: Dict[str, Any], course: Dict[str, Any], case: Dict[str, Any]
) -> Tuple[bool, List[Dict[str, Any]]]:
    checks: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    tail = course["required_public_tail"]
    seat_id = trial["replacement_seat"]
    baseline_seat = trial["baseline_seat"]
    message_id = case["message_id"]

    meta = engine.load_message_meta(store, message_id)
    body = (store.audience_dir / f"{message_id}.audience.txt").read_text(
        encoding="utf-8"
    ).rstrip("\r\n")
    add("source-message-signature-and-metadata", True, meta["message_id"])
    add("source-body-hash", sha256_hex(body) == meta["body_sha256"])
    add("contract-tail-in-source", tail in body)

    receipt = engine.load_receipt(store, seat_id, message_id)
    screen = engine._screen_text_from_receipt(store, receipt)
    add("replacement-receipt-signature", True, receipt["receipt_type"])
    add("replacement-screen-hash", receipt["screen_sha256"] == sha256_hex(screen))
    add("full-source-in-replacement-screen", body in screen)
    add("contract-tail-in-replacement-screen", tail in screen)

    rb_path = _resolve(store, case["replacement"]["readback_path"])
    readback = store.read_json(rb_path)
    add("replacement-readback-signature", verify_doc(readback, store.public_for(seat_id)))
    rb_text = readback.get("readback_text", "")
    add("contract-tail-in-readback", tail in rb_text, f"readback_chars={len(rb_text)}")
    add(
        "readback-covers-full-sentence",
        normalize_readback_text(rb_text) == normalize_readback_text(body),
        f"source_chars={len(body)}",
    )
    add("two-font-case-metadata", bool(case.get("font_size_px")), f"font={case.get('font_size_px')}")

    proof_path = _resolve(store, case["baseline"]["proof_path"])
    proof_result = engine.verify_saved_proof(store, proof_path)
    add(
        "same-scene-old-seat-real-proof",
        proof_result["valid"],
        f"{len(proof_result['checks'])} verification checks",
    )
    baseline_receipt = engine.load_receipt(store, baseline_seat, message_id)
    baseline_screen = engine._screen_text_from_receipt(store, baseline_receipt)
    add("same-scene-old-seat-tail-observed", tail in baseline_screen)

    obs_path = _resolve(store, case["observation_path"])
    observation = store.read_json(obs_path)
    add(
        "compatibility-observation-signature",
        verify_doc(observation, store.public_for(TRIAL_OFFICER)),
    )
    return all(c["ok"] for c in checks), checks


def evaluate_trial(store: Store, trial_id: str) -> Dict[str, Any]:
    trial = load_trial(store, trial_id)
    course = load_course(store, trial["course_id"])
    all_checks: List[Dict[str, Any]] = []
    case_results: List[Dict[str, Any]] = []
    passed = True

    for case in trial.get("cases", []):
        case_ok, checks = _check_case_evidence(store, trial, course, case)
        passed = passed and case_ok
        all_checks.extend({"case_id": case["case_id"], **c} for c in checks)
        case_results.append(
            {
                "case_id": case["case_id"],
                "message_id": case["message_id"],
                "font_size_px": case.get("font_size_px"),
                "display_width_cols": case.get("display_width_cols"),
                "passed": case_ok,
                "failed": [c["name"] for c in checks if not c["ok"]],
            }
        )

    font_sizes = sorted({c.get("font_size_px") for c in trial.get("cases", []) if c.get("font_size_px")})
    add_global = lambda name, ok, detail="": all_checks.append(
        {"case_id": "*", "name": name, "ok": bool(ok), "detail": detail}
    )
    add_global("at-least-two-display-cases", len(trial.get("cases", [])) >= 2)
    add_global("two-distinct-font-sizes", len(font_sizes) >= 2, f"fonts={font_sizes}")
    cap = store.load_capability(trial["replacement_seat"])
    add_global("replacement-device-certificate-valid", True, f"hash={doc_hash(cap)[:16]}")
    add_global("sold-course-record", course.get("subtitle_service_sold") is True)

    if trial.get("arrangement") == "side-screen-pre-reserved" and trial.get("reservation_id"):
        reservation, _ = read_signed(
            store,
            f"takeover/reservations/{trial['reservation_id']}.json",
            OPS_DESK,
        )
        add_global(
            "trial-screen-reservation-valid",
            reservation["screen_id"] == trial["screen_id"]
            and reservation.get("status") == "reserved",
            reservation["reservation_id"],
        )

    passed = passed and all(c["ok"] for c in all_checks if c["case_id"] == "*")
    failed_reasons = [
        f"{c['case_id']}:{c['name']}:{c['detail']}" for c in all_checks if not c["ok"]
    ]
    verdict = {
        "schema": "subtitle-sim/trial-verdict/v1",
        "verdict_id": f"VERDICT-{trial_id}",
        "trial_id": trial_id,
        "course_id": trial["course_id"],
        "scene_id": course["scene_id"],
        "issued_by": TRIAL_STAFF,
        "issued_at": now_iso(),
        "evidence_passed": passed,
        "case_results": case_results,
        "checks": all_checks,
        "blocking_reasons": failed_reasons,
        "required_public_tail": course["required_public_tail"],
        "conclusion": (
            "试播证据支持把 old-3 作为当前课程旧席替机：两种字号均经原程序真实送稿、"
            "替机实际显示/读回全句并保留句尾提醒，且有同场旧席回单与证明互证。"
            "仍须运营许可、窗口和原程序换机重协商后才能对观众启用。"
            if passed
            else "试播证据不支持切换：不得用登录亮屏或计划画面替代替机已播全句回单。"
        ),
    }
    signed, path = write_signed(
        store, verdict, TRIAL_OFFICER, f"takeover/verdicts/{verdict['verdict_id']}.verdict.json"
    )
    audit(
        store,
        TRIAL_OFFICER,
        "trial-verdict-issued",
        trial_id=trial_id,
        passed=passed,
        path=_rel(path, store),
        blocking_count=len(failed_reasons),
    )
    print(json.dumps({"verdict_path": str(path), "evidence_passed": passed, "blocking_reasons": failed_reasons}, ensure_ascii=False, indent=2))
    if passed:
        print(f"TRIAL_PASS {trial_id}")
    else:
        print(f"TRIAL_FAIL {trial_id}")
    return signed


# ---------------------------------------------------------------------------
# Operations decision, registration and activation
# ---------------------------------------------------------------------------

def decide_takeover(
    store: Store,
    trial_id: str,
    decision: str,
    operator_id: str,
    reason: str,
    arrangement_id: Optional[str] = None,
    mode: str = "retain-old",
    postpone_until: Optional[str] = None,
    preview_id: Optional[str] = None,
) -> Dict[str, Any]:
    if decision not in ("enable", "defer"):
        raise SimError("decision 只能是 enable 或 defer")
    if mode not in ("retain-old", "postpone"):
        raise SimError("defer 模式只能是 retain-old 或 postpone")

    trial = load_trial(store, trial_id)
    course = load_course(store, trial["course_id"])
    verdict, _ = read_signed(
        store, f"takeover/verdicts/VERDICT-{trial_id}.verdict.json", TRIAL_OFFICER
    )
    if verdict.get("trial_id") != trial_id:
        raise SimError("试播结论与试播编号不匹配")

    permission = active_tuning_permission(store, operator_id, trial["replacement_seat"])
    if permission is None:
        raise SimError(
            f"OPERATOR_NOT_AUTHORIZED: {operator_id} 对 {trial['replacement_seat']} "
            "没有有效调机许可；设备能力声明即使有效也不得开放接管"
        )
    scopes = permission.get("scopes", [])
    if not ({"takeover-handover", "device-tuning"} & set(scopes)):
        raise SimError(f"调机许可 {permission['permission_id']} 不含接管/调机范围: {scopes}")

    now = parse_time(now_iso())
    if now > parse_time(course["slot_end"]):
        raise SimError("课程时段已结束，不能在该窗口登记接管")

    aid = arrangement_id or f"ARR-{course['course_id']}-{now_iso().replace(':', '').replace('-', '')}"
    arr_path = takeover_root(store) / "arrangements" / f"{aid}.arrangement.json"
    if arr_path.exists():
        raise SimError(f"接管安排已存在，不能重复登记: {aid}")

    preview_doc = None
    if preview_id:
        preview_doc, _ = read_signed(store, f"takeover/previews/{preview_id}.json", OPS_DESK)

    timeline = [
        {"at": trial["created_at"], "event": "compatibility-trial-created", "trial_id": trial_id},
        {"at": verdict["issued_at"], "event": "trial-verdict-issued", "passed": verdict["evidence_passed"]},
        {"at": now_iso(), "event": "operations-decision", "decision": decision, "operator_id": operator_id},
    ]

    if decision == "enable":
        if not verdict["evidence_passed"]:
            raise SimError(
                "TRIAL_EVIDENCE_INSUFFICIENT: 试播未取得替机完整全句回单/句尾证据，"
                "运营台不得登记启用新席；应留用旧席或真实顺延"
            )
        status = "registered-enabled-awaiting-original-renegotiation"
        action = "register-new-seat-for-course"
    elif mode == "postpone" or postpone_until:
        if not postpone_until:
            raise SimError("真实顺延必须给出 postpone-until 新窗口")
        status = "postponed-with-real-new-window"
        action = "give-real-postponement"
        timeline.append({"at": now_iso(), "event": "postponed-until", "postpone_until": postpone_until})
    else:
        status = "deferred-old-seat-retained"
        action = "retain-backup-old-seat"

    arrangement = {
        "schema": "subtitle-sim/takeover-arrangement/v1",
        "arrangement_id": aid,
        "course_id": course["course_id"],
        "scene_id": course["scene_id"],
        "course_title": course["title"],
        "subtitle_service_sold": True,
        "audience_count": course["audience_count"],
        "decision": decision,
        "action": action,
        "status": status,
        "chosen_takeover_arrangement": trial["arrangement"],
        "trial_id": trial_id,
        "verdict_id": verdict["verdict_id"],
        "verdict_hash": doc_hash(verdict),
        "verdict_passed": verdict["evidence_passed"],
        "operator_id": operator_id,
        "permission_id": permission["permission_id"],
        "replacement_seat": trial["replacement_seat"],
        "baseline_seat": trial["baseline_seat"],
        "device_capability_hash": permission.get("device_capability_hash"),
        "schedule": {
            "course_slot": [course["slot_start"], course["slot_end"]],
            "trial_window": [trial["window_start"], trial["window_end"]],
            "trial_screen": trial["screen_id"],
            "reservation_id": trial.get("reservation_id"),
            "preview_id": preview_id or trial.get("preview_id"),
            "preview_allocated_screen": preview_doc.get("allocated_screen_id") if preview_doc else None,
            "preview_requested_screen": preview_doc.get("requested_screen_id") if preview_doc else None,
        },
        "audience_visibility": {
            "planned_from": course["slot_start"],
            "actual_activated_at": None,
            "serving_session_id": None,
            "first_verified_message_id": None,
        },
        "backup_commitment": course["backup_return_promise"],
        "fallback_instruction": (
            "若原程序换机重协商或首场全句回单失败，按承诺恢复/保留 old-1；"
            "若无法在窗口内完成，登记真实顺延并向已受理场次提供本安排编号查询"
        ),
        "query": {
            "command": f"ops-desk arrangement-show --arrangement-id {aid} --root <runtime-root>",
            "by_course": f"ops-desk arrangement-show --course-id {course['course_id']} --root <runtime-root>",
            "artifact": f"takeover/arrangements/{aid}.arrangement.json",
        },
        "timeline": timeline,
        "reason": reason,
        "postpone_until": postpone_until,
        "created_at": now_iso(),
        "registered_by": OPS_STAFF,
    }
    signed, path = write_signed(
        store, arrangement, OPS_DESK, f"takeover/arrangements/{aid}.arrangement.json"
    )
    audit(
        store,
        OPS_DESK,
        "takeover-arrangement-registered",
        arrangement_id=aid,
        decision=decision,
        status=status,
        trial_id=trial_id,
        operator_id=operator_id,
        path=_rel(path, store),
    )
    print(f"已登记接管安排: {aid}")
    print(f"  decision={decision} status={status}")
    print(f"  查询: ops-desk arrangement-show --arrangement-id {aid}")
    return signed


def activate_arrangement(
    store: Store, arrangement_id: str, session_id: str, message_id: str
) -> Dict[str, Any]:
    arrangement, _ = read_signed(
        store, f"takeover/arrangements/{arrangement_id}.arrangement.json", OPS_DESK
    )
    if arrangement.get("decision") != "enable":
        raise SimError("只有 enable 安排可以激活新席；延后安排应继续留旧席或走顺延")
    session = store.load_session(session_id)
    if session["scene_id"] != arrangement["scene_id"]:
        raise SimError("激活会话场次与安排不一致")
    roster = {m["seat_id"]: m for m in session["roster"]}
    replacement = arrangement["replacement_seat"]
    new_seat = next((m["seat_id"] for m in session["roster"] if m["kind"] == "new"), None)
    if replacement not in roster or new_seat is None:
        raise SimError("新会话名册必须包含新席和已验替机 old-3；不能沿用旧会话名册")
    if roster[replacement]["capability_hash"] != doc_hash(store.load_capability(replacement)):
        raise SimError("替机当前能力声明与会话建立时摘要不一致，必须重新协商")

    meta = engine.load_message_meta(store, message_id)
    if meta["session_id"] != session_id:
        raise SimError("激活首句不属于登记的新会话")
    new_receipt = engine.load_receipt(store, new_seat, message_id)
    replacement_receipt = engine.load_receipt(store, replacement, message_id)
    engine.verify_receipt_for_session(new_receipt, session, store)
    engine.verify_receipt_for_session(replacement_receipt, session, store)
    proof_path = store.proofs_dir / f"{message_id}.same-text.proof.json"
    if not proof_path.exists():
        raise SimError("激活首句缺少原程序同文证明；不能仅凭显示成功登记观众启用")
    proof_result = engine.verify_saved_proof(store, proof_path)
    if not proof_result["valid"]:
        raise SimError("激活首句同文证明无效")

    updated = {k: v for k, v in arrangement.items() if k != "signature"}
    activated_at = now_iso()
    planned_visible_from = arrangement["audience_visibility"].get("planned_from") or arrangement["schedule"]["course_slot"][0]
    if parse_time(activated_at) < parse_time(planned_visible_from):
        # Pre-class handover: the verified seat is bound and proofed before the
        # sold slot opens; the audience-visible moment is the slot start.
        audience_visible_from = planned_visible_from
        audience_phase = "ready-before-sold-slot"
    else:
        audience_visible_from = activated_at
        audience_phase = "during-sold-slot"
    updated["status"] = "audience-serving-verified"
    updated["activated_at"] = activated_at
    updated["audience_visibility"] = {
        "planned_from": planned_visible_from,
        "audience_visible_from": audience_visible_from,
        "audience_phase": audience_phase,
        "actual_activated_at": activated_at,
        "serving_session_id": session_id,
        "first_verified_message_id": message_id,
        "first_receipt_at": replacement_receipt.get("viewed_at"),
        "proof_path": _rel(proof_path, store),
        "audience_can_see_verified_new_seat": True,
    }
    updated["timeline"].append(
        {
            "at": now_iso(),
            "event": "original-renegotiation-and-first-full-sentence-proof",
            "session_id": session_id,
            "message_id": message_id,
            "proof_path": _rel(proof_path, store),
        }
    )
    signed, path = write_signed(
        store, updated, OPS_DESK, f"takeover/arrangements/{arrangement_id}.arrangement.json"
    )
    audit(
        store,
        OPS_DESK,
        "new-seat-activated-for-audience",
        arrangement_id=arrangement_id,
        session_id=session_id,
        message_id=message_id,
        proof_path=_rel(proof_path, store),
    )
    print(f"新席已凭原程序新会话和全句回单激活: {arrangement_id} -> {session_id} / {message_id}")
    return signed


def find_arrangement(store: Store, arrangement_id: Optional[str], course_id: Optional[str]) -> Dict[str, Any]:
    arr_dir = takeover_root(store) / "arrangements"
    if arrangement_id:
        doc, _ = read_signed(store, f"takeover/arrangements/{arrangement_id}.arrangement.json", OPS_DESK)
        return doc
    if not course_id:
        raise SimError("必须提供 --arrangement-id 或 --course-id")
    matches: List[Dict[str, Any]] = []
    if arr_dir.exists():
        for p in sorted(arr_dir.glob("*.arrangement.json")):
            doc = store.read_json(p)
            if verify_doc(doc, store.public_for(OPS_DESK)) and doc.get("course_id") == course_id:
                matches.append(doc)
    if not matches:
        raise SimError(f"课程 {course_id} 还没有可查的接管安排")
    return sorted(matches, key=lambda d: d.get("created_at", ""))[-1]


def render_arrangement_markdown(arr: Dict[str, Any]) -> str:
    vis = arr.get("audience_visibility", {})
    sched = arr.get("schedule", {})
    lines = [
        f"# 字幕席接管安排 {arr['arrangement_id']}",
        "",
        f"- 已售课程：{arr['course_id']}《{arr.get('course_title','')}》（场次 {arr['scene_id']}，已售观众 {arr.get('audience_count')} 人）",
        f"- 决定：{arr['decision']} / {arr['status']}",
        f"- 接管方案：{arr['chosen_takeover_arrangement']}",
        f"- 试播结论：{arr['trial_id']}（verdict={arr['verdict_id']}，passed={arr['verdict_passed']}）",
        f"- 经办许可：{arr['operator_id']} / {arr['permission_id']}",
        f"- 替机：{arr['replacement_seat']}；同场旧席/备用：{arr['baseline_seat']}",
        f"- 课程窗口：{sched.get('course_slot', ['?','?'])[0]} → {sched.get('course_slot', ['?','?'])[1]}",
        f"- 试播窗口：{sched.get('trial_window', ['?','?'])[0]} → {sched.get('trial_window', ['?','?'])[1]}",
        f"- 试播屏：{sched.get('trial_screen')}（预约 {sched.get('reservation_id')}）",
        f"- 场前预览：{sched.get('preview_id')}；请求屏 {sched.get('preview_requested_screen')}；实际开屏 {sched.get('preview_allocated_screen')}",
        f"- 观众可见时间：{vis.get('audience_visible_from') or vis.get('planned_from')}（阶段 {vis.get('audience_phase', '已激活')}；实际激活 {vis.get('actual_activated_at') or '尚未完成原程序重协商'}）",
        f"- 首句证据：会话 {vis.get('serving_session_id')} / 消息 {vis.get('first_verified_message_id')} / 证明 {vis.get('proof_path')}",
        f"- 备用承诺：{arr['backup_commitment'].get('seat_id')} 截止 {arr['backup_commitment'].get('deadline')}",
        f"- 查询方式：`{arr['query']['command']}`",
        "",
        "## 时间线",
    ]
    for event in arr.get("timeline", []):
        lines.append(f"- {event.get('at')} {event.get('event')} " + json.dumps({k: v for k, v in event.items() if k not in ("at", "event")}, ensure_ascii=False, sort_keys=True))
    lines += ["", f"备注/原因：{arr.get('reason', '')}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ops-desk", description="运营接管席本地台账：课程时段、调机权限、屏位、试播结论和接管登记")
    parser.add_argument("--root", default=os.environ.get("SIM_ROOT", "runtime/default"), help="联播模拟根目录")
    root_parent = argparse.ArgumentParser(add_help=False)
    root_parent.add_argument("--root", default=argparse.SUPPRESS, help="本地状态根目录")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[root_parent], help=help_text)

    p = add("register-course", "登记已售课堂字幕时段和备用承诺")
    p.add_argument("--course-id", required=True)
    p.add_argument("--scene", default="A-17")
    p.add_argument("--title", default="同一堂已售课堂")
    p.add_argument("--slot-start", required=True)
    p.add_argument("--slot-end", required=True)
    p.add_argument("--audience-count", type=int, default=36)
    p.add_argument("--required-tail", default=TAIL_REMINDER)
    p.add_argument("--backup-seat", default="old-1")
    p.add_argument("--backup-deadline", required=True)
    p.set_defaults(func=cmd_register_course)

    p = add("register-screen", "登记屏位资源")
    p.add_argument("--screen-id", required=True)
    p.add_argument("--label", required=True)
    p.add_argument("--audience-visible", action="store_true")
    p.add_argument("--eligible-for-preview", action="store_true")
    p.set_defaults(func=cmd_register_screen)

    p = add("grant-tuning", "授予经办人设备调机许可")
    p.add_argument("--permission-id", required=True)
    p.add_argument("--operator", required=True, help="经办人 ID，例如 OP-CHEN")
    p.add_argument("--operator-name", default="调机员")
    p.add_argument("--seat", required=True)
    p.add_argument("--valid-from", required=True)
    p.add_argument("--valid-until", required=True)
    p.add_argument("--scopes", default="device-tuning,trial-screen-control,takeover-handover")
    p.add_argument("--course-id")
    p.set_defaults(func=cmd_grant)

    p = add("revoke-tuning", "撤销经办人调机许可（设备证仍有效）")
    p.add_argument("--permission-id", required=True)
    p.add_argument("--operator", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_revoke)

    p = add("reserve-screen", "预占试播屏")
    p.add_argument("--reservation-id", required=True)
    p.add_argument("--screen", required=True)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--trial-id", required=True)
    p.set_defaults(func=cmd_reserve)

    p = add("schedule-preview", "安排场前公开预览并处理屏位冲突")
    p.add_argument("--preview-id", required=True)
    p.add_argument("--course-id")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--requested-screen")
    p.add_argument("--eligible-screens", default="", help="逗号分隔候选屏；默认使用所有可预览屏")
    p.set_defaults(func=cmd_preview)

    p = add("check-preview", "复查预览是否仍可开")
    p.add_argument("--preview-id", required=True)
    p.set_defaults(func=cmd_check_preview)

    p = add("start-trial", "建立兼容试播档案")
    p.add_argument("--trial-id", required=True)
    p.add_argument("--course-id", required=True)
    p.add_argument("--arrangement", choices=["side-screen-pre-reserved", "short-stop-at-old-position"], required=True)
    p.add_argument("--screen", required=True)
    p.add_argument("--reservation-id")
    p.add_argument("--preview-id")
    p.add_argument("--replacement-seat", default="old-3")
    p.add_argument("--baseline-seat", default="old-1")
    p.add_argument("--window-start", required=True)
    p.add_argument("--window-end", required=True)
    p.set_defaults(func=cmd_start_trial)

    p = add("add-trial-case", "归档一个字号/消息的真实证据")
    p.add_argument("--trial-id", required=True)
    p.add_argument("--case-id", required=True)
    p.add_argument("--message", required=True)
    p.add_argument("--font-size", type=int, required=True)
    p.add_argument("--width", type=int, required=True)
    p.set_defaults(func=cmd_add_case)

    p = add("submit-readback", "记录/替换替机真实读回文本（故障注入或读回通道）")
    p.add_argument("--trial-id", required=True)
    p.add_argument("--case-id", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--text")
    g.add_argument("--text-file")
    p.set_defaults(func=cmd_submit_readback)

    p = add("evaluate-trial", "核验全部试播证据并签发结论")
    p.add_argument("--trial-id", required=True)
    p.set_defaults(func=cmd_evaluate)

    p = add("decide", "运营台凭结论登记启用或延后")
    p.add_argument("--trial-id", required=True)
    p.add_argument("--decision", choices=["enable", "defer"], required=True)
    p.add_argument("--operator", required=True)
    p.add_argument("--reason", default="按试播结论办理")
    p.add_argument("--arrangement-id")
    p.add_argument("--mode", choices=["retain-old", "postpone"], default="retain-old")
    p.add_argument("--postpone-until")
    p.add_argument("--preview-id")
    p.set_defaults(func=cmd_decide)

    p = add("activate-arrangement", "原程序重协商并取得首句证明后激活安排")
    p.add_argument("--arrangement-id", required=True)
    p.add_argument("--session-id", required=True)
    p.add_argument("--message", required=True)
    p.set_defaults(func=cmd_activate)

    p = add("arrangement-show", "查询可查的接管安排")
    p.add_argument("--arrangement-id")
    p.add_argument("--course-id")
    p.set_defaults(func=cmd_show_arrangement)

    p = add("arrangement-report", "输出中文接管安排记录")
    p.add_argument("--arrangement-id")
    p.add_argument("--course-id")
    p.set_defaults(func=cmd_report_arrangement)

    return parser


def cmd_register_course(args: argparse.Namespace) -> int:
    register_course(
        Store(args.root), args.course_id, args.scene, args.title, args.slot_start, args.slot_end,
        args.audience_count, args.required_tail, args.backup_seat, args.backup_deadline,
    )
    return 0


def cmd_register_screen(args: argparse.Namespace) -> int:
    register_screen(Store(args.root), args.screen_id, args.label, args.audience_visible, args.eligible_for_preview)
    return 0


def cmd_grant(args: argparse.Namespace) -> int:
    grant_tuning_permission(
        Store(args.root), args.permission_id, args.operator, args.operator_name, args.seat,
        args.valid_from, args.valid_until,
        [s.strip() for s in args.scopes.split(",") if s.strip()], args.course_id,
    )
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    revoke_tuning_permission(Store(args.root), args.permission_id, args.operator, args.reason)
    return 0


def cmd_reserve(args: argparse.Namespace) -> int:
    reserve_screen(
        Store(args.root), args.reservation_id, args.screen, args.start, args.end, args.trial_id
    )
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    eligible = [s.strip() for s in args.eligible_screens.split(",") if s.strip()]
    schedule_preview(
        Store(args.root), args.preview_id, args.course_id, args.start, args.end,
        args.requested_screen, eligible,
    )
    return 0


def cmd_check_preview(args: argparse.Namespace) -> int:
    check_preview(Store(args.root), args.preview_id)
    return 0


def cmd_start_trial(args: argparse.Namespace) -> int:
    start_trial(
        Store(args.root), args.trial_id, args.course_id, args.arrangement, args.screen,
        args.replacement_seat, args.baseline_seat, args.window_start, args.window_end,
        args.reservation_id, args.preview_id,
    )
    return 0


def cmd_add_case(args: argparse.Namespace) -> int:
    add_trial_case(
        Store(args.root), args.trial_id, args.case_id, args.message, args.font_size, args.width
    )
    return 0


def cmd_submit_readback(args: argparse.Namespace) -> int:
    submit_trial_readback(Store(args.root), args.trial_id, args.case_id, args.text, args.text_file)
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    verdict = evaluate_trial(Store(args.root), args.trial_id)
    return 0 if verdict.get("evidence_passed") else 2


def cmd_decide(args: argparse.Namespace) -> int:
    arrangement = decide_takeover(
        Store(args.root), args.trial_id, args.decision, args.operator, args.reason,
        args.arrangement_id, args.mode, args.postpone_until, args.preview_id,
    )
    print_json(arrangement)
    return 0


def cmd_activate(args: argparse.Namespace) -> int:
    activate_arrangement(Store(args.root), args.arrangement_id, args.session_id, args.message)
    return 0


def cmd_show_arrangement(args: argparse.Namespace) -> int:
    print_json(find_arrangement(Store(args.root), args.arrangement_id, args.course_id))
    return 0


def cmd_report_arrangement(args: argparse.Namespace) -> int:
    arr = find_arrangement(Store(args.root), args.arrangement_id, args.course_id)
    print(render_arrangement_markdown(arr))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except SimError as exc:
        print(f"拒绝: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"缺少文件: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - operational CLI reports cleanly
        print(f"内部错误: {type(exc).__name__}: {exc}", file=__import__("sys").stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
