"""Local text viewers for new and old subtitle seats."""
from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

from .common import SimError, Store, now_iso, parse_message, sha256_hex, sign_doc, verify_doc


class Viewer:
    def __init__(
        self,
        store: Store,
        seat_id: str,
        font_size: Optional[int] = None,
        display_width: Optional[int] = None,
    ):
        self.store = store
        self.seat_id = seat_id
        self.capability = store.load_capability(seat_id)
        if self.capability["seat_id"] != seat_id:
            raise SimError("能力声明中的席号与 --seat 不一致")
        self.kind = self.capability["kind"]
        self.font_size = font_size
        self.display_width = display_width

    def list_messages(self) -> List[Path]:
        inbox = self.store.seat_inbox(self.seat_id)
        return sorted(inbox.glob("*.msg"))

    def _resolve_message_file(self, message: str) -> Path:
        inbox = self.store.seat_inbox(self.seat_id)
        candidates = [
            inbox / message,
            inbox / f"{message}.msg",
        ]
        for p in candidates:
            if p.exists():
                return p
        matches = sorted(inbox.glob(f"*{message}*.msg"))
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise SimError(f"{self.seat_id} 信箱中没有消息 {message}")
        raise SimError(f"消息标识 {message} 不唯一: {[p.name for p in matches]}")

    def view(
        self,
        message: str,
        font_size: Optional[int] = None,
        display_width: Optional[int] = None,
        screen_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        path = self._resolve_message_file(message)
        raw = path.read_text(encoding="utf-8")
        parsed = parse_message(raw)
        headers = parsed["headers"]
        body = parsed["body"]
        note = parsed.get("note")
        effective_font = font_size if font_size is not None else self.font_size
        effective_width = display_width if display_width is not None else self.display_width

        if self.kind == "old":
            screen = self._render_old(
                headers, body, note, path.name, effective_font, effective_width, screen_id
            )
            receipt_type = "old-received/v1"
        else:
            screen = self._render_new(
                headers, body, note, path.name, effective_font, effective_width, screen_id
            )
            receipt_type = "new-view-report/v1"

        screen_path = self.store.seat_screens(self.seat_id) / path.name.replace(".msg", ".screen.txt")
        self.store.write_text(screen_path, screen)
        screen_text = screen_path.read_text(encoding="utf-8")

        receipt: Dict[str, Any] = {
            "schema": "subtitle-sim/receipt/v1",
            "receipt_type": receipt_type,
            "seat_id": self.seat_id,
            "kind": self.kind,
            "scene_id": headers.get("Scene"),
            "session_id": headers.get("Session"),
            "profile": headers.get("Profile"),
            "message_id": headers.get("Message-Id"),
            "sequence": headers.get("Sequence"),
            "envelope_version": _maybe_int(headers.get("Version")),
            "screen_file": str(screen_path.relative_to(self.store.root)),
            "screen_sha256": sha256_hex(screen_text),
            "displayed_body_sha256": sha256_hex(body),
            "display_screen_id": screen_id,
            "render_font_size_px": effective_font,
            "render_display_width_cols": effective_width,
            "viewed_at": now_iso(),
        }

        if self.kind == "new":
            receipt.update(
                {
                    "status": "actually-displayed-and-version-reported",
                    "viewed_version": _maybe_int(headers.get("Version")),
                    "can_report_view_version": True,
                    "displayed_note_sha256": sha256_hex(note) if note else None,
                    "duty_note_displayed": bool(note),
                }
            )
        else:
            # Deliberately narrow claim: the old terminal knows 正文 and 已收.
            receipt.update(
                {
                    "status": "正文已显示_已收",
                    "ack": "已收",
                    "can_report_view_version": False,
                    "viewed_version": None,
                    "displayed_note_sha256": None,
                    "note_endorsed": False,
                    "note_visible_on_terminal": False,
                }
            )

        signed = sign_doc(receipt, self.store.key(self.seat_id)["secret_hex"])
        receipt_path = self.store.seat_receipts(self.seat_id) / f"{receipt['message_id']}.receipt.json"
        self.store.write_json(receipt_path, signed)

        # The readback is the terminal's signed report of what it actually
        # rendered.  It is separate from the access-program source hash and
        # from the human-readable screen artifact.
        readback: Dict[str, Any] = {
            "schema": "subtitle-sim/device-screen-readback/v1",
            "readback_type": "terminal-render-readback",
            "seat_id": self.seat_id,
            "message_id": receipt["message_id"],
            "screen_file": receipt["screen_file"],
            "screen_sha256": receipt["screen_sha256"],
            "display_screen_id": screen_id,
            "font_size_px": effective_font,
            "display_width_cols": effective_width,
            "readback_text": body,
            "readback_sha256": sha256_hex(body),
            "read_at": now_iso(),
        }
        signed_readback = sign_doc(readback, self.store.key(self.seat_id)["secret_hex"])
        readback_path = self.store.seat_readbacks(self.seat_id) / f"{receipt['message_id']}.readback.json"
        self.store.write_json(readback_path, signed_readback)

        state_path = self.store.seat_state(self.seat_id) / "viewed.json"
        state = self.store.read_json(state_path) if state_path.exists() else {"schema": "subtitle-sim/view-state/v1", "seat_id": self.seat_id, "latest_by_sequence": {}}
        latest = state.setdefault("latest_by_sequence", {})
        seq = receipt.get("sequence") or receipt["message_id"]
        prev = latest.get(seq)
        latest[seq] = {
            "message_id": receipt["message_id"],
            "envelope_version": receipt["envelope_version"],
            "viewed_version": receipt["viewed_version"],
            "body_sha256": receipt["displayed_body_sha256"],
            "viewed_at": receipt["viewed_at"],
            "previous": prev,
        }
        self.store.write_json(state_path, state)
        return {
            "screen": screen_text,
            "screen_path": screen_path,
            "receipt": signed,
            "receipt_path": receipt_path,
            "readback_path": readback_path,
        }

    def _common_header(self, headers: Dict[str, str], title: str) -> List[str]:
        return [
            "=" * 72,
            title,
            f"席号: {self.seat_id}    场次: {headers.get('Scene', '?')}",
            f"会话约定: {headers.get('Session', '?')} / {headers.get('Profile', '?')}",
            f"消息: {headers.get('Message-Id', '?')}    期号: {headers.get('Sequence', '?')}    封装版本: {headers.get('Version', '?')}",
            "-" * 72,
        ]

    def _render_new(
        self,
        headers: Dict[str, str],
        body: str,
        note: Optional[str],
        filename: str,
        font_size: Optional[int] = None,
        width: Optional[int] = None,
        screen_id: Optional[str] = None,
    ) -> str:
        lines = self._common_header(headers, f"新席收看器（可显示场记备注/回报版本） {filename}")
        lines += _display_setting_lines(font_size, width, screen_id)
        lines += [
            "【观众可见稿 · 进入联播字幕归宿】",
            *_wrap_display_body(body, width),
            "-" * 72,
            "【完整送稿正文留证（折行不得删改句尾）】",
            body,
            "-" * 72,
            "【当班场记备注 · 仅供当班人，不进观众可见稿】",
            note if note else "（本条无场记备注）",
            "-" * 72,
            f"实际显示正文 SHA256: {sha256_hex(body)}",
            f"实际回报看过版本: v{headers.get('Version', '?')}",
            "新席回单: 已显示，并签名回报实际版本",
            "=" * 72,
        ]
        return "\n".join(lines)

    def _render_old(
        self,
        headers: Dict[str, str],
        body: str,
        note: Optional[str],
        filename: str,
        font_size: Optional[int] = None,
        width: Optional[int] = None,
        screen_id: Optional[str] = None,
    ) -> str:
        lines = self._common_header(headers, f"旧席收看器（只解释正文与已收） {filename}")
        lines += _display_setting_lines(font_size, width, screen_id)
        lines += [
            "【正文 / 旧席可显示稿】",
            DISPLAY_BODY_START,
            *_wrap_display_body(body, width),
            DISPLAY_BODY_END,
            "-" * 72,
            "【完整送稿正文留证（窄屏折行也必须保留合约句尾）】",
            body,
            "-" * 72,
        ]
        if note is not None:
            # Defensive: normal direct routing strips NOTE before delivery.
            lines.append("[旧席忽略无法解释的场记备注字段；不会在回单中背书]")
        else:
            lines.append("[未收到/不解释场记备注；备注保留在新席与值班审计归宿]")
        lines += [
            f"已收。正文 SHA256: {sha256_hex(body)}",
            "旧席回单仅证明正文显示与“已收”，不报告新版本、不背书备注。",
            "=" * 72,
        ]
        return "\n".join(lines)

    def latest_state(self) -> Dict[str, Any]:
        path = self.store.seat_state(self.seat_id) / "viewed.json"
        if not path.exists():
            return {"seat_id": self.seat_id, "latest_by_sequence": {}}
        return self.store.read_json(path)


DISPLAY_BODY_START = "<<<DISPLAY-BODY-START>>>"
DISPLAY_BODY_END = "<<<DISPLAY-BODY-END>>>"


def _display_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def wrap_display_text(text: str, width: Optional[int]) -> List[str]:
    """Wrap for a simulated narrow terminal without dropping any characters."""
    if not width or width <= 0:
        return text.splitlines() or [text]
    wrapped: List[str] = []
    for paragraph in text.split("\n"):
        current = ""
        current_width = 0
        for ch in paragraph:
            ch_width = _display_width(ch)
            if current and current_width + ch_width > width:
                wrapped.append(current)
                current = ch
                current_width = ch_width
            else:
                current += ch
                current_width += ch_width
        wrapped.append(current)
    return wrapped


def _wrap_display_body(body: str, width: Optional[int]) -> List[str]:
    return wrap_display_text(body, width)


def _display_setting_lines(
    font_size: Optional[int], width: Optional[int], screen_id: Optional[str]
) -> List[str]:
    if font_size is None and width is None and screen_id is None:
        return []
    return [
        "显示设置: "
        f"字号={font_size if font_size is not None else '终端默认'}px / "
        f"宽度={width if width is not None else '自适应'}列 / "
        f"屏位={screen_id or '本机显示位'}"
    ]


def normalize_readback_text(text: str) -> str:
    return "".join(text.split())


def _maybe_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
