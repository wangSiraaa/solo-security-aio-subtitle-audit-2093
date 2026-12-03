"""Archive lending desk: sealed, read-only replay packages bound to a consent version.

Design choice (one of the two offered services): **sealed snapshot**.  A replay
package is a read-only bundle of the audience-visible common body, sealed at issue
time, immutable thereafter, and openable offline.  It carries *exactly one* consent /
session binding.  A later edit cannot replace an already-sealed package, and the
retrieval register keeps the loaned public version identifiable for the full loan
period.

Security invariants enforced here:

* Only the public/common body is ever packaged.  Duty notes are never included and
  are not reconstructable from a package or a receipt.
* A *new* subscriber loan must bind to the consent of the **current** rebuilt session
  and to a segment that session actually re-confirmed.  An old-scene consent or
  same-text proof is valid only for historical verification; it may not authorize a
  new subscriber.
* A pending / not-consented borrow is *suspended* and no package is signed out.
* Two orders over identical text still carry distinct authorization versions, proven
  by distinct signed consent/session/authorization/stamp bindings and package digests
  even though ``body_sha256`` is equal.
"""
from __future__ import annotations

import json
from datetime import date, datetime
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

ARCHIVE_ROLE = "archive"
PACKAGE_SCHEMA = "subtitle-sim/archive-replay-package/v1"
STAMP_SCHEMA = "subtitle-sim/archive-borrow-stamp/v1"
AUTH_SCHEMA = "subtitle-sim/archive-borrow-authorization/v1"
LOAN_SCHEMA = "subtitle-sim/archive-loan/v1"
SUSPENSION_SCHEMA = "subtitle-sim/archive-borrow-suspension/v1"
MANIFEST_SCHEMA = "subtitle-sim/archive-manifest/v1"
REGISTER_SCHEMA = "subtitle-sim/archive-retrieval-register/v1"
OPEN_SCHEMA = "subtitle-sim/archive-open-event/v1"

# Fields that define a package's immutable identity.  Any change to these for the
# same archive number means a *different* package and must not overwrite the old one.
_DIGEST_FIELDS = (
    "archive_no",
    "sequence",
    "version",
    "body_sha256",
    "session_id",
    "scene_id",
    "generation",
    "consent_id",
    "consent_hash",
    "issue_kind",
)


# ---------------------------------------------------------------------------
# Paths / identity
# ---------------------------------------------------------------------------

def _archive_dir(store: Store, *parts: str) -> Path:
    return store.root / "archive" / Path(*parts)


def _stamps_dir(store: Store) -> Path:
    return _archive_dir(store, "stamps")


def _auth_dir(store: Store) -> Path:
    return _archive_dir(store, "authorizations")


def _packages_dir(store: Store) -> Path:
    return _archive_dir(store, "packages")


def _loans_dir(store: Store) -> Path:
    return _archive_dir(store, "loans")


def _suspensions_dir(store: Store) -> Path:
    return _archive_dir(store, "suspensions")


def _manifests_dir(store: Store) -> Path:
    return _archive_dir(store, "manifests")


def _register_path(store: Store) -> Path:
    return _archive_dir(store, "retrieval-register.json")


def _opens_path(store: Store) -> Path:
    return _archive_dir(store, "opens.jsonl")


def ensure_archive_identity(store: Store) -> Dict[str, str]:
    """Create the archive signing key (lazily) and publish it in the keyring."""
    key_file = store.private_keys_dir / f"{ARCHIVE_ROLE}.key.json"
    if not key_file.exists():
        store.save_key(ARCHIVE_ROLE)
    key = store.key(ARCHIVE_ROLE)
    ring = store.keyring()
    keys = ring.setdefault("keys", {})
    if keys.get(ARCHIVE_ROLE) != key["public_hex"]:
        keys[ARCHIVE_ROLE] = key["public_hex"]
        store.write_json(store.keyring_file, ring)
    return key


def _public(store: Store, name: str) -> str:
    return store.public_for(name)


def _sign(store: Store, doc: Dict[str, Any]) -> Dict[str, Any]:
    ensure_archive_identity(store)
    return sign_doc(doc, store.key(ARCHIVE_ROLE)["secret_hex"])


def _verify_archive(store: Store, doc: Dict[str, Any]) -> None:
    if not verify_doc(doc, _public(store, ARCHIVE_ROLE)):
        raise SimError("档案馆签名无效；该记录不是本馆外借席签出")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _norm_date(value: Optional[str], field: str = "日期") -> date:
    if value is None:
        return date.today()
    try:
        return datetime.fromisoformat(str(value)).date()
    except ValueError as exc:
        raise SimError(f"{field}格式无效（需 ISO 8601，如 2031-05-01）: {value}") from exc


def _validate_range(start: str, end: str) -> Tuple[date, date, str, str]:
    d0 = _norm_date(start, "valid_from")
    d1 = _norm_date(end, "valid_until")
    if d0 > d1:
        raise SimError("valid_from 不能晚于 valid_until")
    return d0, d1, d0.isoformat(), d1.isoformat()


def _in_range(at: date, start: str, end: str) -> bool:
    return _norm_date(start) <= at <= _norm_date(end)


def _resolve(store: Store, path: str | Path) -> Path:
    p = Path(path)
    if not p.is_absolute():
        p = store.root / p
    return p


def _load_proof(store: Store, proof_path: str | Path) -> Tuple[Dict[str, Any], Path]:
    path = _resolve(store, proof_path)
    if not path.exists():
        raise SimError(f"找不到同文/交接证明: {path}")
    proof = store.read_json(path)
    # Reuse the existing independent verifier; it also checks the keyring.
    try:
        engine.verify_saved_proof(store, path)
    except SimError as exc:
        raise SimError(f"证明独立核验失败，不能封存回放件: {exc}") from exc
    return proof, path


def _current_session(store: Store) -> Optional[Dict[str, Any]]:
    try:
        pointer = store.active_pointer()
    except SimError:
        return None
    if not pointer or not pointer.get("convention_valid"):
        return None
    try:
        return store.load_session(pointer["active_session_id"])
    except SimError:
        return None


def _read_signed(store: Store, path: Path, secret_name: str = ARCHIVE_ROLE) -> Dict[str, Any]:
    if not path.exists():
        raise SimError(f"缺少记录: {path}")
    doc = store.read_json(path)
    if not verify_doc(doc, _public(store, secret_name)):
        raise SimError(f"记录签名无效: {path.name}")
    return doc


# ---------------------------------------------------------------------------
# Retrieval register
# ---------------------------------------------------------------------------

def _load_register(store: Store) -> Dict[str, Any]:
    path = _register_path(store)
    if not path.exists():
        return {
            "schema": REGISTER_SCHEMA,
            "updated_at": now_iso(),
            "items": {},
        }
    doc = store.read_json(path)
    _verify_archive(store, doc)
    return doc


def _save_register(store: Store, register: Dict[str, Any]) -> Dict[str, Any]:
    register["updated_at"] = now_iso()
    signed = _sign(store, register)
    store.write_json(_register_path(store), signed)
    return signed


def _register_entry(
    store: Store,
    *,
    archive_no: str,
    package: Dict[str, Any],
    loan: Optional[Dict[str, Any]] = None,
    status: Optional[str] = None,
) -> None:
    """Maintain the borrowed public version so it stays identifiable while on loan."""
    register = _load_register(store)
    items = register.setdefault("items", {})
    entry = items.setdefault(archive_no, {})
    entry.update(
        {
            "archive_no": archive_no,
            "public_version": {
                "sequence": package["sequence"],
                "version": package["version"],
                "body_sha256": package["body_sha256"],
                "session_id": package["session_id"],
                "generation": package["generation"],
                "consent_id": package["consent_id"],
            },
            "package_digest": package["package_digest"],
        }
    )
    if loan is not None:
        entry.update(
            {
                "loan_id": loan["loan_id"],
                "subscriber": loan["subscriber"],
                "authorization_id": loan["authorization_id"],
                "stamp_id": loan["stamp_id"],
                "issued_at": loan["issued_at"],
                "due_at": loan["due_at"],
            }
        )
    if status is not None:
        entry["status"] = status
    _save_register(store, register)


# ---------------------------------------------------------------------------
# Provenance manifest (source desk): public fields only
# ---------------------------------------------------------------------------

def build_manifest(
    store: Store,
    proof_path: str | Path,
    sequence: str,
    version: int,
    archive_no: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a public-only manifest: per-segment version, historical scope, reissue scope."""
    proof, path = _load_proof(store, proof_path)
    if proof.get("sequence") != sequence or int(proof.get("version", -1)) != int(version):
        raise SimError(
            f"证明是 {proof.get('sequence')} v{proof.get('version')}，"
            f"与要登记的 {sequence} v{version} 不一致"
        )
    sess = proof["session"]
    active = _current_session(store)
    same_session = active is not None and sess["session_id"] == active["session_id"]
    same_consent = bool(active) and active.get("consent_id") == sess.get("consent_id")

    segment = {
        "sequence": proof["sequence"],
        "version": int(proof["version"]),
        "message_id": proof["message_id"],
        "body_sha256": proof["body_sha256"],
        "proof_type": proof["proof_type"],
        "proof_sha256": sha256_hex(path.read_bytes()),
        "proof_session_id": sess["session_id"],
        "proof_scene_id": sess["scene_id"],
        "proof_generation": sess.get("generation"),
        "proof_consent_id": sess.get("consent_id"),
        # Historical verification is always allowed for a valid proof.
        "historical_verification_allowed": True,
        # Re-issuing a NEW subscriber loan needs the current rebuilt session's consent.
        "current_reissue_allowed": bool(same_session and same_consent),
        "current_session_id": active["session_id"] if active else None,
    }
    if not same_session:
        segment["reissue_reason"] = (
            f"该段绑定旧会话 {sess['session_id']}；当前会话为 "
            f"{active['session_id'] if active else '（无有效会话）'}，"
            "旧场同文证明/旧场同意只能作历史核验，不能给新订户再签出"
        )
    elif not same_consent:
        segment["reissue_reason"] = "该段所在会话的同意记录与当前同意记录不一致"

    name = archive_no or proof["message_id"]
    manifest: Dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "archive_no": archive_no,
        "generated_at": now_iso(),
        "public_only": True,
        "excludes": ["值班备注/@duty", "新席屏幕全文", "私钥", "旧私注正文"],
        "segments": [segment],
        "note": (
            "清单只含公用字段：段号/版本/正文摘要、历史核验范围、当前可重发范围；"
            "不含任何值班备注或旧私注"
        ),
    }
    signed = _sign(store, manifest)
    out = _manifests_dir(store) / f"{name}.manifest.json"
    store.write_json(out, signed)
    signed["_path"] = str(out.relative_to(store.root))
    return signed


# ---------------------------------------------------------------------------
# Sealed packages
# ---------------------------------------------------------------------------

def _package_digest(pkg: Dict[str, Any]) -> str:
    subset = {k: pkg.get(k) for k in _DIGEST_FIELDS}
    return doc_hash(subset)


def load_package(store: Store, archive_no: str) -> Dict[str, Any]:
    path = _packages_dir(store) / f"{archive_no}.package.json"
    return _read_signed(store, path, "archive")


def seal_package(
    store: Store,
    proof_path: str | Path,
    archive_no: str,
    sequence: str,
    version: int,
    issue_kind: str = "auto",
) -> Dict[str, Any]:
    """Seal a read-only replay package at issue time.  Immutable per archive number."""
    proof, path = _load_proof(store, proof_path)
    if proof.get("sequence") != sequence or int(proof.get("version", -1)) != int(version):
        raise SimError("证明的段号/版本与封存请求不一致")
    body = proof["body_text"]
    if sha256_hex(body) != proof["body_sha256"]:
        raise SimError("证明正文摘要不一致，不能封存")

    sess = proof["session"]
    consent = sess["consent"]
    active = _current_session(store)
    is_current = active is not None and sess["session_id"] == active["session_id"]

    if issue_kind not in ("auto", "current", "historical"):
        raise SimError(f"未知封存类型: {issue_kind}")
    if issue_kind == "auto":
        issue_kind = "current" if is_current else "historical"
    if issue_kind == "current" and not is_current:
        raise SimError(
            "该证明不属于当前有效会话，不能以当期可外发类型封存；"
            "请标记为 historical，或先让导播在当前会话重送并两席确认"
        )

    pkg: Dict[str, Any] = {
        "schema": PACKAGE_SCHEMA,
        "archive_no": archive_no,
        "sealed_at": now_iso(),
        "issue_kind": issue_kind,
        "sequence": sequence,
        "version": int(version),
        "message_id": proof["message_id"],
        "body_sha256": proof["body_sha256"],
        # The only text a borrower may open: the audience-visible common body.
        "body_text": body,
        "cohort": "audience-common-body",
        "proof_type": proof["proof_type"],
        "source_proof_sha256": sha256_hex(path.read_bytes()),
        "session_id": sess["session_id"],
        "scene_id": sess["scene_id"],
        "generation": sess.get("generation"),
        "consent_id": sess.get("consent_id"),
        "consent_hash": sess.get("consent_hash") or doc_hash(consent),
        "consent_profile": consent.get("profile"),
        "consent_roster": sorted(consent.get("roster", [])),
        "consent_binding": {
            "consent_id": sess.get("consent_id"),
            "consent_hash": sess.get("consent_hash") or doc_hash(consent),
            "profile": consent.get("profile"),
            "supervisor": consent.get("supervisor"),
        },
        "session_binding": {
            "session_id": sess["session_id"],
            "scene_id": sess["scene_id"],
            "generation": sess.get("generation"),
        },
        # Duty notes are never packaged; mark explicitly and verify.
        "duty_note_included": False,
        "duty_note_sha256": None,
        "private_note_recoverable": False,
    }
    pkg["package_digest"] = _package_digest(pkg)

    out = _packages_dir(store) / f"{archive_no}.package.json"
    if out.exists():
        existing = _read_signed(store, out, "archive")
        if existing.get("package_digest") == pkg["package_digest"]:
            existing["_path"] = str(out.relative_to(store.root))
            return existing
        raise SimError(
            f"PACKAGE_IMMUTABLE: 档案号 {archive_no} 已封存另一版本；"
            "后续改词不能替换已给出的包（请另开新档案号）"
        )

    signed = _sign(store, pkg)
    store.write_json(out, signed)
    _register_entry(store, archive_no=archive_no, package=signed, status="sealed")
    engine.append_audit(
        store,
        ARCHIVE_ROLE,
        "replay-package-sealed",
        archive_no=archive_no,
        message_id=pkg["message_id"],
        body_sha256=pkg["body_sha256"],
        session_id=pkg["session_id"],
        consent_id=pkg["consent_id"],
        issue_kind=issue_kind,
        package_digest=pkg["package_digest"],
    )
    signed["_path"] = str(out.relative_to(store.root))
    return signed


def verify_package(
    store: Store,
    package_path: str | Path,
    keyring_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    path = _resolve(store, package_path)
    pkg = store.read_json(path)
    pub = (
        keyring_override["keys"][ARCHIVE_ROLE]
        if keyring_override is not None
        else _public(store, ARCHIVE_ROLE)
    )
    checks: List[Dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        if not ok:
            raise SimError(f"回放件校验失败 [{name}] {detail}")
        checks.append({"name": name, "ok": True, "detail": detail})

    check("archive-signature", verify_doc(pkg, pub))
    check("schema", pkg.get("schema") == PACKAGE_SCHEMA)
    check("immutable-digest", pkg.get("package_digest") == _package_digest(pkg))
    check("body-hash", sha256_hex(pkg.get("body_text", "")) == pkg.get("body_sha256"))
    check("no-duty-note", pkg.get("duty_note_included") is False)
    check("no-duty-note-hash", pkg.get("duty_note_sha256") is None)
    check("no-private-note", pkg.get("private_note_recoverable") is False)
    check("has-consent-binding", bool(pkg.get("consent_binding", {}).get("consent_id")))
    check("has-session-binding", bool(pkg.get("session_binding", {}).get("session_id")))
    return {
        "valid": True,
        "checks": checks,
        "archive_no": pkg.get("archive_no"),
        "package_digest": pkg.get("package_digest"),
        "body_sha256": pkg.get("body_sha256"),
        "session_id": pkg.get("session_id"),
        "consent_id": pkg.get("consent_id"),
        "conclusion": (
            "回放件签名、不可变摘要、正文摘要、无值班备注/私注字段均通过；"
            "但仅凭本件不能替新订户主张借阅授权，须核对当期会话同意与借章"
        ),
    }


# ---------------------------------------------------------------------------
# Borrowing stamps and authorizations ("which consent version?")
# ---------------------------------------------------------------------------

def issue_stamp(
    store: Store,
    subscriber: str,
    valid_from: str,
    valid_until: str,
    stamp_id: Optional[str] = None,
    scope: str = "audience-common-body",
) -> Dict[str, Any]:
    d0, d1, s0, s1 = _validate_range(valid_from, valid_until)
    stamp_id = stamp_id or f"STAMP-{subscriber}-{s0}"
    doc = {
        "schema": STAMP_SCHEMA,
        "stamp_id": stamp_id,
        "subscriber": subscriber,
        "scope": scope,
        "valid_from": s0,
        "valid_until": s1,
        "issued_at": now_iso(),
        "statement": "持此当前借章者方可按所绑定同意版本借阅公用正文；不含备注",
    }
    signed = _sign(store, doc)
    out = _stamps_dir(store) / f"{stamp_id}.stamp.json"
    store.write_json(out, signed)
    engine.append_audit(
        store, ARCHIVE_ROLE, "borrow-stamp-issued",
        stamp_id=stamp_id, subscriber=subscriber, valid_from=s0, valid_until=s1,
    )
    signed["_path"] = str(out.relative_to(store.root))
    return signed


def load_stamp(store: Store, stamp_id: str) -> Dict[str, Any]:
    return _read_signed(store, _stamps_dir(store) / f"{stamp_id}.stamp.json")


def issue_authorization(
    store: Store,
    subscriber: str,
    stamp_id: str,
    consent_path: str | Path,
    session_id: str,
    segments: List[Dict[str, Any]],
    valid_from: str,
    valid_until: str,
    authorization_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Bind one authorization to exactly one consent version + session generation."""
    stamp = load_stamp(store, stamp_id)
    if stamp["subscriber"] != subscriber:
        raise SimError("借用章不属于该订户")
    consent = store.read_json(_resolve(store, consent_path))
    if not verify_doc(consent, _public(store, "supervisor")):
        raise SimError("同意记录签名无效，不能据以签发借阅授权")
    session = store.load_session(session_id)
    if session["consent_id"] != consent["consent_id"]:
        raise SimError("授权的同意记录与会话不匹配")
    if session.get("consent_hash") != doc_hash(consent):
        raise SimError("授权的同意记录摘要与会话固定值不符")
    if session["scene_id"] != consent["scene_id"]:
        raise SimError("授权的场次不一致")

    d0, d1, s0, s1 = _validate_range(valid_from, valid_until)
    authorization_id = authorization_id or f"AUTH-{subscriber}-{session_id}"
    doc = {
        "schema": AUTH_SCHEMA,
        "authorization_id": authorization_id,
        "subscriber": subscriber,
        "stamp_id": stamp_id,
        # ---- the consent version this order is placed under ----
        "consent_id": consent["consent_id"],
        "consent_hash": doc_hash(consent),
        "consent_profile": consent["profile"],
        "consent_roster": sorted(consent.get("roster", [])),
        # ---- the session generation it was agreed under ----
        "session_id": session["session_id"],
        "scene_id": session["scene_id"],
        "generation": session.get("generation"),
        "allowed_segments": [
            {"sequence": s["sequence"], "version": int(s["version"])} for s in segments
        ],
        "valid_from": s0,
        "valid_until": s1,
        "issued_at": now_iso(),
    }
    signed = _sign(store, doc)
    out = _auth_dir(store) / f"{authorization_id}.auth.json"
    store.write_json(out, signed)
    engine.append_audit(
        store, ARCHIVE_ROLE, "borrow-authorization-issued",
        authorization_id=authorization_id, subscriber=subscriber,
        consent_id=consent["consent_id"], session_id=session["session_id"],
    )
    signed["_path"] = str(out.relative_to(store.root))
    return signed


def load_authorization(store: Store, authorization_id: str) -> Dict[str, Any]:
    return _read_signed(store, _auth_dir(store) / f"{authorization_id}.auth.json")


# ---------------------------------------------------------------------------
# Loans
# ---------------------------------------------------------------------------

def _suspend(
    store: Store,
    *,
    archive_no: str,
    subscriber: str,
    authorization_id: str,
    code: str,
    detail: str,
    remediation: str,
) -> Dict[str, Any]:
    """Record a suspended borrow.  No loan and no package are signed out."""
    suspension = {
        "schema": SUSPENSION_SCHEMA,
        "archive_no": archive_no,
        "subscriber": subscriber,
        "authorization_id": authorization_id,
        "reason_code": code,
        "detail": detail,
        "remediation": remediation,
        "package_signed_out": False,
        "status": "suspended",
        "at": now_iso(),
    }
    signed = _sign(store, suspension)
    name = f"{archive_no}-{subscriber}-{code}-{now_iso().replace(':', '')}.suspension.json"
    out = _suspensions_dir(store) / name
    store.write_json(out, signed)
    engine.append_audit(
        store, ARCHIVE_ROLE, "borrow-suspended",
        archive_no=archive_no, subscriber=subscriber,
        authorization_id=authorization_id, reason_code=code,
    )
    signed["_path"] = str(out.relative_to(store.root))
    return {"status": "suspended", "suspension": signed}


def request_loan(
    store: Store,
    archive_no: str,
    authorization_id: str,
    subscriber: str,
    at: Optional[str] = None,
    due: Optional[str] = None,
    loan_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Try to sign out a loan.  Returns status ``issued`` or ``suspended``."""
    at_d = _norm_date(at)
    pkg = load_package(store, archive_no)
    auth = load_authorization(store, authorization_id)
    stamp = load_stamp(store, auth["stamp_id"])

    if auth["subscriber"] != subscriber:
        raise SimError("授权书上的订户与请求人不符")

    def suspend(code: str, detail: str, remediation: str) -> Dict[str, Any]:
        return _suspend(
            store,
            archive_no=archive_no,
            subscriber=subscriber,
            authorization_id=authorization_id,
            code=code,
            detail=detail,
            remediation=remediation,
        )

    # 1) The borrower must hold a *current* borrowing stamp.
    if stamp["subscriber"] != subscriber:
        raise SimError("借用章不属于该订户")
    if not _in_range(at_d, stamp["valid_from"], stamp["valid_until"]):
        return suspend(
            "BORROWER_STAMP_STALE",
            f"订户 {subscriber} 无当前有效借用章（章有效期 {stamp['valid_from']}~"
            f"{stamp['valid_until']}，借阅日 {at_d.isoformat()}）",
            "只更换为持当前借章的人；不改动来源/同意绑定，且不签出回放包",
        )

    # 2) The segment must be named in the authorization.
    seg = {"sequence": pkg["sequence"], "version": int(pkg["version"])}
    if not any(
        s["sequence"] == seg["sequence"] and int(s["version"]) == seg["version"]
        for s in auth.get("allowed_segments", [])
    ):
        return suspend(
            "SEGMENT_NOT_IN_AUTHORIZATION",
            f"该授权未覆盖段 {seg['sequence']} v{seg['version']}",
            "补充该段的合法授权后重提；本次不签出",
        )

    # 3) The authorization's consent must be the package's consent.
    if auth["consent_id"] != pkg["consent_id"] or auth["session_id"] != pkg["session_id"]:
        return suspend(
            "AUTHORIZATION_CONSENT_MISMATCH",
            f"授权绑定同意 {auth['consent_id']}/会话 {auth['session_id']}，"
            f"回放件绑定 {pkg['consent_id']}/{pkg['session_id']}",
            "授权版本必须与回放件所携带的同意版本一致；本次不签出",
        )

    # 4) A NEW borrow must be under the CURRENT rebuilt session's consent, for a
    #    segment that session re-confirmed.  Old-scene consent may NOT lend.
    active = _current_session(store)
    if active is None:
        return suspend(
            "NO_CURRENT_SESSION",
            "当前没有有效重建会话，不能给新订户签出",
            "先按原接入程序重建会话并两席确认该段；本次不签出",
        )
    if pkg["session_id"] != active["session_id"]:
        return suspend(
            "SEGMENT_NOT_CONSENTED_IN_CURRENT_SESSION",
            f"回放件绑定旧会话 {pkg['session_id']}；当前会话为 {active['session_id']}。"
            "旧场同文证明仍可独立历史核验，但旧场同意不能给新订户借阅",
            "由导播在当前会话重送该段、两席确认并重新封存后再借；本次不签出",
        )
    if auth["consent_id"] != active.get("consent_id"):
        return suspend(
            "AUTHORIZATION_USES_STALE_CONSENT",
            f"授权同意为 {auth['consent_id']}，当前会话同意为 {active.get('consent_id')}",
            "换用当前会话同意重签授权；本次不签出",
        )

    if due is not None:
        _, _, due_iso, _ = _validate_range(
            _norm_date(due).isoformat(), auth["valid_until"]
        )
    else:
        due_iso = auth["valid_until"]

    loan_id = loan_id or f"LOAN-{archive_no}"
    loan: Dict[str, Any] = {
        "schema": LOAN_SCHEMA,
        "loan_id": loan_id,
        "archive_no": archive_no,
        "package_digest": pkg["package_digest"],
        "subscriber": subscriber,
        "authorization_id": authorization_id,
        "stamp_id": auth["stamp_id"],
        # the authorization version actually granted to this order:
        "consent_id": auth["consent_id"],
        "consent_hash": auth["consent_hash"],
        "session_id": auth["session_id"],
        "generation": auth.get("generation"),
        "public_version": {
            "sequence": pkg["sequence"],
            "version": pkg["version"],
            "body_sha256": pkg["body_sha256"],
        },
        "issued_at": at_d.isoformat(),
        "due_at": due_iso,
        "recalled_at": None,
        "status": "active",
        "rule": "被封存的公开版本在借用期内保持可识别；后续改词不能替换本包",
    }
    signed = _sign(store, loan)
    out = _loans_dir(store) / f"{archive_no}.loan.json"
    store.write_json(out, signed)
    _register_entry(
        store, archive_no=archive_no, package=pkg, loan=signed, status="on-loan"
    )
    engine.append_audit(
        store, ARCHIVE_ROLE, "replay-loan-issued",
        archive_no=archive_no, loan_id=loan_id, subscriber=subscriber,
        authorization_id=authorization_id, consent_id=auth["consent_id"],
        session_id=auth["session_id"], due_at=due_iso,
    )
    signed["_path"] = str(out.relative_to(store.root))
    return {"status": "issued", "loan": signed}


def load_loan(store: Store, archive_no: str) -> Dict[str, Any]:
    return _read_signed(store, _loans_dir(store) / f"{archive_no}.loan.json")


# ---------------------------------------------------------------------------
# Opening (readable, recallable local loan item) + offline during disconnect
# ---------------------------------------------------------------------------

def _record_open(
    store: Store,
    *,
    loan: Dict[str, Any],
    pkg: Dict[str, Any],
    subscriber: str,
    at_d: date,
    local_only: bool,
) -> Dict[str, Any]:
    event = {
        "schema": OPEN_SCHEMA,
        "archive_no": loan["archive_no"],
        "loan_id": loan["loan_id"],
        "subscriber": subscriber,
        "sequence": pkg["sequence"],
        "version": pkg["version"],
        "body_sha256": pkg["body_sha256"],
        "package_digest": pkg["package_digest"],
        "session_id": pkg["session_id"],
        "consent_id": pkg["consent_id"],
        "opened_at": at_d.isoformat(),
        "local_only": local_only,
        "archive_endpoint_contacted": not local_only,
        "duty_note_opened": False,
        "private_note_opened": False,
        "text": pkg["body_text"],
    }
    signed = _sign(store, event)
    path = _opens_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(signed, ensure_ascii=False, sort_keys=True) + "\n")
    return signed


def open_loan(
    store: Store,
    archive_no: str,
    subscriber: str,
    at: Optional[str] = None,
    *,
    local_only: bool = False,
    endpoint_available: bool = True,
) -> Dict[str, Any]:
    """Open the sealed body of an active loan.  Offline open is supported."""
    at_d = _norm_date(at)
    loan = load_loan(store, archive_no)
    if loan["subscriber"] != subscriber:
        raise SimError("该借件不属于此订户")
    if loan["status"] != "active":
        raise SimError(f"借件状态为 {loan['status']}，已收回/失效，不能打开")
    if at_d > _norm_date(loan["due_at"]):
        raise SimError("借件已到期，须先收回；到期后不能继续打开")

    pkg = load_package(store, archive_no)
    if pkg["package_digest"] != loan["package_digest"]:
        raise SimError("借件所指回放件摘要不符；包可能被替换")
    if not endpoint_available and not local_only:
        # Sealed snapshot service: local open is the contract.
        raise SimError(
            "馆端暂不可达；本服务按封存件离线照看，请以 --local-only 打开已验封存件"
        )

    event = _record_open(
        store, loan=loan, pkg=pkg, subscriber=subscriber, at_d=at_d, local_only=local_only
    )
    return {
        "status": "opened",
        "archive_no": archive_no,
        "body": pkg["body_text"],
        "body_sha256": pkg["body_sha256"],
        "session_id": pkg["session_id"],
        "consent_id": pkg["consent_id"],
        "package_digest": pkg["package_digest"],
        "local_only": local_only,
        "event": event,
    }


# ---------------------------------------------------------------------------
# Recall
# ---------------------------------------------------------------------------

def recall_loan(store: Store, archive_no: str, at: Optional[str] = None) -> Dict[str, Any]:
    at_d = _norm_date(at)
    loan = load_loan(store, archive_no)
    if loan["status"] != "active":
        return loan
    pkg = load_package(store, archive_no)
    updated = {k: v for k, v in loan.items() if k != "signature"}
    updated["status"] = "recalled"
    updated["recalled_at"] = at_d.isoformat()
    signed = _sign(store, updated)
    out = _loans_dir(store) / f"{archive_no}.loan.json"
    store.write_json(out, signed)
    _register_entry(store, archive_no=archive_no, package=pkg, status="recalled")
    engine.append_audit(
        store, ARCHIVE_ROLE, "replay-loan-recalled",
        archive_no=archive_no, loan_id=loan["loan_id"], at=at_d.isoformat(),
    )
    signed["_path"] = str(out.relative_to(store.root))
    return signed


def recall_due(store: Store, at: Optional[str] = None) -> Dict[str, Any]:
    at_d = _norm_date(at)
    recalled = []
    for path in sorted(_loans_dir(store).glob("*.loan.json")):
        loan = _read_signed(store, path)
        if loan["status"] == "active" and _norm_date(loan["due_at"]) <= at_d:
            recalled.append(recall_loan(store, loan["archive_no"], at))
    return {"at": at_d.isoformat(), "recalled": recalled}


# ---------------------------------------------------------------------------
# Comparison: prove the two orders did NOT get the same authorization version
# ---------------------------------------------------------------------------

def compare_orders(store: Store, archive_a: str, archive_b: str) -> Dict[str, Any]:
    pa = load_package(store, archive_a)
    pb = load_package(store, archive_b)
    la = _read_signed(store, _loans_dir(store) / f"{archive_a}.loan.json")
    lb = _read_signed(store, _loans_dir(store) / f"{archive_b}.loan.json")
    return {
        "archive_a": archive_a,
        "archive_b": archive_b,
        "same_content": pa["body_sha256"] == pb["body_sha256"],
        "body_sha256": pa["body_sha256"],
        "different_package": pa["package_digest"] != pb["package_digest"],
        "different_authorization_version": (
            la["consent_id"] != lb["consent_id"]
            or la["session_id"] != lb["session_id"]
            or la["authorization_id"] != lb["authorization_id"]
            or la["stamp_id"] != lb["stamp_id"]
        ),
        "bindings": {
            archive_a: {
                "consent_id": pa["consent_id"],
                "consent_hash": pa["consent_hash"],
                "session_id": pa["session_id"],
                "generation": pa["generation"],
                "authorization_id": la["authorization_id"],
                "stamp_id": la["stamp_id"],
                "subscriber": la["subscriber"],
                "package_digest": pa["package_digest"],
            },
            archive_b: {
                "consent_id": pb["consent_id"],
                "consent_hash": pb["consent_hash"],
                "session_id": pb["session_id"],
                "generation": pb["generation"],
                "authorization_id": lb["authorization_id"],
                "stamp_id": lb["stamp_id"],
                "subscriber": lb["subscriber"],
                "package_digest": pb["package_digest"],
            },
        },
        "credential": (
            "两单正文摘要相同，但各自封存件 package_digest、所绑 consent_id/session_id/"
            "generation 与签出借件中的 authorization_id/stamp_id 均不同；"
            "这些由本馆签名的绑定字段即证明两单拿到的不是同一版授权"
        ),
    }


# ---------------------------------------------------------------------------
# Read helpers for reporting
# ---------------------------------------------------------------------------

def who_opened(store: Store, at: Optional[str] = None) -> List[Dict[str, Any]]:
    path = _opens_path(store)
    if not path.exists():
        return []
    out = []
    day = _norm_date(at).isoformat() if at else None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if day and event.get("opened_at") != day:
            continue
        out.append(event)
    return out


def status(store: Store) -> Dict[str, Any]:
    register = _load_register(store)
    return {
        "register": register,
        "opens": who_opened(store),
    }
