"""사용자(식당 사장님) 프로필.

대회 최소 요구: 대상·목표·선호 1개 이상 정의.
평가(개인화 15점): 목표·선호·이력 중 하나를 바꾸면 행동이 달라져야 한다.
→ 모든 기능이 판단할 때 이 프로필을 참조해야 한다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class OwnerProfile(BaseModel):
    owner_name: str
    restaurant_name: str
    cuisine: str = Field(description="업종 (예: 치킨, 한식 백반)")
    region: str = Field(description="매장 위치 (이벤트 탐색 범위에 사용)")
    goal: str = Field(description="사장님이 이번 달 가장 원하는 것")
    preferences: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "판단 기준이 되는 선호/제약 (예: 재고 폐기 최소화, 알림 받는 시간, "
            "channel_mix 배달/내방 매출 비중, nearby_venues 주변 경기장·공연장)"
        ),
    )
    signature_menu: list[str] = Field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> OwnerProfile:
        return cls.model_validate(json.loads(path.read_text(encoding="utf-8")))

    def to_prompt(self) -> str:
        prefs = "\n".join(f"  - {k}: {v}" for k, v in self.preferences.items()) or "  - (없음)"
        menu = ", ".join(self.signature_menu) or "(미등록)"
        return (
            f"- 사장님: {self.owner_name}\n"
            f"- 매장: {self.restaurant_name} ({self.cuisine}, {self.region})\n"
            f"- 대표 메뉴: {menu}\n"
            f"- 목표: {self.goal}\n"
            f"- 선호/제약:\n{prefs}"
        )
