"""Tests for the operations takeover workflow and its evidence gates."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from subtitle_sim import takeover
from subtitle_sim.cli import main as access_main
from subtitle_sim.common import SimError, Store
from subtitle_sim.takeover import TAIL_REMINDER
from subtitle_sim.viewer import DISPLAY_BODY_END, DISPLAY_BODY_START, normalize_readback_text


COURSE_ID = "CLS-A17-20261203-EVENING"
TRIAL_ID = "TRL-A17-001"
ARRANGEMENT_ID = "ARR-A17-20261203-EVENING-001"
PERMISSION_ID = "PERM-CHEN-OLD3"
OPERATOR = "OP-CHEN"
PREVIEW_ID = "PREVIEW-A17-1900"
RESERVATION_ID = "RSV-TRIAL-A17-001"

BODY = (
    "兼容试播合成公开正文：A-17 同一堂已售课程；"
    "请在两种字号和窄屏折行下核对替机实际读回。" + TAIL_REMINDER
)


def iso_future(minutes: int = 0, hours: int = 0) -> str:
    dt = datetime.now(timezone.utc) + timedelta(minutes=minutes, hours=hours)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


class TakeoverWorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "scene"
        self.store = Store(self.root)
        self.rc("init", "--force")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def rc(self, *args: str) -> int:
        return access_main([*args, "--root", str(self.root)])

    def ops(self, *args: str) -> int:
        return takeover.main([*args, "--root", str(self.root)])

    def ops_fail(self, *args: str) -> str:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = self.ops(*args)
        self.assertEqual(code, 2, f"expected takeover policy failure for {args}; stderr={err.getvalue()}")
        return err.getvalue()

    def json_file(self, rel: str) -> dict:
        return json.loads((self.root / rel).read_text(encoding="utf-8"))

    def build_verified_trial(self, trial_id: str = TRIAL_ID) -> dict:
        """Run the real access program + viewers and archive two font cases."""
        start = iso_future()
        trial_end = iso_future(minutes=20)
        preview_start = iso_future(minutes=5)
        preview_end = iso_future(minutes=35)
        course_start = iso_future(minutes=30)
        course_end = iso_future(hours=3)

        self.assertEqual(0, self.rc("negotiate", "--consent", str(self.root / "trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json")))

        self.assertEqual(0, self.ops(
            "register-course",
            "--course-id", COURSE_ID,
            "--slot-start", course_start,
            "--slot-end", course_end,
            "--audience-count", "36",
            "--required-tail", TAIL_REMINDER,
            "--backup-seat", "old-1",
            "--backup-deadline", trial_end,
        ))
        self.assertEqual(0, self.ops(
            "register-screen", "--screen-id", "SCREEN-AUX-01",
            "--label", "控制区可试播屏兼预览候选", "--eligible-for-preview",
        ))
        self.assertEqual(0, self.ops(
            "register-screen", "--screen-id", "SCREEN-PUB-02",
            "--label", "场前公开预览二号屏", "--audience-visible", "--eligible-for-preview",
        ))
        self.assertEqual(0, self.ops(
            "grant-tuning",
            "--permission-id", PERMISSION_ID,
            "--operator", OPERATOR, "--operator-name", "调机员-陈",
            "--seat", "old-3",
            "--valid-from", start, "--valid-until", course_end,
            "--scopes", "device-tuning,trial-screen-control,takeover-handover",
            "--course-id", COURSE_ID,
        ))
        self.assertEqual(0, self.ops(
            "reserve-screen", "--reservation-id", RESERVATION_ID,
            "--screen", "SCREEN-AUX-01", "--start", start, "--end", trial_end,
            "--trial-id", trial_id,
        ))
        self.assertEqual(0, self.ops(
            "schedule-preview", "--preview-id", PREVIEW_ID, "--course-id", COURSE_ID,
            "--start", preview_start, "--end", preview_end,
            "--requested-screen", "SCREEN-AUX-01",
            "--eligible-screens", "SCREEN-AUX-01,SCREEN-PUB-02",
        ))
        self.assertEqual(0, self.ops("check-preview", "--preview-id", PREVIEW_ID))
        self.assertEqual(0, self.ops(
            "start-trial", "--trial-id", trial_id, "--course-id", COURSE_ID,
            "--arrangement", "side-screen-pre-reserved",
            "--screen", "SCREEN-AUX-01", "--reservation-id", RESERVATION_ID,
            "--preview-id", PREVIEW_ID, "--replacement-seat", "old-3", "--baseline-seat", "old-1",
            "--window-start", start, "--window-end", trial_end,
        ))

        for seq, message, font, width, screen in (
            ("TRIAL-FONT-S", "MSG-TRIAL-FONT-S-v1", 18, 48, "SCREEN-AUX-01"),
            ("TRIAL-FONT-L", "MSG-TRIAL-FONT-L-v1", 32, 20, "SCREEN-AUX-01"),
        ):
            self.assertEqual(0, self.rc(
                "send", "--sequence", seq, "--version", "1",
                "--text", BODY, "--kind", "ordinary-subtitle", "--trial-seat", "old-3",
            ))
            self.assertEqual(0, self.rc("new-viewer", "view", message))
            self.assertEqual(0, self.rc("old-viewer", "--seat", "old-1", "view", message))
            self.assertEqual(0, self.rc(
                "old-viewer", "--seat", "old-3", "view", message,
                "--font-size", str(font), "--width", str(width), "--screen-id", screen,
            ))
            self.assertEqual(0, self.rc(
                "confirm-same-text", "--sequence", seq, "--version", "1"
            ))
            self.assertEqual(0, self.rc(
                "verify-proof", str(self.root / f"access/proofs/{message}.same-text.proof.json")
            ))

        self.assertEqual(0, self.ops(
            "add-trial-case", "--trial-id", trial_id, "--case-id", "FONT-S-18",
            "--message", "MSG-TRIAL-FONT-S-v1", "--font-size", "18", "--width", "48",
        ))
        self.assertEqual(0, self.ops(
            "add-trial-case", "--trial-id", trial_id, "--case-id", "FONT-L-32",
            "--message", "MSG-TRIAL-FONT-L-v1", "--font-size", "32", "--width", "20",
        ))
        verdict_code = self.ops("evaluate-trial", "--trial-id", trial_id)
        self.assertEqual(0, verdict_code)
        verdict = self.json_file(f"takeover/verdicts/VERDICT-{trial_id}.verdict.json")
        self.assertTrue(verdict["evidence_passed"], verdict["blocking_reasons"])

        # The narrow large-font screen block still contains the whole tail after
        # wrapping; the exact source line is also retained as evidence.
        screen = (self.root / "seats/old-3/screens/MSG-TRIAL-FONT-L-v1.screen.txt").read_text(encoding="utf-8")
        visible_block = screen.split(DISPLAY_BODY_START, 1)[1].split(DISPLAY_BODY_END, 1)[0]
        self.assertIn(TAIL_REMINDER, normalize_readback_text(visible_block))
        self.assertIn(TAIL_REMINDER, screen)

        preview = self.json_file(f"takeover/previews/{PREVIEW_ID}.json")
        self.assertEqual("SCREEN-PUB-02", preview["allocated_screen_id"])
        self.assertEqual("requested-screen-busy-allocated-alternate", preview["allocation_reason"])
        return {"verdict": verdict, "course_end": course_end}

    def test_two_font_evidence_permits_actual_takeover_and_queryable_arrangement(self) -> None:
        self.build_verified_trial()
        self.assertEqual(0, self.ops(
            "decide", "--trial-id", TRIAL_ID, "--decision", "enable",
            "--operator", OPERATOR, "--arrangement-id", ARRANGEMENT_ID,
            "--preview-id", PREVIEW_ID, "--reason", "两种字号全句和句尾证据通过",
        ))
        arrangement = self.json_file(f"takeover/arrangements/{ARRANGEMENT_ID}.arrangement.json")
        self.assertEqual("registered-enabled-awaiting-original-renegotiation", arrangement["status"])
        self.assertEqual(PERMISSION_ID, arrangement["permission_id"])

        # The original old-seat replacement rule is applied, not bypassed.
        self.assertEqual(0, self.rc(
            "suspend-session", "--reason", "试播通过，old-1 换为已验替机 old-3",
            "--replacement-seat", "old-3",
        ))
        self.assertEqual(0, self.rc(
            "issue-consent", "--profile", "direct-common-text/v1",
            "--seats", "new-1,old-3", "--consent-id", "CONS-A17-DIRECT-OLD3",
        ))
        self.assertEqual(0, self.rc(
            "negotiate", "--consent", str(self.root / "trusted/consents/CONS-A17-DIRECT-OLD3.consent.json")
        ))
        pointer = self.json_file("access/active-session.json")
        self.assertEqual("SES-A-17-002", pointer["active_session_id"])

        handoff_body = "课堂接管首句：已验替机 old-3 进入课程窗口。" + TAIL_REMINDER
        self.assertEqual(0, self.rc(
            "send", "--sequence", "CLASS-HANDOVER", "--version", "1",
            "--text", handoff_body, "--kind", "ordinary-subtitle",
        ))
        self.assertEqual(0, self.rc("new-viewer", "view", "MSG-CLASS-HANDOVER-v1"))
        self.assertEqual(0, self.rc(
            "old-viewer", "--seat", "old-3", "view", "MSG-CLASS-HANDOVER-v1",
            "--font-size", "32", "--width", "24", "--screen-id", "MAIN-A-17-OLD-POSITION",
        ))
        self.assertEqual(0, self.rc("confirm-same-text", "--sequence", "CLASS-HANDOVER", "--version", "1"))
        proof_path = self.root / "access/proofs/MSG-CLASS-HANDOVER-v1.same-text.proof.json"
        self.assertEqual(0, self.rc("verify-proof", str(proof_path)))

        self.assertEqual(0, self.ops(
            "activate-arrangement", "--arrangement-id", ARRANGEMENT_ID,
            "--session-id", "SES-A-17-002", "--message", "MSG-CLASS-HANDOVER-v1",
        ))
        activated = self.json_file(f"takeover/arrangements/{ARRANGEMENT_ID}.arrangement.json")
        self.assertEqual("audience-serving-verified", activated["status"])
        self.assertTrue(activated["audience_visibility"]["audience_can_see_verified_new_seat"])
        self.assertEqual(
            activated["audience_visibility"]["planned_from"],
            activated["audience_visibility"]["audience_visible_from"],
        )
        self.assertEqual(
            "ready-before-sold-slot", activated["audience_visibility"]["audience_phase"]
        )
        self.assertEqual("MSG-CLASS-HANDOVER-v1", activated["audience_visibility"]["first_verified_message_id"])

        # The pre-switch SES-A-17-001 proof and old-1 receipt still verify
        # independently under the original proof checker.
        old_proof = self.root / "access/proofs/MSG-TRIAL-FONT-L-v1.same-text.proof.json"
        self.assertEqual(0, self.rc("verify-proof", str(old_proof)))
        old_proof_doc = json.loads(old_proof.read_text(encoding="utf-8"))
        self.assertEqual("SES-A-17-001", old_proof_doc["session_id"])
        old1_receipt = old_proof_doc["receipts"]["old-1"]
        self.assertFalse(old1_receipt["note_endorsed"])

        report = takeover.render_arrangement_markdown(activated)
        self.assertIn(ARRANGEMENT_ID, report)
        self.assertIn("SCREEN-PUB-02", report)
        self.assertIn("SES-A-17-002", report)

        shown = takeover.find_arrangement(self.store, None, COURSE_ID)
        self.assertEqual(ARRANGEMENT_ID, shown["arrangement_id"])

    def test_short_readback_breaks_source_support_and_blocks_enable(self) -> None:
        self.build_verified_trial("TRL-SHORT-RB")
        self.assertEqual(0, self.ops(
            "submit-readback", "--trial-id", "TRL-SHORT-RB", "--case-id", "FONT-L-32",
            "--text", "只读到短一段，句尾没有回来。",
        ))

        code = self.ops("evaluate-trial", "--trial-id", "TRL-SHORT-RB")
        self.assertEqual(2, code)
        verdict = self.json_file("takeover/verdicts/VERDICT-TRL-SHORT-RB.verdict.json")
        self.assertFalse(verdict["evidence_passed"])
        joined = json.dumps(verdict["blocking_reasons"], ensure_ascii=False)
        self.assertIn("readback-covers-full-sentence", joined)
        self.assertIn("contract-tail-in-readback", joined)

        err = self.ops_fail(
            "decide", "--trial-id", "TRL-SHORT-RB", "--decision", "enable",
            "--operator", OPERATOR, "--arrangement-id", "ARR-SHORT-BLOCKED",
        )
        self.assertIn("TRIAL_EVIDENCE_INSUFFICIENT", err)
        self.assertFalse((self.root / "takeover/arrangements/ARR-SHORT-BLOCKED.arrangement.json").exists())

        # The accepted course still gets a queryable real outcome: retain old seat.
        self.assertEqual(0, self.ops(
            "decide", "--trial-id", "TRL-SHORT-RB", "--decision", "defer",
            "--operator", OPERATOR, "--mode", "retain-old",
            "--arrangement-id", "ARR-SHORT-RETAIN",
            "--reason", "替机读回只剩短段；源证不支持切换，承诺窗口内留用 old-1",
        ))
        deferred = self.json_file("takeover/arrangements/ARR-SHORT-RETAIN.arrangement.json")
        self.assertEqual("deferred-old-seat-retained", deferred["status"])
        self.assertEqual("old-1", deferred["backup_commitment"]["seat_id"])

    def test_full_readback_but_revoked_operator_permission_keeps_device_cert_closed(self) -> None:
        self.build_verified_trial("TRL-PERM-REVOKED")
        # The terminal displays the complete sentence once more through a fresh
        # real message/case; the archived trial above already has two fonts and
        # full readbacks. Revoke only the operational tuning grant.
        self.assertEqual(0, self.ops(
            "revoke-tuning", "--permission-id", PERMISSION_ID, "--operator", OPERATOR,
            "--reason", "值班档撤掉经办人的调机许可",
        ))

        # Device capability remains signed and scene-consistent.
        cap = self.store.load_capability("old-3")
        self.assertEqual("A-17", cap["scene_id"])
        self.assertTrue(cap["display"]["readable_new_font"])
        self.assertEqual(0, self.rc("show-capability", "--seat", "old-3"))
        self.assertIsNone(takeover.active_tuning_permission(self.store, OPERATOR, "old-3"))

        # Technical evidence remains valid, but operations cannot open the seat.
        verdict = takeover.evaluate_trial(self.store, "TRL-PERM-REVOKED")
        self.assertTrue(verdict["evidence_passed"])
        err = self.ops_fail(
            "decide", "--trial-id", "TRL-PERM-REVOKED", "--decision", "enable",
            "--operator", OPERATOR, "--arrangement-id", "ARR-PERM-BLOCKED",
            "--reason", "撤权后仍尝试接管",
        )
        self.assertIn("OPERATOR_NOT_AUTHORIZED", err)
        self.assertFalse((self.root / "takeover/arrangements/ARR-PERM-BLOCKED.arrangement.json").exists())

        # A different authorized operator cannot be invented from the device cert.
        self.assertIsNone(takeover.active_tuning_permission(self.store, "OP-OTHER", "old-3"))

    def test_duty_note_never_becomes_replacement_public_capability(self) -> None:
        self.rc("negotiate", "--consent", str(self.root / "trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json"))
        duty_note = "值班备注：仅当班调机人知道的内部复核口令 DUTY-ONLY-9F3A"
        public_body = "替机公开能力只含观众正文。" + TAIL_REMINDER
        self.assertEqual(0, self.rc(
            "send", "--sequence", "DUTY-CHECK", "--version", "1",
            "--text", public_body, "--note", duty_note, "--trial-seat", "old-3",
        ))
        self.assertEqual(0, self.rc(
            "old-viewer", "--seat", "old-3", "view", "MSG-DUTY-CHECK-v1", "--font-size", "24",
        ))
        old_screen = (self.root / "seats/old-3/screens/MSG-DUTY-CHECK-v1.screen.txt").read_text(encoding="utf-8")
        old_receipt = self.json_file("seats/old-3/receipts/MSG-DUTY-CHECK-v1.receipt.json")
        old_readback = self.json_file("seats/old-3/readbacks/MSG-DUTY-CHECK-v1.readback.json")
        self.assertIn(TAIL_REMINDER, old_screen)
        self.assertNotIn("DUTY-ONLY-9F3A", old_screen)
        self.assertNotIn("内部复核口令", old_screen)
        self.assertFalse(old_receipt["note_endorsed"])
        self.assertIsNone(old_receipt["displayed_note_sha256"])
        self.assertNotIn("DUTY-ONLY-9F3A", old_readback["readback_text"])

        self.assertEqual(0, self.rc("new-viewer", "view", "MSG-DUTY-CHECK-v1"))
        new_screen = (self.root / "seats/new-1/screens/MSG-DUTY-CHECK-v1.screen.txt").read_text(encoding="utf-8")
        self.assertIn(duty_note, new_screen)

    def test_preview_is_blocked_when_no_alternative_screen(self) -> None:
        self.rc("negotiate", "--consent", str(self.root / "trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json"))
        start = iso_future()
        end = iso_future(minutes=30)
        self.assertEqual(0, self.ops(
            "register-course", "--course-id", "CLS-ONLY-SCREEN",
            "--slot-start", iso_future(minutes=60), "--slot-end", iso_future(hours=2),
            "--backup-deadline", end,
        ))
        self.assertEqual(0, self.ops(
            "register-screen", "--screen-id", "SCREEN-ONLY",
            "--label", "唯一共用屏", "--eligible-for-preview",
        ))
        self.assertEqual(0, self.ops(
            "reserve-screen", "--reservation-id", "RSV-ONLY", "--screen", "SCREEN-ONLY",
            "--start", start, "--end", end, "--trial-id", "TRL-ONLY",
        ))
        err = self.ops_fail(
            "schedule-preview", "--preview-id", "PREVIEW-ONLY",
            "--start", start, "--end", end,
            "--requested-screen", "SCREEN-ONLY", "--eligible-screens", "SCREEN-ONLY",
        )
        self.assertIn("PREVIEW_SCREEN_BLOCKED", err)
        blocked = self.json_file("takeover/previews/PREVIEW-ONLY.json")
        self.assertEqual("blocked", blocked["status"])


if __name__ == "__main__":
    unittest.main()
