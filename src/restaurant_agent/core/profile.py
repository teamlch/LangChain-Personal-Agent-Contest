"""사용자(식당 사장님) 프로필.

대회 최소 요구: 대상·목표·선호 1개 이상 정의.
평가(개인화 15점): 목표·선호·이력 중 하나를 바꾸면 행동이 달라져야 한다.
→ 모든 기능이 판단할 때 이 프로필을 참조해야 한다.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from restaurant_agent.core.location import StoreLocation, resolve_location


class OwnerProfile(BaseModel):
    owner_name: str
    restaurant_name: str
    cuisine: str = Field(description="업종 (예: 치킨, 한식 백반)")
    region: str = Field(
        description="매장 주소 '시 구 동' (예: 서울 마포구 상암동). 가상 매장이면 시연할 위치"
    )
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
        """프로필 JSON 을 읽는다. .env 의 STORE_REGION 이 있으면 매장 위치만 그 값으로 바꾼다."""
        profile = cls.model_validate(json.loads(path.read_text(encoding="utf-8")))
        override = os.getenv("STORE_REGION", "").strip()
        if override:
            profile.region = override
            profile.preferences = {**profile.preferences, "nearby_venues": []}
        return profile

    def location(self) -> StoreLocation:
        """시·구·동 + 주변 행사장 (프로필에 적은 것 + 같은 구의 내장 행사장 목록)."""
        return resolve_location(self.region, self.preferences.get("nearby_venues") or [])

    def set_location(self, address: str, venues: list[str] | None = None) -> StoreLocation:
        """매장 위치를 바꾼다. 이전 위치 기준으로 적어둔 주변 행사장은 버린다."""
        self.region = address
        self.preferences = {**self.preferences, "nearby_venues": list(venues or [])}
        return self.location()

    def save(self, path: Path) -> None:
        path.write_text(
            json.dumps(self.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def to_prompt(self) -> str:
        prefs = "\n".join(f"  - {k}: {v}" for k, v in self.preferences.items()) or "  - (없음)"
        menu = ", ".join(self.signature_menu) or "(미등록)"
        loc = self.location()
        venues = ", ".join(loc.nearby_venues) or "(없음)"
        return (
            f"- 사장님: {self.owner_name}\n"
            f"- 매장: {self.restaurant_name} ({self.cuisine}, {self.region})\n"
            f"- 주변 행사장(현장 효과): {venues}\n"
            f"- 대표 메뉴: {menu}\n"
            f"- 목표: {self.goal}\n"
            f"- 선호/제약:\n{prefs}"
        )
