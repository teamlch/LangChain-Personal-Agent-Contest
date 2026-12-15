"""사장님께 가는 알림: 한 줄 키워드 + 눌러서 펼치는 상세.

휴대폰 푸시처럼 알림 목록에는 키워드 한 줄(headline)만 보이고,
누르면(터미널에서는 `d`) 상세 내용(detail)이 펼쳐진다.

- 승인 요청: 기능이 `Feature.notifiers` 에 도구별 알림 생성 함수를 등록한다.
  등록하지 않은 도구는 `default_notification` 으로 만든다.
- 최종 보고: 오케스트레이터가 첫 줄을 `[제목] 키워드 · 키워드` 로 쓰고, `from_text` 로 나눈다.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

MAX_KEYWORDS = 5
_HEADLINE = re.compile(r"^\s*\[([^\]\n]{1,30})\]\s*(.*)$")


@dataclass
class Notification:
    title: str
    """알림 종류 (예: 발주 수정 요청, 이벤트 알림)."""

    keywords: list[str] = field(default_factory=list)
    """한눈에 볼 핵심어 3~5개 (거래처, 품목·수량 변화, 위험, 금액 등)."""

    detail: str = ""
    """눌렀을 때 펼쳐지는 상세 내용."""

    def headline(self) -> str:
        words = [w for w in (_one_line(k) for k in self.keywords) if w][:MAX_KEYWORDS]
        title = _one_line(self.title) or "알림"
        return f"[{title}] " + " · ".join(words) if words else f"[{title}]"

    def to_dict(self) -> dict[str, Any]:
        return {"headline": self.headline(), **asdict(self)}


def _one_line(text: Any) -> str:
    """알림 한 줄에 들어갈 글: 줄바꿈·연속 공백을 한 칸으로."""
    return " ".join(str(text or "").split())


def from_text(text: str, default_title: str = "알림") -> Notification:
    """`[제목] 키워드 · 키워드` 로 시작하는 보고를 알림으로 나눈다.

    첫 줄이 그 형식이 아니면 첫 줄을 키워드 하나로 보고, 전체를 상세로 둔다.
    """
    text = (text or "").strip()
    first, _, rest = text.partition("\n")
    # 모델이 첫 줄을 **굵게** 나 # 제목으로 감싸도 알아본다
    m = _HEADLINE.match(first.strip().strip("*#_ ").strip())
    if m:
        # '·' 와 '|' 로만 나눈다 ('/' 는 12/16 같은 날짜·분수에 쓰인다)
        keywords = [k.strip() for k in re.split(r"\s*[·|]\s*", m.group(2)) if k.strip()]
        return Notification(m.group(1).strip(), keywords, rest.strip())
    short = first if len(first) <= 40 else first[:39] + "…"
    return Notification(default_title, [short] if short else [], text)


def default_notification(tool_name: str, args: dict[str, Any]) -> Notification:
    """알림 함수가 없는 승인 도구용: 짧은 값들을 키워드로, 인자 전체를 상세로."""
    keywords = [tool_name]
    for value in args.values():
        if isinstance(value, (str, int, float)) and 0 < len(str(value)) <= 20:
            keywords.append(str(value))
    detail = json.dumps(args, ensure_ascii=False, indent=2, default=str)
    return Notification("승인 요청", keywords, detail)


def message_text(content: Any) -> str:
    """AIMessage.content 를 글자만 뽑는다 (thinking 블록·서명 등은 버림)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return str(content)
