"""사용자(식당 사장님) 프로필.

대회 최소 요구: 대상·목표·선호 1개 이상 정의.
평가(개인화 15점): 목표·선호·이력 중 하나를 바꾸면 행동이 달라져야 한다.
→ 모든 기능이 판단할 때 이 프로필을 참조해야 한다.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from restaurant_agent.core.config import PROJECT_ROOT
from restaurant_agent.core.location import StoreLocation, resolve_location

LocationSource = Literal["env", "local", "profile"]


def local_location_path() -> Path:
    """화면·CLI 에서 바꾼 매장 위치를 두는 개인 파일 (git 에 안 올라감).

    공용 예제 프로필(data/examples/...)을 고치지 않으려고 따로 둔다. 테스트는 STORE_LOCATION_PATH 로 바꾼다.
    """
    return PROJECT_ROOT / os.getenv("STORE_LOCATION_PATH", "data/private/store_location.json")


def save_local_location(address: str, venues: list[str] | None = None) -> Path:
    path = local_location_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"address": address, "nearby_venues": list(venues or [])}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def clear_local_location() -> bool:
    path = local_location_path()
    if path.exists():
        path.unlink()
        return True
    return False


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
    location_source: LocationSource = Field("profile", exclude=True)

    @classmethod
    def load(cls, path: Path) -> OwnerProfile:
        """프로필 JSON 을 읽고 매장 위치를 덮어쓴다. 우선순위: .env STORE_REGION > 로컬 위치 파일 > 프로필."""
        profile = cls.model_validate(json.loads(path.read_text(encoding="utf-8")))
        local = local_location_path()
        if local.exists():
            data = json.loads(local.read_text(encoding="utf-8"))
            if str(data.get("address", "")).strip():
                profile.set_location(data["address"], data.get("nearby_venues") or [])
                profile.location_source = "local"
        override = os.getenv("STORE_REGION", "").strip()
        if override:
            profile.set_location(override)
            profile.location_source = "env"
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
