"""환경 변수 기반 설정."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class Settings:
    model: str
    profile_path: Path
    runs_dir: Path
    calendar_path: Path

    @classmethod
    def load(cls) -> Settings:
        load_dotenv(PROJECT_ROOT / ".env")
        return cls(
            model=os.getenv("AGENT_MODEL", "openai:gpt-6-luna"),
            profile_path=PROJECT_ROOT
            / os.getenv("OWNER_PROFILE_PATH", "data/examples/owner_profile.json"),
            # 알림·받은편지함·실행 기록. 시연 스크립트는 사장님 화면과 섞이지 않게 따로 둔다
            runs_dir=PROJECT_ROOT / os.getenv("RUNS_DIR", "runs"),
            calendar_path=PROJECT_ROOT / os.getenv("CALENDAR_PATH", "data/calendar/events.json"),
        )
