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
            model=os.getenv("AGENT_MODEL", "anthropic:claude-sonnet-5-5"),
            profile_path=PROJECT_ROOT
            / os.getenv("OWNER_PROFILE_PATH", "data/examples/owner_profile.json"),
            runs_dir=PROJECT_ROOT / "runs",
            calendar_path=PROJECT_ROOT / os.getenv("CALENDAR_PATH", "data/calendar/events.json"),
        )
