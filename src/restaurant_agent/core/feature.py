"""기능 모듈 인터페이스와 자동 등록.

각 기능은 `restaurant_agent/features/<이름>/__init__.py` 에서 `FEATURE` 객체 하나를 노출한다.
메인 에이전트는 features 패키지를 자동으로 훑어서 등록하므로,
기능을 추가/병합할 때 공통 파일을 고칠 필요가 없다 (브랜치 간 충돌 최소화).
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from deepagents import SubAgent
from langchain_core.tools import BaseTool

from restaurant_agent.core.notify import Notification
from restaurant_agent.core.profile import OwnerProfile


@dataclass(frozen=True)
class Followup:
    """실행이 끝난 뒤 코드가 확인해서 사장님 승인을 받는 후속 조치 (예: 새 일정 알림).

    모델이 깜빡하거나 망설여도 꼭 해야 하는 일은 여기로 보장한다. 승인 요청은 실행 중 승인과 같은
    모양({name, args, description})으로 CLI·화면에 뜨고, 승인되면 execute() 를 부른다.
    같은 실행에서 사장님이 같은 이름의 도구를 이미 거절했으면 다시 묻지 않는다.

    fallback: 사장님이 이 후속 조치를 거절했을 때 대신 물을 후속 조치를 만든다 (없으면 그냥 끝).
    예: 일용직 호출을 거절하면 놓칠 매출은 그대로이므로 '줄인 발주서'를 이어서 묻는다.
    실행 중 모델이 올린 같은 이름의 도구를 거절한 경우에도 이 대안으로 바꿔 묻는다.
    """

    name: str
    args: dict[str, Any]
    description: str
    execute: Callable[[], Any]
    fallback: Callable[[], list[Followup]] | None = None

    def request(self) -> dict[str, Any]:
        return {"name": self.name, "args": self.args, "description": self.description}


@dataclass(frozen=True)
class Feature:
    name: str
    """패키지 이름과 같게 (예: sales_ordering). 이벤트 type 접두사로도 쓴다."""

    description: str
    """메인 에이전트가 언제 이 서브에이전트를 부를지 판단하는 설명."""

    tools: Sequence[BaseTool | Callable[..., Any]]

    build_system_prompt: Callable[[OwnerProfile], str]
    """프로필을 받아 서브에이전트 시스템 프롬프트를 만든다 (개인화)."""

    approval_required: Sequence[str] = field(default_factory=tuple)
    """외부에 영향을 주는 도구 이름. 실행 전 사장님 승인을 받는다 (대회 '통제' 요건)."""

    followups: Callable[[datetime], Sequence[Followup]] | None = None
    """실행 시작 시각을 받아, 이번 실행으로 생긴 '꼭 해야 할 후속 조치'를 돌려준다 (없으면 빈 목록)."""

    notifiers: Mapping[str, Callable[[dict[str, Any]], Notification]] = field(default_factory=dict)
    """승인 도구 이름 → 그 도구 인자로 사장님께 보낼 알림(키워드 한 줄 + 상세)을 만드는 함수.
    없으면 core.notify.default_notification 을 쓴다."""

    def to_subagent(self, profile: OwnerProfile) -> SubAgent:
        spec: SubAgent = {
            "name": self.name,
            "description": self.description,
            "system_prompt": self.build_system_prompt(profile),
            "tools": list(self.tools),
        }
        if self.approval_required:
            spec["interrupt_on"] = {
                tool: {"allowed_decisions": ["approve", "edit", "reject"]}
                for tool in self.approval_required
            }
        return spec


def discover_features() -> list[Feature]:
    """features 하위 패키지 중 FEATURE 를 노출하는 것을 모두 찾는다."""
    from restaurant_agent import features as pkg

    found: list[Feature] = []
    for info in pkgutil.iter_modules(pkg.__path__):
        if not info.ispkg or info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{pkg.__name__}.{info.name}")
        feature = getattr(module, "FEATURE", None)
        if isinstance(feature, Feature):
            found.append(feature)
    return sorted(found, key=lambda f: f.name)
