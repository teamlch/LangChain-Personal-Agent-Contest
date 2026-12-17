"""사용자(식당 사장님) 프로필.

대회 최소 요구: 대상·목표·선호 1개 이상 정의.
평가(개인화 15점): 목표·선호·이력 중 하나를 바꾸면 행동이 달라져야 한다.
→ 모든 기능이 판단할 때 이 프로필을 참조해야 한다.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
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


MAX_OWNER_NOTES = 20  # 프롬프트에는 최근 것만 (오래된 말은 밀려난다)


def owner_notes_path() -> Path:
    """사장님이 거절·수정하며 직접 한 말을 두는 개인 파일 (git 에 안 올라감). 테스트는 OWNER_NOTES_PATH."""
    return PROJECT_ROOT / os.getenv("OWNER_NOTES_PATH", "data/private/owner_notes.json")


def load_owner_notes() -> list[dict[str, Any]]:
    path = owner_notes_path()
    if not path.exists():
        return []
    try:
        notes = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return []
    return [n for n in notes if isinstance(n, dict) and str(n.get("text", "")).strip()]


def _save_owner_notes(notes: list[dict[str, Any]]) -> None:
    path = owner_notes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(notes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def add_owner_note(text: str, about: str = "") -> dict[str, Any] | None:
    """사장님 말 1개를 기억한다. 같은 말은 한 번만, 최근 MAX_OWNER_NOTES 개만 남긴다."""
    text = " ".join(text.split())
    if not text:
        return None
    notes = load_owner_notes()
    same = next((n for n in notes if n.get("text") == text), None)
    notes = [n for n in notes if n is not same]
    note = {
        "id": same["id"] if same else uuid.uuid4().hex[:8],
        "at": datetime.now().isoformat(timespec="seconds"),
        "about": about.strip() or (same or {}).get("about", ""),
        "text": text,
    }
    _save_owner_notes((notes + [note])[-MAX_OWNER_NOTES:])
    return note


_DAY_WORKER = ("일용직", "단기 알바", "단기알바", "일당 알바")
_FORBID = ("부르지", "안 불", "안불", "쓰지 마", "쓰지마", "안 써", "안써", "금지", "부르면 안")


def owner_forbids_day_workers(notes: list[dict[str, Any]] | None = None) -> bool:
    """사장님 말(기억) 중 '일용직은 부르지 마' 같은 지침이 있으면 True.

    모델이 깜빡해도 코드(대타 후보·호출 후속 조치)가 지키도록 기능 3·매장 트윈이 함께 쓴다.
    """
    for n in load_owner_notes() if notes is None else notes:
        text = str(n.get("text", ""))
        if any(w in text for w in _DAY_WORKER) and any(w in text for w in _FORBID):
            return True
    return False


def remove_owner_note(note_id: str) -> bool:
    notes = load_owner_notes()
    kept = [n for n in notes if n.get("id") != note_id]
    if len(kept) == len(notes):
        return False
    _save_owner_notes(kept)
    return True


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
    # 사장님이 거절·수정하며 직접 한 말 (data/private/owner_notes.json). 공용 프로필 파일에는 저장하지 않는다.
    owner_notes: list[str] = Field(default_factory=list, exclude=True)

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
        profile.owner_notes = [_note_line(n) for n in load_owner_notes()]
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
            + (
                "\n- 사장님이 전에 직접 한 말 (판단할 때 꼭 따르고, 같은 걸 다시 묻지 않기):\n"
                + "\n".join(f"  - {n}" for n in self.owner_notes)
                if self.owner_notes
                else ""
            )
        )


def _note_line(note: dict[str, Any]) -> str:
    day = str(note.get("at", ""))[:10]
    about = f"[{note['about']}] " if note.get("about") else ""
    return f"{day} {about}{note['text']}".strip()
