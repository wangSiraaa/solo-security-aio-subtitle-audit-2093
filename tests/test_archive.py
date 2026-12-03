from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from subtitle_sim.cli import main
from subtitle_sim.common import Store

CONSENT_DIRECT = "trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json"


class ArchiveLoanTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "scene"
        self.rc("init", "--force")
        self.store = Store(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def rc(self, *args: str) -> int:
        return main([*args, "--root", str(self.root)])

    def rc_fail(self, *args: str) -> str:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = self.rc(*args)
        self.assertEqual(code, 2, f"expected policy failure for {args}; stderr={err.getvalue()}")
        return err.getvalue()

    def negotiate(self, consent: str = CONSENT_DIRECT) -> None:
        self.assertEqual(0, self.rc("negotiate", "--consent", str(self.root / consent)))

    def view_both(self, message: str, old_seat: str = "old-1") -> None:
        self.assertEqual(0, self.rc("new-viewer", "view", message))
        self.assertEqual(0, self.rc("old-viewer", "--seat", old_seat, "view", message))

    def proof_path(self, message: str, kind: str = "same-text") -> str:
        return str(self.root / "access/proofs" / f"{message}.{kind}.proof.json")

    def current_old_seat(self) -> str:
        session = self.store.load_session(self.session_id())
        return next(m["seat_id"] for m in session["roster"] if m["kind"] == "old")

    def build_segment(self, sequence: str, version: int, text: str, note=None) -> str:
        args = ["send", "--sequence", sequence, "--version", str(version), "--text", text]
        if note:
            args += ["--note", note]
        self.assertEqual(0, self.rc(*args))
        mid = f"MSG-{sequence}-v{version}"
        self.view_both(mid, old_seat=self.current_old_seat())
        self.assertEqual(0, self.rc("confirm-same-text", "--sequence", sequence, "--version", str(version)))
        return self.proof_path(mid)

    def seal(self, proof: str, archive_no: str, sequence: str, version: int, kind="auto") -> None:
        self.assertEqual(
            0,
            self.rc(
                "archive", "seal", "--proof", proof, "--archive-no", archive_no,
                "--sequence", sequence, "--version", str(version), "--kind", kind,
            ),
        )

    def consent_path(self, consent_id: str) -> str:
        return str(self.root / "trusted/consents" / f"{consent_id}.consent.json")

    def session_id(self) -> str:
        return self.store.active_pointer()["active_session_id"]

    # ------------------------------------------------------------------

    def test_sealed_package_is_public_only_and_immutable(self) -> None:
        self.negotiate()
        proof = self.build_segment("SUB-001", 1, "今晚联播准时开始。", note="场记备注：仅新席可见。")
        self.seal(proof, "ARC-001", "SUB-001", 1)

        pkg_path = self.root / "archive/packages/ARC-001.package.json"
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        self.assertEqual("今晚联播准时开始。", pkg["body_text"])
        self.assertFalse(pkg["duty_note_included"])
        self.assertIsNone(pkg["duty_note_sha256"])
        self.assertNotIn("场记备注", json.dumps(pkg, ensure_ascii=False))

        # verify-package passes and shows no duty-note/private note.
        self.assertEqual(0, self.rc("archive", "verify-package", str(pkg_path)))
        for f in (self.root / "archive").rglob("*"):
            if f.is_file():
                self.assertNotIn("仅新席可见", f.read_text(encoding="utf-8", errors="ignore"))

        # A new revision cannot replace the sealed archive number.
        self.assertEqual(0, self.rc("send", "--sequence", "SUB-001", "--version", "2", "--text", "改后新词。"))
        self.view_both("MSG-SUB-001-v2")
        self.assertEqual(0, self.rc("confirm-same-text", "--sequence", "SUB-001", "--version", "2"))
        err = self.rc_fail(
            "archive", "seal", "--proof", self.proof_path("MSG-SUB-001-v2"),
            "--archive-no", "ARC-001", "--sequence", "SUB-001", "--version", "2",
        )
        self.assertIn("PACKAGE_IMMUTABLE", err)
        # The original package text is unchanged.
        self.assertEqual("今晚联播准时开始。", json.loads(pkg_path.read_text(encoding="utf-8"))["body_text"])

    def test_old_scene_consent_cannot_authorize_new_subscriber_after_rebuild(self) -> None:
        self.negotiate()
        old_consent = self.consent_path("CONS-A-17-DIRECT-OLD1")
        old_proof = self.build_segment("SUB-001", 1, "旧场同文正文。")
        self.seal(old_proof, "ARC-001", "SUB-001", 1, kind="historical")
        old_session = self.session_id()

        # Rebuild session under a fresh current consent (the review seat broke).
        self.assertEqual(0, self.rc("suspend-session", "--reason", "审核席损坏，重建会话", "--replacement-seat", "old-2"))
        self.assertEqual(
            0,
            self.rc("issue-consent", "--profile", "direct-common-text/v1",
                    "--seats", "new-1,old-2", "--consent-id", "CONS-REBUILT"),
        )
        self.negotiate("trusted/consents/CONS-REBUILT.consent.json")
        new_session = self.session_id()
        self.assertNotEqual(old_session, new_session)

        # The old proof still verifies independently (historical scope).
        self.assertEqual(0, self.rc("verify-proof", old_proof))
        manifest_path = self.root / "archive/manifests/ARC-001.manifest.json"
        self.assertEqual(
            0,
            self.rc("archive", "manifest", "--proof", old_proof, "--sequence", "SUB-001",
                    "--version", "1", "--archive-no", "ARC-001"),
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertTrue(manifest["segments"][0]["historical_verification_allowed"])
        self.assertFalse(manifest["segments"][0]["current_reissue_allowed"])

        # New subscriber gets a current stamp and an authorization against the OLD consent.
        self.assertEqual(
            0,
            self.rc("archive", "issue-stamp", "--subscriber", "订户-乙",
                    "--valid-from", "2031-01-01", "--valid-until", "2031-12-31", "--stamp-id", "STAMP-B"),
        )
        self.assertEqual(
            0,
            self.rc("archive", "authorize", "--subscriber", "订户-乙", "--stamp", "STAMP-B",
                    "--consent", old_consent, "--session", old_session, "--segment", "SUB-001:1",
                    "--valid-from", "2031-01-01", "--valid-until", "2031-12-31",
                    "--authorization-id", "AUTH-B-OLD"),
        )

        # The borrow is suspended; no package is signed out (non-zero exit signals it).
        self.assertEqual(
            2,
            self.rc("archive", "request-loan", "--archive-no", "ARC-001",
                    "--authorization", "AUTH-B-OLD", "--subscriber", "订户-乙",
                    "--at", "2031-06-01", "--due", "2031-06-30"),
        )
        self.assertFalse((self.root / "archive/loans/ARC-001.loan.json").exists())
        sus = next((self.root / "archive/suspensions").glob("ARC-001-订户-乙-*.suspension.json"))
        doc = json.loads(sus.read_text(encoding="utf-8"))
        self.assertIn(doc["reason_code"], {
            "AUTHORIZATION_USES_STALE_CONSENT",
            "SEGMENT_NOT_CONSENTED_IN_CURRENT_SESSION",
        })
        self.assertFalse(doc["package_signed_out"])

    def test_two_identical_segments_two_orders_distinct_authorization(self) -> None:
        self.negotiate()
        current_consent = self.consent_path("CONS-A-17-DIRECT-OLD1")
        # Order 甲 seals and borrows under generation 1 while it is current.
        proof_a = self.build_segment("SUB-001", 1, "同一句公开正文。")
        self.seal(proof_a, "ARC-A", "SUB-001", 1, kind="current")
        sess_a = self.session_id()

        self.assertEqual(0, self.rc("archive", "issue-stamp", "--subscriber", "订户-甲",
                                    "--valid-from", "2031-01-01", "--valid-until", "2031-12-31", "--stamp-id", "STAMP-1"))
        self.assertEqual(0, self.rc("archive", "authorize", "--subscriber", "订户-甲", "--stamp", "STAMP-1",
                                    "--consent", current_consent, "--session", sess_a, "--segment", "SUB-001:1",
                                    "--valid-from", "2031-01-01", "--valid-until", "2031-12-31", "--authorization-id", "AUTH-1"))
        # ARC-A is already in its loan period.
        self.assertEqual(0, self.rc("archive", "request-loan", "--archive-no", "ARC-A",
                                    "--authorization", "AUTH-1", "--subscriber", "订户-甲",
                                    "--at", "2031-04-01", "--due", "2031-08-31"))
        self.assertEqual("active", json.loads(
            (self.root / "archive/loans/ARC-A.loan.json").read_text(encoding="utf-8"))["status"])

        # Rebuild: gen2 consent/session.
        self.assertEqual(0, self.rc("suspend-session", "--reason", "换场次重建", "--replacement-seat", "old-2"))
        self.assertEqual(0, self.rc("issue-consent", "--profile", "direct-common-text/v1",
                                    "--seats", "new-1,old-2", "--consent-id", "CONS-GEN2"))
        self.negotiate("trusted/consents/CONS-GEN2.consent.json")
        proof_b = self.build_segment("SUB-002", 1, "同一句公开正文。")
        self.seal(proof_b, "ARC-B", "SUB-002", 1, kind="current")
        sess_b = self.session_id()
        self.assertNotEqual(sess_a, sess_b)

        # 新学员加借, under the rebuilt generation's consent.
        self.assertEqual(0, self.rc("archive", "issue-stamp", "--subscriber", "订户-丙",
                                    "--valid-from", "2031-05-01", "--valid-until", "2031-12-31", "--stamp-id", "STAMP-2"))
        self.assertEqual(0, self.rc("archive", "authorize", "--subscriber", "订户-丙", "--stamp", "STAMP-2",
                                    "--consent", self.consent_path("CONS-GEN2"), "--session", sess_b, "--segment", "SUB-002:1",
                                    "--valid-from", "2031-05-01", "--valid-until", "2031-12-31", "--authorization-id", "AUTH-2"))
        self.assertEqual(0, self.rc("archive", "request-loan", "--archive-no", "ARC-B",
                                    "--authorization", "AUTH-2", "--subscriber", "订户-丙",
                                    "--at", "2031-06-01", "--due", "2031-06-30"))

        # Same content, identical body hash, but distinct package/authorization version.
        a = json.loads((self.root / "archive/packages/ARC-A.package.json").read_text(encoding="utf-8"))
        b = json.loads((self.root / "archive/packages/ARC-B.package.json").read_text(encoding="utf-8"))
        self.assertEqual(a["body_sha256"], b["body_sha256"])
        compare = self._compare("ARC-A", "ARC-B")
        self.assertTrue(compare["same_content"])
        self.assertTrue(compare["different_authorization_version"])
        self.assertTrue(compare["different_package"])

        # Despite same text, the two loans bind different consent/session/auth.
        bindings = compare["bindings"]
        self.assertNotEqual(bindings["ARC-A"]["consent_id"], bindings["ARC-B"]["consent_id"])
        self.assertNotEqual(bindings["ARC-A"]["session_id"], bindings["ARC-B"]["session_id"])
        self.assertNotEqual(bindings["ARC-A"]["authorization_id"], bindings["ARC-B"]["authorization_id"])

        # A mid-class disconnect: both open offline, recording who opened what.
        self.assertEqual(0, self.rc("archive", "open", "--archive-no", "ARC-A", "--subscriber", "订户-甲",
                                    "--at", "2031-06-01", "--local-only"))
        self.assertEqual(0, self.rc("archive", "open", "--archive-no", "ARC-B", "--subscriber", "订户-丙",
                                    "--at", "2031-06-01", "--local-only"))
        events = [json.loads(l) for l in (self.root / "archive/opens.jsonl").read_text(encoding="utf-8").splitlines() if l]
        self.assertEqual(2, len(events))
        opened = {(e["subscriber"], e["archive_no"]) for e in events}
        self.assertEqual({("订户-甲", "ARC-A"), ("订户-丙", "ARC-B")}, opened)
        # Each opened body belongs to its own package/session.
        ev_a = next(e for e in events if e["archive_no"] == "ARC-A")
        ev_b = next(e for e in events if e["archive_no"] == "ARC-B")
        self.assertEqual(sess_a, ev_a["session_id"])
        self.assertEqual(sess_b, ev_b["session_id"])

        # The loaned public version stays identifiable while on loan.
        reg = json.loads((self.root / "archive/retrieval-register.json").read_text(encoding="utf-8"))
        self.assertEqual("on-loan", reg["items"]["ARC-A"]["status"])
        self.assertEqual("on-loan", reg["items"]["ARC-B"]["status"])
        self.assertEqual(1, reg["items"]["ARC-A"]["public_version"]["version"])
        self.assertEqual(1, reg["items"]["ARC-B"]["public_version"]["version"])

    def _compare(self, a: str, b: str) -> dict:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(0, self.rc("archive", "compare", "--a", a, "--b", b))
        return json.loads(out.getvalue())

    def test_offline_open_keeps_public_version_and_recall(self) -> None:
        self.negotiate()
        proof = self.build_segment("SUB-001", 1, "离线照看的公开正文。")
        self.seal(proof, "ARC-001", "SUB-001", 1)
        self.assertEqual(0, self.rc("archive", "issue-stamp", "--subscriber", "订户-甲",
                                    "--valid-from", "2031-01-01", "--valid-until", "2031-12-31", "--stamp-id", "STAMP-1"))
        self.assertEqual(0, self.rc("archive", "authorize", "--subscriber", "订户-甲", "--stamp", "STAMP-1",
                                    "--consent", self.consent_path("CONS-A-17-DIRECT-OLD1"),
                                    "--session", self.session_id(), "--segment", "SUB-001:1",
                                    "--valid-from", "2031-01-01", "--valid-until", "2031-12-31", "--authorization-id", "AUTH-1"))
        self.assertEqual(0, self.rc("archive", "request-loan", "--archive-no", "ARC-001",
                                    "--authorization", "AUTH-1", "--subscriber", "订户-甲", "--at", "2031-05-01", "--due", "2031-05-31"))

        # Register keeps the loaned public version identifiable.
        reg = json.loads((self.root / "archive/retrieval-register.json").read_text(encoding="utf-8"))
        self.assertEqual("on-loan", reg["items"]["ARC-001"]["status"])
        self.assertEqual(1, reg["items"]["ARC-001"]["public_version"]["version"])

        # Offline open works and records exactly who opened which body.
        self.assertEqual(0, self.rc("archive", "open", "--archive-no", "ARC-001",
                                    "--subscriber", "订户-甲", "--at", "2031-05-10", "--local-only"))
        events = [json.loads(l) for l in (self.root / "archive/opens.jsonl").read_text(encoding="utf-8").splitlines() if l]
        self.assertEqual(1, len(events))
        self.assertEqual("订户-甲", events[0]["subscriber"])
        self.assertTrue(events[0]["local_only"])
        self.assertFalse(events[0]["duty_note_opened"])

        # Without local-only and with endpoint unreachable -> honest refusal.
        err = self.rc_fail("archive", "open", "--archive-no", "ARC-001",
                           "--subscriber", "订户-甲", "--at", "2031-05-11", "--endpoint-down")
        self.assertIn("馆端暂不可达", err)

        # After due date an open is refused until recalled.
        err = self.rc_fail("archive", "open", "--archive-no", "ARC-001",
                           "--subscriber", "订户-甲", "--at", "2031-06-05", "--local-only")
        self.assertIn("已到期", err)
        self.assertEqual(0, self.rc("archive", "recall", "--archive-no", "ARC-001", "--at", "2031-06-05"))
        reg = json.loads((self.root / "archive/retrieval-register.json").read_text(encoding="utf-8"))
        self.assertEqual("recalled", reg["items"]["ARC-001"]["status"])

    def test_no_current_stamp_restore_does_not_sign_out(self) -> None:
        self.negotiate()
        proof = self.build_segment("SUB-001", 1, "只有合法来源的正文。")
        self.seal(proof, "ARC-001", "SUB-001", 1)
        # Stamp valid only in the past relative to borrow date.
        self.assertEqual(0, self.rc("archive", "issue-stamp", "--subscriber", "订户-甲",
                                    "--valid-from", "2030-01-01", "--valid-until", "2030-12-31", "--stamp-id", "STAMP-PAST"))
        self.assertEqual(0, self.rc("archive", "authorize", "--subscriber", "订户-甲", "--stamp", "STAMP-PAST",
                                    "--consent", self.consent_path("CONS-A-17-DIRECT-OLD1"),
                                    "--session", self.session_id(), "--segment", "SUB-001:1",
                                    "--valid-from", "2030-01-01", "--valid-until", "2030-12-31", "--authorization-id", "AUTH-1"))
        self.assertEqual(2, self.rc("archive", "request-loan", "--archive-no", "ARC-001",
                                    "--authorization", "AUTH-1", "--subscriber", "订户-甲", "--at", "2031-06-01"))
        self.assertFalse((self.root / "archive/loans/ARC-001.loan.json").exists())
        sus = next((self.root / "archive/suspensions").glob("ARC-001-订户-甲-*.suspension.json"))
        doc = json.loads(sus.read_text(encoding="utf-8"))
        self.assertEqual("BORROWER_STAMP_STALE", doc["reason_code"])
        self.assertFalse(doc["package_signed_out"])


if __name__ == "__main__":
    unittest.main()
